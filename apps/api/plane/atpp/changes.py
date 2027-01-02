# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Contract 1 writes shared by the external aliases and session-authenticated Web."""

from typing import Any
from uuid import UUID, uuid5

from django.db import transaction
from rest_framework.request import Request
from rest_framework.response import Response

from plane.db.models import AssessmentEvent, Issue, IssueAssessment, IssueType, Project, State, User
from plane.utils.content_validator import has_alphanumeric

from .access import authorize
from .core import (
    check_revision,
    fail,
    lock_project,
    lock_sequence,
    owners,
    pair,
    project_contract,
    require_capability,
    require_keys,
    trusted_write,
)
from .events import publish
from .execution_policy import authorize_create, transition
from .notes import GUARDS, IDENTITY, identity, new_note, read_note, sanitize, verify_note
from .projection import assessment_data, item_data
from .reads import visible_issues
from .rules import assess, band, merge_assessment

CREATE = {"if_policy_revision", "name", "state", "atpp"}
REGRADE = {"if_policy_revision", "atpp"}
NOTE = GUARDS | IDENTITY | {"comment_html", "access"}
COMPUTED = {"code", "status", "scope", "rules_version"}


def _uuid(value: Any, field: str) -> UUID:
    if not isinstance(value, str):
        fail("invalid_input", field=field)
    try:
        return UUID(value)
    except ValueError:
        fail("invalid_input", field=field)


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        fail("invalid_input", field=field)
    return value.strip()


def _project(request: Request, project: Project, operation: str) -> Project:
    locked = lock_project(project.pk, slug=project.workspace.slug)
    if locked.workspace_id != project.workspace_id:
        fail("not_found", 404)
    authorize(request, locked, operation)
    if operation != "read":
        if request.query_params:
            fail("invalid_input")
        check_revision(request.data["if_policy_revision"], locked.policy_revision, "policy_conflict")
    require_capability(locked, operation)
    return locked


def _item(request: Request, project: Project, pk: UUID, *, population: str = "regular") -> Issue:
    # Do not lock nullable joins. The project lock serializes state catalog changes.
    issue = (
        visible_issues(request, project, population)
        .select_for_update(of=("self",))
        .select_related("state")
        .filter(pk=pk)
        .first()
    )
    if not issue:
        fail("not_found", 404)
    issue.project = project
    return issue


def _state(project: Project, value: Any) -> State:
    state = (
        State.objects.using("default")
        .filter(project=project, workspace_id=project.workspace_id, pk=_uuid(value, "state"), is_triage=False)
        .first()
    )
    if not state:
        fail("invalid_input", field="state")
    return state


def _record(
    issue: Issue,
    actor: User,
    current: IssueAssessment | None,
    result: dict,
    reason: str,
) -> None:
    """Persist a whole validated grade and its event-time projection, or neither."""
    inputs = {key: value for key, value in result.items() if key not in COMPUTED}
    if (
        current
        and not current.review_required
        and current.inputs == inputs
        and current.rules_version == result["rules_version"]
        and current.code == result["code"]
        and current.status == result["status"]
    ):
        return

    project = issue.project
    before = assessment_data(current, project)
    previous_priority = issue.priority
    issue.priority = band(result["code"])
    if issue._state.adding:
        with trusted_write():
            issue.save(using="default", disable_auto_set_user=True)
    else:
        issue.updated_by = actor
        with trusted_write():
            issue.save(
                using="default", update_fields=["priority", "updated_by", "updated_at"], disable_auto_set_user=True
            )

    grade = current or IssueAssessment(issue=issue)
    grade.inputs = inputs
    grade.kind = inputs["kind"]
    grade.direct_requirement = inputs.get("direct_requirement", False)
    grade.code = result["code"]
    grade.status = result["status"]
    grade.rules_version = result["rules_version"]
    grade.revision = current.revision + 1 if current else 1
    grade.review_required = False
    grade.save(using="default")
    issue.assessment = grade
    after = assessment_data(grade, project)
    event = AssessmentEvent.objects.using("default").create(
        issue=issue,
        actor=actor,
        revision=grade.revision,
        before=before,
        after=after,
        previous_priority=previous_priority,
        reason=reason,
        evidence=inputs.get("evidence", ""),
        policy={"priority_mode": project.priority_mode, **project_contract(project)["atpp_contract"]},
    )
    publish(
        issue,
        actor,
        event.pk,
        verb="updated" if before else "created",
        field="atpp",
        comment="updated the assessment" if before else "created the assessment",
        old_value=(before["code"] or before["status"]) if before else None,
        new_value=after["code"] or after["status"],
    )


@transaction.atomic(using="default")
def create(request: Request, project: Project, *, web: bool = False) -> Response:
    data = request.data
    require_keys(data, CREATE | IDENTITY, CREATE)
    name = _text(data["name"], "name")
    if len(name) > Issue._meta.get_field("name").max_length or not has_alphanumeric(name):
        fail("invalid_input", field="name")
    source, key = pair(
        data.get("external_source"), data.get("external_id"), required=not web or bool(IDENTITY.intersection(data))
    )
    project = _project(request, project, "create")
    state = _state(project, data["state"])
    result = assess(data["atpp"], project)
    lock_sequence(project.pk)
    if source and owners(project, source, key):
        fail("key_conflict", 409)
    issue = Issue(
        project=project,
        workspace_id=project.workspace_id,
        created_by=request.user,
        name=name,
        state=state,
        external_source=source,
        external_id=key,
        type=IssueType.objects.using("default").filter(project_issue_types__project=project, is_default=True).first(),
    )
    authorize_create(project, str(request.user.pk), state)
    with transition(issue):
        _record(issue, request.user, None, result, "created")
    return Response(item_data(issue, project), status=201)


def _regrade(request: Request, issue: Issue) -> None:
    data = request.data["atpp"]
    if not isinstance(data, dict) or "revision" not in data:
        fail("invalid_input", field="atpp")
    current = IssueAssessment.objects.using("default").select_for_update().filter(issue=issue).first()
    check_revision(data["revision"], current.revision if current else 0, "revision_conflict")
    if current and current.review_required:
        if data.get("confirm_review") is not True:
            fail("review_required", 409)
    elif "confirm_review" in data:
        fail("invalid_input", field="atpp.confirm_review")
    reason = _text(data.get("change_reason"), "atpp.change_reason")
    _text(data.get("evidence"), "atpp.evidence")
    inputs = {k: v for k, v in data.items() if k not in ("revision", "change_reason", "confirm_review")}
    result = merge_assessment(current.inputs if current else None, inputs, issue.project)
    _record(issue, request.user, current, result, reason)


def _transition(request: Request, issue: Issue, *, posting_note: bool = False) -> tuple[State, dict]:
    """Validate both effects against exactly the same source, destination and actor."""
    data = request.data
    from .execution_policy import guard

    guard(issue, issue.project)
    if posting_note or "if_note_id" in data:
        authorize(request, issue.project, "transition_note")
        require_capability(issue.project, "transition_note")
    check_revision(data["if_state_revision"], issue.state_revision, "state_conflict")
    old = issue.state
    if (
        _uuid(data["if_state"], "if_state") != issue.state_id
        or old.project_id != issue.project_id
        or old.workspace_id != issue.workspace_id
        or old.is_triage
        or old.deleted_at
    ):
        fail("state_conflict", 409)
    destination = _state(issue.project, data["state"])
    guards = {
        "if_policy_revision": issue.project.policy_revision,
        "if_state_revision": issue.state_revision,
        "if_state": str(issue.state_id),
        "state": str(destination.pk),
    }
    if "if_note_id" in data:
        verify_note(request, issue, _uuid(data["if_note_id"], "if_note_id"), guards)
    return destination, guards


def _change_state(request: Request, issue: Issue) -> None:
    destination, _ = _transition(request, issue)
    if issue.state_id == destination.pk:
        return
    old = issue.state
    issue.state = destination
    issue.updated_by = request.user
    with trusted_write():
        issue.save(using="default", update_fields=["state", "updated_by", "updated_at"], disable_auto_set_user=True)
    publish(
        issue,
        request.user,
        uuid5(issue.pk, f"state:{issue.state_revision}"),
        verb="updated",
        field="state",
        comment="updated the state to",
        old_identifier=old.pk,
        new_identifier=destination.pk,
        old_value=old.name,
        new_value=destination.name,
    )


@transaction.atomic(using="default")
def update(request: Request, project: Project, pk: UUID) -> Response:
    data = request.data
    regrade = isinstance(data, dict) and "atpp" in data
    if regrade:
        require_keys(data, REGRADE, REGRADE)
    else:
        require_keys(data, GUARDS | {"if_note_id"}, GUARDS)
    project = _project(request, project, "regrade" if regrade else "state_cas")
    issue = _item(request, project, pk)
    if regrade:
        _regrade(request, issue)
    else:
        _change_state(request, issue)
    return Response(item_data(issue, project))


def notes(request: Request, project: Project, pk: UUID) -> Response:
    if request.method == "GET":
        query = request.query_params
        require_keys(query, IDENTITY, IDENTITY)
        if any(len(query.getlist(field)) != 1 for field in IDENTITY):
            fail("invalid_input")
        source, key = identity(query)
        with transaction.atomic(using="default"):
            project = _project(request, project, "read")
            require_capability(project, "transition_note")
            return read_note(request, _item(request, project, pk, population="visible"), source, key)

    require_keys(request.data, NOTE, NOTE)
    source, key = identity(request.data)
    html = sanitize(request.data)
    with transaction.atomic(using="default"):
        project = _project(request, project, "state_cas")
        issue = _item(request, project, pk)
        _, guards = _transition(request, issue, posting_note=True)
        return new_note(request, issue, source, key, guards, html)
