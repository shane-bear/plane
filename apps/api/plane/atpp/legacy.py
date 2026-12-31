# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Shared boundaries for the pre-contract Web, intake and API entry points."""

from django.db import transaction
from rest_framework.exceptions import ValidationError

from .core import POLICY_FIELDS, fail, lock_project

RESERVED = POLICY_FIELDS | {
    "atpp",
    "atpp_binding",
    "atpp_contract",
    "policy_revision",
    "rules_version",
    "state_revision",
    "if_policy_revision",
    "if_state",
    "if_state_revision",
    "if_note_id",
    "confirm_review",
}


def reject_reserved(data):
    if isinstance(data, dict) and RESERVED.intersection(data):
        raise ValidationError({"code": "protected_field", "detail": "Use the project atpp/v1/ route."})


class OrdinaryInput:
    def to_internal_value(self, data):
        reject_reserved(data)
        return super().to_internal_value(data)


class OrdinaryIssue(OrdinaryInput):
    # Lock before changing labels/assignees: a rejected priority or state edit
    # must roll those back too. Re-read rather than saving a stale serializer.
    @transaction.atomic(using="default")
    def save(self, **kwargs):
        if self.instance is not None:
            issue = self.instance
            project = lock_project(issue.project_id)
            current = type(issue).objects.select_for_update().get(pk=issue.pk, project=project)
            if (current.archived_at, current.is_draft) != (issue.archived_at, issue.is_draft):
                fail("state_conflict", 409)
            if project.priority_mode == "atpp" and "state" in self.validated_data:
                target = self.validated_data["state"]
                if getattr(target, "pk", None) != current.state_id:
                    fail("state_conflict", 409)
            self.instance = current
        return super().save(**kwargs)


def save_intake(intake_issue, issue_serializer, intake_serializer):
    """Apply nested fields and acceptance to a single locked copy of the issue."""
    from plane.db.models import IntakeIssue, Issue, State, StateGroup
    from plane.db.models.intake import IntakeIssueStatus

    with transaction.atomic(using="default"):
        project = lock_project(intake_issue.project_id)
        issue = (
            Issue.objects.using("default")
            .select_for_update(of=("self",))
            .select_related("state")
            .get(pk=intake_issue.issue_id, project=project, workspace_id=project.workspace_id)
        )
        current = (
            IntakeIssue.objects.using("default")
            .select_for_update()
            .get(
                pk=intake_issue.pk,
                issue=issue,
                project=project,
                workspace_id=project.workspace_id,
                intake_id=intake_issue.intake_id,
            )
        )
        changes = dict(issue_serializer.validated_data) if issue_serializer is not None else {}
        accepting = (
            intake_serializer is not None
            and intake_serializer.validated_data.get("status") == IntakeIssueStatus.ACCEPTED
        )
        if issue_serializer is not None:
            original = issue_serializer.instance
            if (issue.archived_at, issue.is_draft) != (original.archived_at, original.is_draft):
                fail("state_conflict", 409)
        target = changes.get("state", issue.state)
        if project.priority_mode == "atpp" and (accepting or getattr(target, "pk", None) != issue.state_id):
            # Neither legacy intake route carries the required transition guards.
            fail("state_conflict", 409)
        if accepting and (target is None or target.group == StateGroup.TRIAGE or target.is_triage):
            # A valid explicit regular destination wins. A triage echo is not
            # an intermediate transition; resolve the default before any save.
            destination = (
                State.objects.using("default")
                .filter(project=project, workspace_id=project.workspace_id, default=True, is_triage=False)
                .first()
            )
            if not destination:
                raise ValidationError({"status": "Cannot accept intake issue: No default state found for the project"})
            changes["state"] = destination

        if issue_serializer is not None:
            # OrdinaryIssue.save would replace this locked instance. Reuse the
            # validated serializer update, including its label/assignee writes.
            issue_serializer.instance = issue_serializer.update(issue, changes)
        elif "state" in changes:
            issue.state = changes["state"]
            issue.save(using="default", update_fields=["state", "updated_by", "updated_at"])
        current.issue = issue
        if intake_serializer is not None:
            intake_serializer.instance = current
            intake_serializer.save()
        return current


def web_fields(issue, fields=None, *, snapshot=None):
    """Project joined facts only. Never lazy-load a grade onto an older band."""
    from .projection import assessment_data

    selected = {"policy_revision", "state_revision", "atpp"}
    if fields is not None:
        selected.intersection_update(fields)
    if not selected:
        return {}
    if selected == {"state_revision"}:
        if "state_revision" in issue.get_deferred_fields():
            fail("projection_incomplete", 409)
        return {"state_revision": issue.state_revision}

    # Non-ViewSet callers can serialize an already materialized issue. Only
    # enrich it if the joined snapshot still describes the same visible row.
    if not issue._state.adding:
        protected = (
            "project_id",
            "workspace_id",
            "updated_at",
            "priority",
            "state_id",
            "state_revision",
            "is_draft",
            "completed_at",
            "archived_at",
            "deleted_at",
        )
        if issue.get_deferred_fields().intersection(protected):
            fail("projection_incomplete", 409)
        if snapshot is None and not {"project", "assessment"} <= issue._state.fields_cache.keys():
            snapshot = type(issue).objects.select_related("project", "assessment").filter(pk=issue.pk).first()
            if snapshot is None:
                fail("projection_incomplete", 409)
        if snapshot is not None:
            if issue.pk != snapshot.pk or any(getattr(issue, key) != getattr(snapshot, key) for key in protected):
                fail("projection_incomplete", 409)
            issue = snapshot

    project = issue.project
    data = {}
    if "policy_revision" in selected:
        data["policy_revision"] = project.policy_revision
    if "state_revision" in selected:
        data["state_revision"] = issue.state_revision
    if "atpp" in selected and project.priority_mode == "atpp":
        data["atpp"] = assessment_data(getattr(issue, "assessment", None), project, detail=False)
    return data


def web_rows(issues, fields):
    """One authorized SELECT, including grouping, lifecycle, policy and assessment.

    `fields` is the server's card layout, never raw request parameters. Keep
    private joined columns out of the response even in mixed-project lists.
    """
    from types import SimpleNamespace

    from .projection import assessment_data

    if not {"id", "project_id"} <= set(fields):
        fail("projection_incomplete", 409)
    grade_fields = (
        "kind",
        "status",
        "code",
        "inputs",
        "revision",
        "review_required",
        "direct_requirement",
        "rules_version",
    )
    grade_columns = {name: f"assessment__{name}" for name in grade_fields}
    query = issues.values(
        *fields,
        "state_revision",
        "project__policy_revision",
        "project__priority_mode",
        "project__development_phase",
        "project__rules_version",
        *grade_columns.values(),
    )
    rows = []
    for values in query:
        row = {key: values[key] for key in fields}
        row["state_revision"] = values["state_revision"]
        row["policy_revision"] = values["project__policy_revision"]
        if values["project__priority_mode"] == "atpp":
            grade = None
            if values["assessment__kind"] is not None:
                grade = SimpleNamespace(**{name: values[column] for name, column in grade_columns.items()})
            policy = SimpleNamespace(
                development_phase=values["project__development_phase"], rules_version=values["project__rules_version"]
            )
            row["atpp"] = assessment_data(grade, policy, detail=False)
        rows.append(row)
    return rows


def version_meta(issue):
    """Store the two revisions from one query, not from an eventual activity."""
    assessment = getattr(issue, "assessment", None)
    return {
        "state_revision": issue.state_revision,
        "policy_revision": issue.project.policy_revision,
        "assessment_revision": assessment.revision if assessment else 0,
    }
