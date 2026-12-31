# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Web cards, detail and selectors must not combine different committed versions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
from django.db import close_old_connections, connection, connections, transaction
from rest_framework.exceptions import APIException

from plane.app.serializers import IssueDetailSerializer, IssueSerializer
from plane.atpp.core import lock_project, trusted_write
from plane.atpp.legacy import web_rows
from plane.db.models import Issue, IssueAssessment, IssueRelation, Project, ProjectMember, State

pytestmark = pytest.mark.contract


@pytest.fixture
def pilot(workspace, create_user):
    project = Project.objects.create(
        workspace=workspace, name="Pilot", identifier="PIL", priority_mode="atpp", development_phase="Explore"
    )
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    active = State.objects.create(project=project, name="Playing", group="started", default=True)
    terminal = State.objects.create(project=project, name="Released", group="completed")
    project.refresh_from_db()
    issue = Issue.objects.create(project=project, name="Boarding", state=active, priority="high")
    IssueAssessment.objects.create(
        issue=issue,
        inputs={"severity": "S1", "probability": "P2", "evidence": "private:run"},
        kind="bug",
        code="ATPP-04",
        status="rated",
    )
    return project, issue, terminal


def _url(project):
    return f"/api/workspaces/{project.workspace.slug}/projects/{project.id}/"


def _commit_change(issue, terminal):
    close_old_connections()
    try:
        with transaction.atomic():
            lock_project(issue.project_id)
            current = Issue.objects.select_for_update().get(pk=issue.pk)
            grade = IssueAssessment.objects.select_for_update().get(issue=current)
            current.state_id = terminal.pk
            current.archived_at = date(2026, 1, 1)
            current.priority = "medium"
            with trusted_write():
                current.save(update_fields=["state", "archived_at", "priority", "updated_at"])
            grade.code = "ATPP-06"
            grade.revision += 1
            grade.inputs["probability"] = "P3"
            grade.save()
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("route", ["issues/", "v2/issues/", "issues/{pk}/", "issues/list/", "issues-detail/"])
def test_commit_after_issue_select_never_tears_snapshot(session_client, pilot, route):
    project, issue, terminal = pilot
    committed = False

    def after_select(execute, sql, params, many, context):
        nonlocal committed
        result = execute(sql, params, many, context)
        columns = {col[0] for col in context["cursor"].description or ()}
        if not committed and {"priority", "completed_at", "archived_at"} <= columns:
            committed = True
            writer.submit(_commit_change, issue, terminal).result(timeout=10)
        return result

    path = _url(project) + route.format(pk=issue.pk)
    params = {"issues": str(issue.pk)} if route == "issues/list/" else {}
    with ThreadPoolExecutor(max_workers=1) as writer, connection.execute_wrapper(after_select):
        response = session_client.get(path, params, HTTP_PLANE_READ="atpp-v1-primary")
    assert response.status_code == 200, response.content
    assert response["Plane-Read"] == "atpp-v1-primary" and response["Cache-Control"] == "no-store"
    assert committed
    data = response.json()
    if isinstance(data, list):
        data = data[0]
    elif "results" in data:
        data = data["results"][0]
    assert data["state_id"] == str(issue.state_id) and data["state_revision"] == 1
    assert data["completed_at"] is data["archived_at"] is None
    if route in ("issues/", "v2/issues/"):
        assert data["state__group"] == "started"
    assert data["priority"] == "high" and data["atpp"]["code"] == "ATPP-04"
    assert data["atpp"]["revision"] == 1
    current = Issue.objects.select_related("assessment").get(pk=issue.pk)
    assert current.state_id == terminal.pk and current.state_revision == 2
    assert current.priority == "medium" and current.assessment.code == "ATPP-06"
    assert current.completed_at and current.archived_at


@pytest.mark.django_db
def test_mixed_projects_project_once_per_row_without_lazy_reads(pilot, django_assert_num_queries):
    project, issue, _ = pilot
    blank = Issue.objects.create(project=project, name="No grade")
    other = Project.objects.create(workspace=project.workspace, name="Control", identifier="STD")
    control = Issue.objects.create(project=other, name="Disabled", priority="low")
    IssueAssessment.objects.create(issue=control, kind="bug", code="ATPP-02", inputs={}, status="rated")
    rows = Issue.objects.filter(pk__in=[issue.pk, blank.pk, control.pk])
    with django_assert_num_queries(1):
        cards = web_rows(rows, ["id", "project_id", "state_id", "priority", "state__group"])
    data = {card["id"]: card for card in cards}
    assert data[blank.pk]["atpp"] is None
    assert data[issue.pk]["atpp"]["scope"] == "OutOfPhase"
    assert data[issue.pk]["policy_revision"] == project.policy_revision
    assert data[control.pk]["policy_revision"] == other.policy_revision and "atpp" not in data[control.pk]
    assert all("inputs" not in card and "private:run" not in str(card) for card in cards)
    for source in (rows, list(rows)):
        with django_assert_num_queries(1):
            serialized = IssueSerializer(source, many=True, fields=["id", "atpp", "priority"]).data
        by_id = {str(row["id"]): row for row in serialized}
        assert by_id[str(issue.pk)]["atpp"]["code"] == "ATPP-04"
        assert by_id[str(blank.pk)]["atpp"] is None
        assert set(by_id[str(control.pk)]) == {"id", "priority"}


@pytest.mark.django_db
@pytest.mark.parametrize("direction", ["relates_to", "blocking"])
def test_cold_relation_cards_use_the_visible_targets_policy(session_client, pilot, create_user, mock_celery, direction):
    project, graded, _ = pilot
    anchor = Issue.objects.create(project=project, name="Anchor")
    blank = Issue.objects.create(project=project, name="No grade")
    control = Project.objects.create(workspace=project.workspace, name="Standard", identifier="STD")
    ProjectMember.objects.create(project=control, member=create_user, role=15)
    State.objects.create(project=control, name="Open", default=True)
    control.refresh_from_db()
    standard = Issue.objects.create(project=control, name="Ordinary", priority="low")
    IssueAssessment.objects.create(issue=standard, inputs={}, kind="bug", status="rated", code="ATPP-02")
    hidden = Project.objects.create(workspace=project.workspace, name="No membership", identifier="OUT")
    State.objects.create(project=hidden, name="Hidden", default=True)
    private = Issue.objects.create(project=hidden, name="Not visible")
    IssueRelation.objects.create(project=project, issue=anchor, related_issue=private, relation_type="duplicate")

    path = _url(project) + f"issues/{anchor.id}/issue-relation/"
    headers = {"HTTP_PLANE_READ": "atpp-v1-primary"}
    ids = [str(i.id) for i in (graded, blank, standard)]
    data = {"relation_type": direction, "issues": [*ids, str(private.id)]}
    created = session_client.post(path, data, format="json", **headers)
    assert created.status_code == 201, created.content
    listing = session_client.get(path, **headers)
    assert listing.status_code == 200 and not listing.json()["duplicate"]
    for response, rows in ((listing, listing.json()[direction]), (created, created.json())):
        assert response.get("Plane-Read") == "atpp-v1-primary" and response["Cache-Control"] == "no-store"
        cards = {card["id"]: card for card in rows}
        assert set(cards) == set(ids)
        assert all(card["state_revision"] == 1 for card in rows)
        assert cards[str(graded.id)]["policy_revision"] == project.policy_revision
        assert cards[str(graded.id)]["atpp"]["code"] == "ATPP-04"
        assert cards[str(blank.id)]["atpp"] is None and "private:run" not in str(rows)
        assert cards[str(standard.id)]["policy_revision"] == control.policy_revision
        assert "atpp" not in cards[str(standard.id)]


@pytest.mark.django_db
def test_workspace_view_uses_each_projects_policy_and_omits_private_facts(session_client, pilot, create_user):
    project, issue, _ = pilot
    blank = Issue.objects.create(project=project, name="Unclassified")
    control = Project.objects.create(workspace=project.workspace, name="Control", identifier="STD")
    ProjectMember.objects.create(project=control, member=create_user, role=15)
    State.objects.create(project=control, name="Intake", group="backlog", default=True)
    control.refresh_from_db()
    standard = Issue.objects.create(project=control, name="Standard", priority="low")
    IssueAssessment.objects.create(issue=standard, kind="bug", code="ATPP-02", inputs={}, status="rated")
    hidden = Project.objects.create(workspace=project.workspace, name="No membership", identifier="OUT")
    State.objects.create(project=hidden, name="Hidden", default=True)
    Issue.objects.create(project=hidden, name="Not visible")

    path = f"/api/workspaces/{project.workspace.slug}/issues/"
    r = session_client.get(path, {"layout": "spreadsheet", "sub_issue": "false"}, HTTP_PLANE_READ="atpp-v1-primary")
    assert r.status_code == 200, r.content
    assert r.get("Plane-Read") == "atpp-v1-primary" and r["Cache-Control"] == "no-store"
    cards = {card["id"]: card for card in r.json()["results"]}
    assert set(cards) == {str(i.pk) for i in (issue, blank, standard)}
    assert cards[str(issue.pk)]["atpp"]["code"] == "ATPP-04"
    assert cards[str(issue.pk)]["atpp"]["scope"] == "OutOfPhase"
    assert cards[str(issue.pk)]["state_revision"] == 1
    assert cards[str(issue.pk)]["policy_revision"] == project.policy_revision
    assert cards[str(blank.pk)]["atpp"] is None
    assert cards[str(standard.pk)]["policy_revision"] == control.policy_revision
    assert "atpp" not in cards[str(standard.pk)] and cards[str(standard.pk)]["priority"] == "low"
    assert "private:run" not in str(cards)


@pytest.mark.django_db
@pytest.mark.parametrize("route", ["issues/", "v2/issues/", "issues/{pk}/", "issues/list/", "issues-detail/", "number"])
def test_web_field_selector_cannot_expand_private_data(session_client, pilot, route):
    project, issue, _ = pilot
    if route == "number":
        path = f"/api/workspaces/{project.workspace.slug}/work-items/{project.identifier}-{issue.sequence_id}/"
    else:
        path = _url(project) + route.format(pk=issue.pk)
    params = {"issues": str(issue.pk)} if route == "issues/list/" else {}
    for fields in ("id", "atpp,policy_revision,state_revision", "id,assessment__inputs,atpp"):
        response = session_client.get(path, {**params, "fields": fields})
        assert response.status_code == 200, response.content
        data = response.json()
        if isinstance(data, list):
            data = data[0]
        elif "results" in data:
            data = data["results"][0]
        assert set(data) == set(fields.split(",")) - {"assessment__inputs"}
        if "atpp" in data:
            assert data["atpp"]["code"] == "ATPP-04" and "private:run" not in str(data)


@pytest.mark.django_db
def test_grouped_cards_keep_grouping_keys_private_when_not_selected(session_client, pilot):
    project, issue, terminal = pilot
    closed = Issue.objects.create(project=project, state=terminal, name="Unclassified")
    response = session_client.get(_url(project) + "issues/", {"group_by": "state__group", "fields": "id,atpp"})
    assert response.status_code == 200, response.content
    groups = response.json()["results"]
    assert groups["completed"]["results"] == [{"id": str(closed.id), "atpp": None}]
    (card,) = groups["started"]["results"]
    assert set(card) == {"id", "atpp"}
    assert card["id"] == str(issue.id) and card["atpp"]["code"] == "ATPP-04"


@pytest.mark.django_db
def test_missing_or_stale_projection_cannot_enrich_detached_rows(pilot):
    project, issue, _ = pilot
    with pytest.raises(APIException, match="projection_incomplete"):
        web_rows(Issue.objects.filter(project=project), ["id"])
    detached = Issue.objects.get(pk=issue.pk)
    Issue._base_manager.filter(pk=issue.pk).update(priority="medium")
    IssueAssessment.objects.filter(issue=issue).update(code="ATPP-06", revision=2)
    with pytest.raises(APIException, match="projection_incomplete"):
        IssueDetailSerializer(detached).data
    # Explicit projections that do not request assessment facts do not hydrate them.
    assert str(IssueSerializer(detached, fields=["id"]).data["id"]) == str(issue.pk)
