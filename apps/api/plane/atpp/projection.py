# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Contract 1 projections shared by reads, committed writes and Web."""

import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from plane.db.models import (
    AssessmentEvent,
    BandEvent,
    Issue,
    IssueActivity,
    IssueAssessment,
    IssueComment,
    Project,
    State,
)

from .core import pair
from .rules import scope


TITLE_CODE = re.compile(r"^\[(ATPP-(?:0[1-9]|1[01]))\]")
ITEM_FIELDS = {
    "id",
    "project",
    "sequence_id",
    "name",
    "created_at",
    "state",
    "state_group",
    "state_revision",
    "is_draft",
    "archived_at",
    "external_source",
    "external_id",
    "priority",
    "policy_revision",
}
STREAM_FIELDS = {"id", "issue", "created_at", "actor"}
STATE_FIELDS = {"id", "project", "name", "group", "default", "is_triage"}
HISTORY_FIELDS = STREAM_FIELDS | {"revision", "before", "after", "reason", "policy", "previous_priority", "evidence"}


def _id(value: UUID | None) -> str | None:
    return str(value) if value is not None else None


def timestamp(value: datetime) -> str:
    # Preserve microseconds: the timestamp is part of the continuation key.
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def assessment_data(
    assessment: IssueAssessment | None, project: Project, *, detail: bool = True
) -> dict[str, Any] | None:
    if assessment is None:
        return None
    inputs = assessment.inputs
    disputed = assessment.review_required
    current = None if disputed else assessment.code
    return {
        **(inputs if detail else {}),
        "kind": assessment.kind,
        "subtype": inputs.get("subtype"),
        "severity": inputs.get("severity"),
        "probability": inputs.get("probability"),
        "task_anchor": inputs.get("task_anchor"),
        "direct_requirement": assessment.direct_requirement,
        "has_decision": bool(inputs.get("decision_ref")),
        "code": current,
        "status": "review_required" if disputed else assessment.status,
        "scope": None
        if disputed or assessment.rules_version != project.rules_version
        else scope(current, assessment.kind, assessment.direct_requirement, project.development_phase),
        "rules_version": assessment.rules_version,
        "revision": assessment.revision,
    }


def _event_data(event: IssueComment | IssueActivity | AssessmentEvent | BandEvent) -> dict[str, Any]:
    return {
        "id": str(event.id),
        "issue": str(event.issue_id),
        "created_at": timestamp(event.created_at),
        "actor": _id(event.actor_id),
    }


def item_data(issue: Issue, project: Project, *, detail: bool = True) -> dict[str, Any]:
    """Call with detail=False for lists and actors without private evidence access."""
    source, key = pair(issue.external_source, issue.external_id)
    data = {
        "id": str(issue.id),
        "project": str(issue.project_id),
        "sequence_id": issue.sequence_id,
        "name": issue.name,
        "created_at": timestamp(issue.created_at),
        "updated_at": timestamp(issue.updated_at),
        "created_by": _id(issue.created_by_id),
        "state": _id(issue.state_id),
        "state_group": issue.state.group if issue.state_id else None,
        "state_revision": issue.state_revision,
        "is_draft": issue.is_draft,
        "archived_at": issue.archived_at.isoformat() if issue.archived_at else None,
        "external_source": source,
        "external_id": key,
        "priority": issue.priority,
        "policy_revision": project.policy_revision,
    }
    if detail:
        data["description_html"] = issue.description_html
    if project.priority_mode == "atpp":
        current = assessment_data(getattr(issue, "assessment", None), project, detail=detail)
        data["atpp"] = current
        if match := TITLE_CODE.match(issue.name):
            if current is None:
                data["legacy_title_hint"] = match[1]
            elif current["code"] != match[1]:
                data["legacy_title_conflict"] = True
        if detail and current:
            revision = current["revision"]
            current["change_reason"] = (
                AssessmentEvent.objects.using("default")
                .filter(issue_id=issue.pk, revision=revision)
                .values_list("reason", flat=True)
                .first()
            )
            if current["status"] == "review_required":
                edits = BandEvent.objects.using("default").filter(issue_id=issue.pk, revision=revision)
                data["band_history"] = [
                    {**_event_data(edit), "before": edit.before, "after": edit.after, "revision": edit.revision}
                    for edit in edits.order_by("created_at", "id")
                ]
    return data


def state_data(state: State) -> dict[str, Any]:
    return {
        "id": str(state.id),
        "project": str(state.project_id),
        "name": state.name,
        "group": state.group,
        "default": state.default,
        "is_triage": state.is_triage,
    }


def comment_data(comment: IssueComment) -> dict[str, Any]:
    source, key = pair(comment.external_source, comment.external_id)
    guards = ("if_policy_revision", "if_state_revision", "if_state", "state")
    binding = {key: comment.atpp_binding[key] for key in guards} if comment.atpp_binding else None
    return {
        **_event_data(comment),
        "comment_html": comment.comment_html,
        "access": comment.access,
        "external_source": source,
        "external_id": key,
        "binding": binding,
    }


def activity_data(activity: IssueActivity) -> dict[str, Any]:
    # Relation activities contain identifiers and titles from *other* projects;
    # only render free-form values for fields intrinsic to this item.
    data = {**_event_data(activity), "field": activity.field, "verb": activity.verb}
    if activity.field in {"priority", "state", "name", "start_date", "target_date", "atpp"}:
        data.update(old_value=activity.old_value, new_value=activity.new_value)
    return data


def history_data(event: AssessmentEvent) -> dict[str, Any]:
    # Never recalculate event-time scope from the current project.
    return {
        **_event_data(event),
        "revision": event.revision,
        "before": event.before,
        "after": event.after,
        "reason": event.reason,
        "evidence": event.evidence,
        "previous_priority": event.previous_priority,
        "policy": event.policy,
    }
