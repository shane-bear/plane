# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Contract 1 reads exercise the real external API and its two aliases."""

from datetime import UTC, date, datetime

import pytest
from rest_framework.test import APIClient

from plane.db.models import (
    APIToken,
    AssessmentEvent,
    BandEvent,
    Intake,
    IntakeIssue,
    Issue,
    IssueActivity,
    IssueAssessment,
    IssueAssignee,
    IssueComment,
    IssueLabel,
    Label,
    Project,
    ProjectMember,
    State,
    User,
    WorkspaceMember,
)

pytestmark = [pytest.mark.contract, pytest.mark.django_db]
PRIMARY = "atpp-v1-primary"
FIELDS = (
    "id,project,sequence_id,name,created_at,state,state_group,state_revision,is_draft,archived_at,"
    "external_source,external_id,priority,atpp,policy_revision"
)
STAMP = datetime(2024, 2, 3, 4, 5, 6, 789012, tzinfo=UTC)
STABLE = {"pagination": "stable", "per_page": 2}


@pytest.fixture
def project(workspace, create_user):
    project = Project.objects.create(
        name="Read contract",
        identifier="READ",
        workspace=workspace,
        priority_mode="atpp",
        development_phase="Explore",
        phase_ref="synthetic:1",
        intake_view=True,
    )
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    State.objects.create(project=project, name="Queue", group="backlog", default=True)
    project.refresh_from_db()
    return project


@pytest.fixture
def root(project):
    return f"/api/v1/workspaces/{project.workspace.slug}/projects/{project.pk}/"


@pytest.fixture
def guest(project):
    user = User.objects.create(email="guest@example.invalid", username="read-guest")
    WorkspaceMember.objects.create(workspace=project.workspace, member=user, role=5)
    ProjectMember.objects.create(project=project, member=user, role=5)
    token = APIToken.objects.create(user=user, label="Read contract")
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=token.token)
    return user, client


def get(client, path, params=None, status=200):
    response = client.get(path, params, HTTP_PLANE_READ=PRIMARY)
    assert response.status_code == status, response.content
    assert response["Plane-Read"] == PRIMARY
    assert "no-store" in response["Cache-Control"]
    return response.json()


def item(project, name="Report", *, owner=None, **kwargs):
    row = Issue(project=project, name=name, **kwargs)
    row.save(created_by_id=(owner or project.workspace.owner).pk)
    return row


def bug(issue, code="04", *, disputed=False, direct=False):
    axes = {"02": ("S1", "P1"), "04": ("S1", "P2"), "11": ("S1", None)}
    severity, probability = axes[code]
    return IssueAssessment.objects.create(
        issue=issue,
        kind="bug",
        inputs={"severity": severity, "probability": probability, "evidence": "run:private", "tr": {"untested": True}},
        direct_requirement=direct,
        code=f"ATPP-{code}",
        status="needs_evidence" if code == "11" else "rated",
        review_required=disputed,
    )


def ids(page):
    assert page["count"] == len(page["results"])
    assert page["next_page_results"] is (page["next_cursor"] is not None)
    return [row["id"] for row in page["results"]]


def test_alias_number_key_and_legacy_provenance(api_key_client, project, root):
    issue = item(project, "[ATPP-04][bug] Test", external_source="source", external_id="0", priority="high")
    bug(issue, "02")
    blank = item(project, "[ATPP-01] Hint only")
    by_key = get(api_key_client, root + "issues/", {"external_source": " source ", "external_id": " 0 "})
    by_number = get(api_key_client, f"/api/v1/workspaces/{project.workspace.slug}/work-items/READ-{issue.sequence_id}/")
    assert get(api_key_client, root + f"work-items/{issue.id}/") == by_number == by_key
    assert by_key["atpp"]["tr"] == {"untested": True}
    assert by_key["atpp"]["scope"] == "InPhase"
    assert by_key["atpp"]["code"] == "ATPP-02"
    assert by_key["legacy_title_conflict"] is True
    assert by_key["state_revision"] == 1
    rows = get(api_key_client, root + "work-items/", STABLE)["results"]
    by_id = {row["id"]: row for row in rows}
    assert by_id[str(blank.id)]["atpp"] is None and by_id[str(blank.id)]["legacy_title_hint"] == "ATPP-01"
    assert "tr" not in by_id[str(issue.id)]["atpp"]
    assert all(set(FIELDS.split(",")).issubset(row) for row in rows)


def test_standard_omits_stored_grade_and_rejects_grade_features(api_key_client, project, root):
    issue = item(project, priority="medium")
    bug(issue)
    Project._base_manager.filter(pk=project.pk).update(priority_mode="standard")
    path = root + "issues/"
    page = get(api_key_client, path, {**STABLE, "priority": "medium"})
    assert ids(page) == [str(issue.pk)]
    assert "atpp" not in page["results"][0]
    assert "atpp" not in get(api_key_client, path + f"{issue.id}/")
    for params in ({"atpp_status": "unclassified"}, {"order_by": "atpp_code"}, {"fields": FIELDS}):
        get(api_key_client, path, params, 400)
    get(api_key_client, root + f"atpp/v1/work-items/{issue.id}/history/", STABLE, 400)


@pytest.mark.parametrize(
    "params",
    [
        {"atpp_code": "ATPP-02,"},
        {"atpp_kind": "Bug"},
        {"atpp_status": "rated,unknown"},
        {"atpp_scope": "inphase"},
        {"atpp_code": ["ATPP-02", "ATPP-04"]},
        {"fields": FIELDS.removeprefix("id,")},
        {"fields": FIELDS.replace(",atpp,", ",")},
        {"expand": "state"},
        {"external_source": " "},
        {"external_id": "missing-source"},
        {"external_id": "id", "external_source": "source", "atpp_kind": "bug"},
        {"external_id": "id", "external_source": "source", "pagination": "stable"},
        {"external_id": ["x", "y"], "external_source": "source"},
        {"pagination": "stable", "order_by": "atpp_code"},
        {"pagination": "stable", "updated_after": "2026-05-01T00:00:00"},
        {"pagination": "stable", "ignore": "me"},
        {"pagination": "stable", "per_page": "0"},
        {"pagination": "stable", "cursor": "sc1.other-protocol"},
    ],
)
def test_invalid_query_on_empty_pool(api_key_client, root, params):
    get(api_key_client, root + "work-items/", params, 400)


def test_filters_projection_and_cursor_equivalence(api_key_client, project, root, create_user, guest):
    label = Label.objects.create(project=project, workspace=project.workspace, name="Playtest")
    visible = [item(project, str(i), priority="high") for i in range(4)]
    for i, issue in enumerate(visible):
        bug(issue, "02" if i == 0 else "04")
        IssueLabel.objects.create(project=project, issue=issue, label=label)
        IssueAssignee.objects.create(project=project, issue=issue, assignee=create_user)
    IssueAssignee.objects.filter(issue=visible.pop()).delete()
    bug(item(project, "No labels", priority="high"))
    Issue._base_manager.filter(project=project).update(created_at=STAMP)
    expected = sorted((str(issue.pk) for issue in visible), reverse=True)
    fields = FIELDS + ",labels,assignees"
    path = root + "work-items/"
    params = {
        **STABLE,
        "fields": fields,
        "expand": "labels,assignees",
        "atpp_code": " ATPP-04,ATPP-02,ATPP-04 ",
        "atpp_status": "rated",
        "label": str(label.id).upper(),
        "assignee": str(create_user.pk),
        "priority": "high",
        "updated_after": "2001-01-01T08:00:00+08:00",
    }
    page = get(api_key_client, path, params)
    assert ids(page) == expected[:2]
    assert page["results"][0]["labels"][0]["id"] == str(label.pk)
    assert page["results"][0]["assignees"][0]["id"] == str(create_user.pk)
    assert page["applied_atpp_filters"] == {"atpp_code": ["ATPP-02", "ATPP-04"], "atpp_status": ["rated"]}
    assert page["selection"]["fields"] == sorted(fields.split(","))
    assert page["selection"]["updated_after"] == "2001-01-01T00:00:00.000000+00:00"
    equivalent = {
        **params,
        "cursor": page["next_cursor"],
        "order_by": "-created_at",
        "lifecycle": "all",
        "population": "regular",
        "fields": ",".join(reversed(fields.split(","))),
        "expand": "assignees,labels",
        "atpp_code": "ATPP-02,ATPP-04",
        "label": label.pk.hex,
        "updated_after": "2001-01-01T00:00:00Z",
    }
    Issue._base_manager.filter(pk=expected[1]).update(deleted_at=STAMP)
    last = get(api_key_client, root + "issues/", equivalent)
    assert ids(last) == expected[2:] and last["next_cursor"] is None
    assert last["selection"] == page["selection"]
    for change in (
        {"per_page": 1},
        {"population": "visible"},
        {"expand": "labels"},
        {"fields": fields + ",updated_at"},
        {"atpp_code": "ATPP-04"},
        {"cursor": page["next_cursor"] + "x"},
    ):
        get(api_key_client, path, {**equivalent, **change}, 400)
    get(guest[1], path, equivalent, 400)
    Project._base_manager.filter(pk=project.pk).update(policy_revision=project.policy_revision + 1)
    get(api_key_client, path, equivalent, 400)


def test_historical_rules_do_not_join_current_scheduling(api_key_client, root, project):
    current = item(project, "Current", priority="high")
    bug(current)
    previous = item(project, "Earlier scale", priority="high")
    grade = bug(previous, "02")
    grade.rules_version = "ATPP-1.0"
    grade.save()
    path = root + "work-items/"
    ordered = get(api_key_client, path, {"order_by": "atpp_code"})
    assert ids(ordered) == [str(current.id), str(previous.id)]
    historical = ordered["results"][1]["atpp"]
    assert historical["rules_version"] == "ATPP-1.0" and historical["code"] == "ATPP-02"
    assert historical["scope"] is None
    assert not ids(get(api_key_client, path, {"atpp_code": "ATPP-02"}))
    assert not ids(get(api_key_client, path, {"atpp_scope": "InPhase"}))


def test_current_scope_queue_and_disputed_band_history(api_key_client, root, project, create_user):
    ordinary = item(project, "Deferred", priority="high")
    bug(ordinary)
    tied = [item(project, "Admitted", priority="high") for _ in range(2)]
    for row in tied:
        bug(row, "02")
    direct = item(project, "Direct", priority="high")
    bug(direct, direct=True)
    evidence = item(project, "Evidence")
    bug(evidence, "11", direct=True)
    disputed = item(project, "Disputed", priority="high")
    bug(disputed, "02", disputed=True)
    BandEvent.objects.create(issue=disputed, actor=create_user, before="high", after="low", revision=1)
    unclassified = item(project, "Unclassified")
    idea = item(project, "Idea")
    IssueAssessment.objects.create(issue=idea, inputs={}, kind="idea", status="pending")
    path = root + "work-items/"
    queue = get(api_key_client, path, {"order_by": "atpp_code"})
    assert queue["total_count"] == 8
    assert ids(queue)[:4] == sorted(str(row.pk) for row in tied) + [str(direct.pk), str(ordinary.pk)]
    assert set(ids(get(api_key_client, path, {"atpp_code": "ATPP-02"}))) == {str(row.pk) for row in tied}
    assert ids(get(api_key_client, path, {"atpp_scope": "OutOfPhase"})) == [str(ordinary.pk)]
    assert ids(get(api_key_client, path, {"atpp_scope": "Direct"})) == [str(direct.pk)]
    assert ids(get(api_key_client, path, {"atpp_scope": "Undecidable"})) == [str(evidence.pk)]
    assert ids(get(api_key_client, path, {"atpp_status": "unclassified"})) == [str(unclassified.pk)]
    assert ids(get(api_key_client, path, {"atpp_status": "review_required"})) == [str(disputed.pk)]
    detail = get(api_key_client, path + f"{disputed.pk}/")
    assert detail["atpp"]["code"] is detail["atpp"]["scope"] is None
    assert detail["atpp"]["revision"] == 1 and detail["band_history"][0]["after"] == "low"
    Project._base_manager.filter(pk=project.pk).update(development_phase="Build")
    page = get(api_key_client, path, {"atpp_scope": "InPhase", "atpp_code": "ATPP-04"})
    assert ids(page) == [str(ordinary.pk)] and page["results"][0]["atpp"]["scope"] == "InPhase"


def test_exact_cardinality_before_visibility(api_key_client, root, project, guest):
    user, guest_client = guest
    owner = item(project, owner=user)
    path = root + "work-items/"
    params = {"external_source": " Tracker ", "external_id": "0"}
    Issue._base_manager.filter(pk=owner.pk).update(external_source="\u2003Tracker\t", external_id=" 0 ")
    assert get(guest_client, path, params)["id"] == str(owner.pk)
    assert get(guest_client, path, {"external_source": "Tracker"})["total_count"] == 1
    get(api_key_client, path, {**params, "external_source": "tracker"}, 404)
    hidden = item(project, "Other owner's draft", is_draft=True)
    Issue._base_manager.filter(pk=hidden.pk).update(external_source="Tracker", external_id="0", deleted_at=STAMP)
    for client in (api_key_client, guest_client):
        assert get(client, path, params, 409) == {"code": "key_conflict"}
    Issue._base_manager.filter(pk=owner.pk).update(external_id=None)
    deleted_miss = get(guest_client, path, params, 404)
    Issue._base_manager.filter(pk=hidden.pk).update(deleted_at=None)
    assert get(guest_client, path, params, 404) == deleted_miss
    assert get(guest_client, path, {**params, "external_id": "nonexistent"}, 404) == deleted_miss


def test_visible_population_lifecycle_and_child_guards(api_key_client, root, project, guest):
    user, guest_client = guest
    done = State.objects.create(project=project, name="Released", group="completed")
    triage = State.objects.create(project=project, name="Incoming", group="triage", is_triage=True)
    own = item(project, "Managed", owner=user, external_source="managed", external_id="a")
    bug(own)
    terminal = item(project, "Closed", owner=user, state=done, external_source="managed", external_id="b")
    web = item(project, "Web")
    other = item(project, "Other producer", external_source="other")
    path = root + "issues/"
    pool = {"population": "visible"}
    for lifecycle, source, expected in (
        ("active", None, [own, web, other]),
        ("all", None, [own, web, other, terminal]),
        ("active", "managed", [own]),
        ("all", "managed", [own, terminal]),
    ):
        params = {**pool, "lifecycle": lifecycle}
        if source:
            params["external_source"] = source
        rows = get(api_key_client, path, params)
        assert set(ids(rows)) == {str(row.pk) for row in expected}
        assert rows["total_count"] == len(expected)
    draft = item(project, "Draft", owner=user, is_draft=True, external_source="managed", external_id="d")
    archive = item(project, "Archived", owner=user, archived_at=date(2024, 3, 1))
    intake = Intake.objects.create(project=project, name="Inbox")
    incoming = item(project, "Incoming", state=triage, owner=user)
    submission = IntakeIssue(project=project, intake=intake, issue=incoming)
    submission.save(created_by_id=user.pk)
    orphan = item(project, "No intake grant", state=triage, owner=user)
    assert set(ids(get(guest_client, path, pool))) == {str(i.pk) for i in (own, terminal, draft, incoming)}
    assert set(ids(get(guest_client, path))) == {str(i.pk) for i in (own, terminal)}
    assert str(archive.pk) in ids(get(api_key_client, path, pool))
    assert str(orphan.pk) not in ids(get(api_key_client, path, pool))
    assert get(guest_client, path, {"external_source": "managed", "external_id": "d"})["is_draft"]
    assert "evidence" not in get(guest_client, path + f"{own.pk}/")["atpp"]
    for suffix in ("", "comments/", "activities/"):
        get(api_key_client, path + f"{draft.pk}/{suffix}", pool, 404)
        get(guest_client, path + f"{draft.pk}/{suffix}", None, 404)
        get(guest_client, path + f"{draft.pk}/{suffix}", pool)
        get(guest_client, path + f"{web.pk}/{suffix}", pool, 404)
    get(guest_client, root + f"atpp/v1/issues/{own.id}/history/", STABLE, 403)
    comments = path + f"{own.pk}/comments/"
    for access in ("INTERNAL", "EXTERNAL"):
        IssueComment.objects.create(
            project=project, issue=own, actor=user, access=access, comment_html=f"<p>{access}</p>"
        )
    assert [row["access"] for row in get(guest_client, comments, STABLE)["results"]] == ["EXTERNAL"]
    assert len(ids(get(api_key_client, comments, STABLE))) == 2


def test_state_catalog_and_cross_project_cursor(api_key_client, root, project, create_user):
    for name in ("Playtest", "QA", "Release"):
        State.objects.create(project=project, name=name, group="started")
    State.objects.create(project=project, name="Triage", group="triage", is_triage=True)
    project.refresh_from_db()
    first = get(api_key_client, root + "states/", STABLE)
    assert first["policy_revision"] == project.policy_revision
    params = {**STABLE, "cursor": first["next_cursor"]}
    second = get(api_key_client, root + "states/", params)
    catalog = State.objects.filter(project=project).order_by("pk").values_list("pk", flat=True)
    assert ids(first) + ids(second) == [str(pk) for pk in catalog]
    assert second["next_cursor"] is None
    other = Project.objects.create(workspace=project.workspace, name="Other project", identifier="OTHER")
    ProjectMember.objects.create(project=other, member=create_user, role=20)
    get(api_key_client, root.replace(str(project.pk), str(other.pk)) + "states/", params, 400)


@pytest.mark.parametrize("resource,model", [("comments", IssueComment), ("activities", IssueActivity)])
def test_independent_discussion_tails_under_insert(api_key_client, project, root, create_user, resource, model):
    issue = item(project)
    second = item(project, "Independent")
    path = root + f"work-items/{issue.id}/{resource}/"
    rows = [model(workspace=project.workspace, project=project, actor=create_user, issue=issue) for _ in range(201)]
    model.objects.bulk_create(rows)
    model._base_manager.filter(issue=issue).update(created_at=STAMP)
    expected = sorted([str(row.pk) for row in rows], reverse=True)
    if resource == "activities":
        IssueActivity.objects.create(issue=issue, project=project, field="comment", actor=create_user)
    params = {"pagination": "stable", "per_page": 100, "population": "visible", "lifecycle": "all"}
    first = get(api_key_client, path, params)
    assert ids(first) == expected[:100]
    assert all(row["issue"] == str(issue.pk) and row["actor"] == str(create_user.pk) for row in first["results"])
    params["cursor"] = first["next_cursor"]
    other = "activities" if resource == "comments" else "comments"
    get(api_key_client, path.replace(resource, other), params, 400)
    get(api_key_client, path.replace(str(issue.pk), str(second.pk)), params, 400)
    model.objects.create(issue=issue, project=project, actor=create_user)
    middle = get(api_key_client, path, params)
    assert ids(middle) == expected[100:200]
    tail = get(api_key_client, path, {**params, "cursor": middle["next_cursor"]})
    assert ids(tail) == expected[200:] and tail["next_cursor"] is None


def test_history_contiguous_event_time_snapshots_and_head(api_key_client, project, root, create_user):
    issue = item(project)
    path = root + f"atpp/v1/issues/{issue.id}/history/"
    empty = get(api_key_client, path, STABLE)
    assert empty["head_revision"] == 0 and ids(empty) == []
    assert empty["applied_atpp_filters"] == {} and empty["selection"]["order_by"] == "-revision"
    grade = bug(issue)
    grade.revision = 3
    grade.code = "ATPP-06"
    grade.save()
    before = None
    for revision, code in enumerate(("04", "02", "06"), 1):
        after = {"code": f"ATPP-{code}", "scope": "Unfiltered", "revision": revision}
        AssessmentEvent.objects.create(
            issue=issue,
            actor=create_user,
            revision=revision,
            previous_priority="high",
            before=before,
            after=after,
            policy={"development_phase": None},
            reason=f"decision:{revision}",
            evidence=f"evidence:{revision}",
        )
        before = after
    first = get(api_key_client, path, STABLE)
    assert first["head_revision"] == 3
    assert [event["revision"] for event in first["results"]] == [3, 2]
    assert first["results"][0]["before"] == first["results"][1]["after"]
    params = {**STABLE, "cursor": first["next_cursor"]}
    last = get(api_key_client, path.replace("issues/", "work-items/"), params)
    assert last["results"][0]["after"] == {"code": "ATPP-04", "scope": "Unfiltered", "revision": 1}
    assert last["next_cursor"] is None
    IssueAssessment.objects.filter(pk=grade.pk).update(revision=4)
    get(api_key_client, path, params, 400)
    assert get(api_key_client, path, STABLE, 409)["code"] == "scan_incomplete"
