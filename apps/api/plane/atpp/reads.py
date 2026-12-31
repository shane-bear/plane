# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Authoritative projections for both route aliases after project authorization."""

from typing import Any, Literal
from uuid import UUID

from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone
from rest_framework.request import Request
from rest_framework.response import Response

from plane.db.models import (
    AssessmentEvent,
    IntakeIssue,
    Issue,
    IssueActivity,
    IssueComment,
    Project,
    ProjectMember,
    State,
    StateGroup,
)
from plane.db.models.project import ROLE

from .access import authorize, can_read_all
from .core import fail, normalized, owners, pair, require_capability
from .pagination import page
from .projection import activity_data, comment_data, history_data, item_data, state_data
from .read_filters import filtered, with_projection
from .read_selection import Selection, parse, validate_params


def can_read_internal(request: Request, project: Project) -> bool:
    return (
        ProjectMember.objects.using("default")
        .filter(
            project=project,
            workspace_id=project.workspace_id,
            member=request.user,
            is_active=True,
            role__gte=ROLE.MEMBER.value,
        )
        .exists()
    )


def visible_issues(request: Request, project: Project, population: str = "regular") -> QuerySet:
    """Intersect guest, archive, draft and intake rules; never union separate grants."""
    if population not in ("regular", "visible"):
        fail("invalid_query", field="population")
    manager = Issue.objects if population == "visible" else Issue.issue_objects
    rows = manager.using("default").filter(
        workspace_id=project.workspace_id, project=project, project__archived_at__isnull=True, project__deleted_at=None
    )
    restricted = not can_read_all(request.user, project)
    if restricted:
        rows = rows.filter(created_by=request.user)
    if population == "regular":
        return rows.exclude(state__is_triage=True)
    rows = rows.filter(Q(is_draft=False) | Q(created_by=request.user))
    if not can_read_internal(request, project):
        rows = rows.filter(archived_at__isnull=True)
    triage = Q(state__group=StateGroup.TRIAGE) | Q(state__is_triage=True)
    if not project.intake_view:
        return rows.exclude(triage)
    intake = IntakeIssue.objects.using("default").filter(
        Q(snoozed_till__gte=timezone.now()) | Q(snoozed_till__isnull=True),
        issue_id=OuterRef("pk"),
        project=project,
        workspace_id=project.workspace_id,
        intake__project=project,
        intake__workspace_id=project.workspace_id,
        intake__deleted_at__isnull=True,
    )
    if restricted:
        intake = intake.filter(created_by=request.user)
    return rows.filter(~triage | Exists(intake))


def _one(rows: QuerySet, **lookup: Any) -> Issue:
    try:
        return rows.get(**lookup)
    except Issue.DoesNotExist:
        fail("not_found", 404)
    except Issue.MultipleObjectsReturned:
        fail("target_mismatch", 409)


def _projected(issue: Issue, project: Project, query: Selection, *, detail: bool = False) -> dict[str, Any]:
    data = item_data(issue, project, detail=detail)
    expand = query.values["expand"]
    if hasattr(issue, "api_labels"):
        data["labels"] = [
            {"id": str(row.label_id), "name": row.label.name, "color": row.label.color}
            if "labels" in expand
            else str(row.label_id)
            for row in issue.api_labels
        ]
    if hasattr(issue, "api_assignees"):
        data["assignees"] = [
            {"id": str(row.assignee_id), "display_name": row.assignee.display_name}
            if "assignees" in expand
            else str(row.assignee_id)
            for row in issue.api_assignees
        ]
    return data


def _lookup(request: Request, project: Project) -> Response:
    params = request.query_params
    validate_params(params, {"external_id", "external_source"})
    source, key = pair(params.get("external_source"), params["external_id"], required=True)
    try:
        matches = owners(project, source, key)
    except Issue.MultipleObjectsReturned:
        fail("key_conflict", 409)
    if len(matches) > 1:
        fail("key_conflict", 409)
    if not matches:
        fail("not_found", 404)
    # Never return the unrestricted object. Recheck both identity and visibility
    # in the statement that reads the current item and assessment.
    rows = visible_issues(request, project, "visible").select_related("state", "assessment")
    rows = rows.alias(producer=normalized("external_source"), identity=normalized("external_id"))
    issue = _one(rows, pk=matches[0].pk, producer=source, identity=key)
    return Response(item_data(issue, project, detail=can_read_internal(request, project)))


def items(request: Request, project: Project) -> Response:
    if "external_id" in request.query_params:
        return _lookup(request, project)
    query = parse(request.query_params, project, "work-items")
    rows = visible_issues(request, project, query.values["population"])
    rows = with_projection(filtered(rows, query, project), query, project).defer("description_html")
    return page(request, project, query, rows, lambda issue: _projected(issue, project, query))


def detail(request: Request, project: Project, pk: UUID | None = None, *, number: str | int | None = None) -> Response:
    query = parse(request.query_params, project, "work-items", detail=True)
    population = query.values["population"]
    rows = with_projection(visible_issues(request, project, population), query, project)
    if number is not None:
        if population != "regular":
            fail("invalid_query", field="population")
        text = str(number)
        if not text.isascii() or not text.isdecimal() or len(text) > 10 or int(text) > 2147483647:
            fail("not_found", 404)
        issue = _one(rows, sequence_id=int(text))
    else:
        issue = _one(rows, pk=pk)
    data = _projected(issue, project, query, detail=can_read_internal(request, project))
    if fields := query.values["fields"]:
        data = {key: data[key] for key in fields if key in data}
    return Response(data)


def stream(
    request: Request, project: Project, pk: UUID, resource: Literal["comments", "activities", "history"]
) -> Response:
    query = parse(request.query_params, project, resource)
    parents = visible_issues(request, project, query.values["population"])
    if resource == "history":
        require_capability(project, "history")
        authorize(request, project, "history")
        issue = _one(parents.select_related("assessment"), pk=pk)
        assessment = getattr(issue, "assessment", None)
        head = assessment.revision if assessment else 0
        rows = AssessmentEvent.objects.using("default").filter(issue_id=issue.pk, revision__lte=head)
        return page(request, project, query, rows, history_data, parent=issue.pk, head=head)
    issue = _one(parents.only("id"), pk=pk)
    binding = {"issue_id": issue.pk, "workspace_id": project.workspace_id, "project_id": project.pk}
    if resource == "comments":
        allowed = ["EXTERNAL", "INTERNAL"] if can_read_internal(request, project) else ["EXTERNAL"]
        rows = IssueComment.objects.using("default").filter(**binding, access__in=allowed)
        return page(request, project, query, rows, comment_data, parent=issue.pk)
    rows = (
        IssueActivity.objects.using("default")
        .filter(**binding)
        .exclude(field__in=["comment", "vote", "reaction", "draft"])
    )
    if project.priority_mode != "atpp":
        rows = rows.exclude(field="atpp")
    return page(request, project, query, rows, activity_data, parent=issue.pk)


def states(request: Request, project: Project) -> Response:
    query = parse(request.query_params, project, "states")
    rows = State.objects.using("default").filter(
        workspace_id=project.workspace_id, project=project, project__archived_at__isnull=True, is_triage=False
    )
    return page(request, project, query, rows, state_data)
