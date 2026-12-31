# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Visibility is applied first. None of these predicates can grant access."""

from django.db.models import Case, CharField, Exists, F, OuterRef, Prefetch, Q, QuerySet, Value, When
from django.db.models.functions import Concat

from plane.db.models import IssueAssignee, IssueLabel, Project, StateGroup

from .core import normalized
from .read_selection import CODES, Selection
from .rules import scope


def _scopes(project: Project, wanted: list[str]) -> Q:
    # Translate the shared pure scope rule to predicates over the stored axes.
    # No phase thresholds, phase-dependent column or post-page filtering here.
    matches = Q(pk__in=[])
    for direct in (False, True):
        codes = [code for code in CODES if scope(code, "bug", direct, project.development_phase) in wanted]
        if codes:
            matches |= Q(assessment__kind="bug", assessment__direct_requirement=direct, assessment__code__in=codes)
    if "Task" in wanted:
        matches |= Q(assessment__kind="task")
    return Q(assessment__review_required=False, assessment__rules_version=project.rules_version) & matches


def _schedule(project: Project) -> Case:
    # UUID is the final tie break. Non-admitted queues must not interleave with
    # scheduled work merely because they have an earlier code (or a null code).
    admitted = _scopes(project, ["InPhase", "Unfiltered", "Direct"])
    admitted |= Q(assessment__kind="task") & (
        Q(assessment__direct_requirement=True)
        | Q(assessment__inputs__decision_ref__isnull=False)
        | Q(assessment__inputs__requirement_ref__isnull=False)
    )
    return Case(
        When(assessment__isnull=True, then=Value("5")),
        When(~Q(assessment__rules_version=project.rules_version), then=Value("7")),
        When(assessment__review_required=True, then=Value("6")),
        When(assessment__status="needs_evidence", then=Value("2")),
        When(assessment__status="pending", then=Value("3")),
        When(admitted, then=Concat(Value("0"), F("assessment__code"))),
        When(assessment__kind="bug", then=Concat(Value("1"), F("assessment__code"))),
        default=Value("4"),
        output_field=CharField(),
    )


def _labels(project: Project) -> QuerySet:
    return (
        IssueLabel.objects.using("default")
        .filter(
            project=project,
            workspace_id=project.workspace_id,
            label__workspace_id=project.workspace_id,
            label__deleted_at__isnull=True,
        )
        .filter(Q(label__project=project) | Q(label__project__isnull=True))
    )


def _assignments(project: Project) -> QuerySet:
    return IssueAssignee.objects.using("default").filter(project=project, workspace_id=project.workspace_id)


def with_projection(rows: QuerySet, query: Selection, project: Project) -> QuerySet:
    rows = rows.select_related("state").defer("description_binary", "description_json", "description_stripped")
    if project.priority_mode == "atpp":
        rows = rows.select_related("assessment")
    relations = set(query.values["expand"]) | set(query.values["fields"])
    if "labels" in relations:
        labels = _labels(project).select_related("label").only("issue_id", "label__name", "label__color")
        rows = rows.prefetch_related(
            Prefetch("label_issue", queryset=labels.order_by("label_id"), to_attr="api_labels")
        )
    if "assignees" in relations:
        members = _assignments(project).select_related("assignee").only("issue_id", "assignee__display_name")
        rows = rows.prefetch_related(
            Prefetch("issue_assignee", queryset=members.order_by("assignee_id"), to_attr="api_assignees")
        )
    return rows


def filtered(rows: QuerySet, query: Selection, project: Project) -> QuerySet:
    values = query.values
    if values["lifecycle"] == "active":
        rows = rows.exclude(state__group__in=[StateGroup.COMPLETED, StateGroup.CANCELLED])
    if source := values["external_source"]:
        rows = rows.alias(producer=normalized("external_source")).filter(producer=source)
    if "updated_after" in values:
        rows = rows.filter(updated_at__gt=values["updated_after"])
    for name, field in (("state", "state_id"), ("state_group", "state__group"), ("priority", "priority")):
        if name in values:
            rows = rows.filter(**{f"{field}__in": values[name]})
    if "label" in values:
        rows = rows.filter(Exists(_labels(project).filter(issue_id=OuterRef("pk"), label_id__in=values["label"])))
    if "assignee" in values:
        assignments = _assignments(project).filter(issue_id=OuterRef("pk"), assignee_id__in=values["assignee"])
        rows = rows.filter(Exists(assignments))
    if codes := query.filters.get("atpp_code"):
        rows = rows.filter(
            assessment__review_required=False,
            assessment__rules_version=project.rules_version,
            assessment__code__in=codes,
        )
    if kinds := query.filters.get("atpp_kind"):
        rows = rows.filter(assessment__kind__in=kinds)
    if scopes := query.filters.get("atpp_scope"):
        rows = rows.filter(_scopes(project, scopes))
    if statuses := query.filters.get("atpp_status"):
        matches = Q(assessment__review_required=False, assessment__status__in=statuses)
        if "unclassified" in statuses:
            matches |= Q(assessment__isnull=True)
        if "review_required" in statuses:
            matches |= Q(assessment__review_required=True)
        rows = rows.filter(matches)
    if values["order_by"] == "atpp_code":
        rows = rows.annotate(schedule_key=_schedule(project))
    return rows
