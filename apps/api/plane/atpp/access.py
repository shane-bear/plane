# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Evaluate a project's contract and a user's existing permissions separately."""

from django.db import transaction
from rest_framework.response import Response

from plane.db.models import APIToken, ExecutionPolicy, PolicyEvent, Project, ProjectMember, WorkspaceMember
from plane.db.models.project import ROLE

from .core import POLICY_FIELDS, RULES, check_revision, fail, lock_project, project_contract, require_keys


def can_read_all(user, project):
    members = ProjectMember.objects.filter(
        project=project, workspace_id=project.workspace_id, member=user, is_active=True
    )
    if not project.guest_view_all_features:
        members = members.filter(role__gte=ROLE.MEMBER.value)
    return members.exists()


def actions(request, project):
    user = request.user
    if project.archived_at or project.deleted_at or not user.is_authenticated or not user.is_active:
        fail("not_found", 404)
    if getattr(request, "auth", None) and isinstance(request.auth, str):
        binding = APIToken.objects.filter(token=request.auth, user=user, is_active=True)
        if (
            not binding.exists()
            or binding.exclude(workspace_id=None).exclude(workspace_id=project.workspace_id).exists()
        ):
            fail("not_found", 404)
    workspace_role = (
        WorkspaceMember.objects.filter(workspace_id=project.workspace_id, member=user, is_active=True)
        .values_list("role", flat=True)
        .first()
    )
    role = (
        ProjectMember.objects.filter(workspace_id=project.workspace_id, project=project, member=user, is_active=True)
        .values_list("role", flat=True)
        .first()
    )
    if role is None or workspace_role is None:
        fail("not_found", 404)
    allowed = {"read", "stable", "filter"}
    if role >= ROLE.MEMBER.value:
        allowed.update(("create", "regrade", "state_cas", "transition_note", "comment", "history", "idea"))
    if ROLE.ADMIN.value in (role, workspace_role):
        allowed.add("policy")
    if role >= ROLE.MEMBER.value or workspace_role == ROLE.ADMIN.value:
        allowed.add("archive")
    return allowed


def authorize(request, project, operation):
    if operation not in actions(request, project):
        fail("not_authorized", 403)


def scoped(request, slug, project_id, operation="read"):
    try:
        project = Project.objects.select_related("workspace").get(pk=project_id, workspace__slug=slug)
    except Project.DoesNotExist:
        fail("not_found", 404)
    authorize(request, project, operation)
    return project


def discovery(request, project):
    result = project_contract(project)
    pilot = ExecutionPolicy.objects.using("default").filter(project=project).first()
    if pilot:
        result["execution_states"] = pilot.states
        features = result["atpp_contract"]["capabilities"]
        result["atpp_contract"]["capabilities"] = [f for f in features if f not in ("state_cas", "transition_note")]
    supported = {"policy", "comment", *result["atpp_contract"]["capabilities"]}
    return {
        **result,
        "id": str(project.id),
        "identifier": project.identifier,
        "workspace_slug": project.workspace.slug,
        "atpp_ideas": project.atpp_ideas,
        "allowed_actions": sorted(actions(request, project) & supported),
    }


def snapshot(project):
    return {**project_contract(project), "identifier": project.identifier, "atpp_ideas": project.atpp_ideas}


@transaction.atomic(using="default")
def update_policy(request, project):
    data = request.data
    required = {"if_policy_revision", "decision_ref"}
    require_keys(data, POLICY_FIELDS | required, required)
    project = lock_project(project.pk, project.workspace.slug)
    authorize(request, project, "policy")
    check_revision(data["if_policy_revision"], project.policy_revision, "policy_conflict")
    if not data.keys() & POLICY_FIELDS:
        fail("invalid_input")
    before = snapshot(project)
    if "development_phase" in data or (project.priority_mode == "standard" and data.get("priority_mode") == "atpp"):
        if not {"development_phase", "phase_ref"} <= data.keys():
            fail("phase_mismatch")
    for key in POLICY_FIELDS & data.keys():
        setattr(project, key, data[key])
    if project.priority_mode != "atpp" and ExecutionPolicy.objects.filter(project=project).exists():
        fail("execution_required", 409)
    if project.priority_mode not in ("standard", "atpp") or type(project.atpp_ideas) is not bool:
        fail("invalid_input")
    if project.development_phase not in (None, "Explore", "Build", "Polish", "Finalize"):
        fail("phase_mismatch")
    for value, limit in ((project.phase_ref, 255), (data["decision_ref"], 2048)):
        if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
            fail("invalid_input")
    if project.priority_mode == "atpp" and project.rules_version != RULES:
        fail("unsupported_contract")
    if before != snapshot(project):
        project.policy_revision += 1
        # Never perform a full model save for a policy operation.
        changes = {field: getattr(project, field) for field in POLICY_FIELDS & data.keys()}
        project_rows = Project.objects.filter(pk=project.pk)
        project_rows.write_policy(**changes, policy_revision=project.policy_revision)
        PolicyEvent.objects.create(
            project=project,
            actor=request.user,
            revision=project.policy_revision,
            before=before,
            after=snapshot(project),
            decision_ref=data["decision_ref"],
        )
    return Response(discovery(request, project))
