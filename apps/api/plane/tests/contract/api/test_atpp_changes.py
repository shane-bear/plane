# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Protected mutations on the same PostgreSQL rows through both native aliases."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import connections
from django.utils import timezone
from rest_framework.test import APIClient

from plane.db.models import (
    AssessmentEvent,
    BandEvent,
    Issue,
    IssueActivity,
    IssueAssessment,
    IssueComment,
    IssueSequence,
    Project,
    ProjectMember,
    State,
    WorkspaceMember,
)

pytestmark = [pytest.mark.contract, pytest.mark.django_db, pytest.mark.usefixtures("mock_celery", "mock_redis")]
PRIMARY = "atpp-v1-primary"


@pytest.fixture
def project(workspace, create_user):
    project = Project.objects.create(
        name="Transit",
        identifier="TRN",
        workspace=workspace,
        priority_mode="atpp",
        development_phase="Explore",
        phase_ref="policy:07",
        atpp_ideas=True,
        guest_view_all_features=True,
    )
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    State.objects.create(project=project, name="Intake", group="backlog", default=True)
    State.objects.create(project=project, name="Testing", group="started")
    State.objects.create(project=project, name="Released", group="completed")
    project.refresh_from_db()
    return project


def _root(project, *, web=False):
    api = "/api" if web else "/api/v1"
    return f"{api}/workspaces/{project.workspace.slug}/projects/{project.id}/atpp/v1/"


def _client(token):
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=token, HTTP_PLANE_READ=PRIMARY)
    return client


def _web(user):
    client = APIClient()
    client.force_authenticate(user=user)
    client.credentials(HTTP_PLANE_READ=PRIMARY)
    return client


@pytest.fixture
def agent(api_token):
    return _client(api_token.token)


@pytest.fixture
def payload(project):
    return {
        "if_policy_revision": project.policy_revision,
        "name": "Boarding stops the main route",
        "state": str(State.objects.get(project=project, group="backlog").id),
        "external_source": "  transit\t",
        "external_id": 0,
        "atpp": {
            "kind": "bug",
            "severity": "S1",
            "probability": "P2",
            "direct_requirement": False,
            "evidence": "run:A",
            "tr": {"untested": True},
        },
    }


def _send(method, url, data, expected=200):
    response = method(url, data, format="json")
    assert response.status_code == expected, response.data
    assert response["Plane-Read"] == PRIMARY
    return response.json()


@pytest.fixture
def item(agent, project, payload):
    return _send(agent.post, _root(project) + "work-items/", payload, 201)


def _grade(project, revision, evidence, **inputs):
    return {
        "if_policy_revision": project.policy_revision,
        "atpp": {"revision": revision, "change_reason": "Reviewed cohort", "evidence": evidence, **inputs},
    }


def _guards(item, project, group="started"):
    return {
        "if_policy_revision": project.policy_revision,
        "if_state_revision": item["state_revision"],
        "if_state": item["state"],
        "state": str(State.objects.get(project=project, group=group).id),
    }


def _note(guards):
    return {
        **guards,
        "external_source": " transit ",
        "external_id": f"atpp-note:v1:{uuid4()}",
        "access": "INTERNAL",
        "comment_html": '<p onclick="unsafe()">Testing requested</p>',
    }


def test_snapshot_and_same_band_regrade(agent, project, payload, create_user, django_capture_on_commit_callbacks):
    # Do not consume a queued job. Replay the display callbacks against the
    # later state to check identity deduplication and frozen event values.
    root = _root(project)
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        item = _send(agent.post, root + "issues/", payload, 201)
        assert item["name"] == payload["name"]
        assert item["external_source"] == "transit" and item["external_id"] == "0"
        assert item["atpp"]["scope"] == "OutOfPhase"
        assert item["priority"] == "high"
        assert item["created_by"] == str(create_user.id)
        url = root + f"work-items/{item['id']}/"
        web = _web(create_user)
        web_url = _root(project, web=True) + f"issues/{item['id']}/"
        correction = _grade(project, 1, "run:B", probability="P1")
        changed = _send(web.patch, web_url, correction)
        assert changed["atpp"]["code"] == "ATPP-02" and changed["atpp"]["scope"] == "InPhase"
        assert changed["priority"] == "high"
        stale = _send(agent.patch, url, correction, 409)
        assert stale == {"code": "revision_conflict", "expected_revision": 1, "current_revision": 2}
        assert _send(agent.patch, url, _grade(project, 2, "run:B")) == changed
        last = _send(agent.patch, url, _grade(project, 2, "run:C", probability="P3"))
        assert last["priority"] == "medium" and last["state_revision"] == 1
        assert not IssueActivity.objects.filter(issue_id=item["id"]).exists()
    for callback in callbacks:
        callback()
    events = list(AssessmentEvent.objects.filter(issue_id=item["id"]).order_by("revision"))
    assert [e.after["code"] for e in events] == ["ATPP-04", "ATPP-02", "ATPP-06"]
    assert [e.revision for e in events] == [1, 2, 3]
    assert [e.previous_priority for e in events] == ["none", "high", "high"]
    assert [e.evidence for e in events] == ["run:A", "run:B", "run:C"]
    assert events[0].before is None and events[1].before == events[0].after and events[2].before == events[1].after
    assert all(e.actor == create_user and e.policy["phase_ref"] == "policy:07" for e in events)
    assert not BandEvent.objects.filter(issue_id=item["id"]).exists()
    activities = IssueActivity.objects.filter(issue_id=item["id"])
    assert set(activities.values_list("id", "field", "new_value")) == {(e.id, "atpp", e.after["code"]) for e in events}
    detail = agent.get(url).json()
    assert detail["atpp"] == last["atpp"]
    history = agent.get(url + "history/", {"pagination": "stable"}).json()
    assert [row["after"]["code"] for row in history["results"]] == ["ATPP-06", "ATPP-02", "ATPP-04"]


def test_keyless_web_item_and_first_grade(project, payload, agent, create_user):
    web = _web(create_user)
    keyless = {k: v for k, v in payload.items() if not k.startswith("external_")}
    _send(agent.post, _root(project) + "issues/", keyless, 400)
    created = _send(web.post, _root(project, web=True) + "work-items/", keyless, 201)
    updated = _send(agent.patch, _root(project) + f"issues/{created['id']}/", _grade(project, 1, "run:updated"))
    assert updated["atpp"]["revision"] == 2 and updated["atpp"]["code"] == "ATPP-04"
    assert updated["external_source"] is None and updated["external_id"] is None
    legacy = Issue.objects.create(project=project, state_id=payload["state"], name="[ATPP-01] Captions", priority="low")
    patch = _grade(project, 0, **payload["atpp"])
    graded = _send(agent.patch, _root(project) + f"work-items/{legacy.pk}/", patch)
    assert graded["atpp"]["revision"] == 1 and graded["priority"] == "high"
    assert graded["name"] == legacy.name and graded["legacy_title_conflict"] is True
    assert AssessmentEvent.objects.get(issue=legacy).previous_priority == "low"


def test_conversion_preserves_decisions_and_evidence_not_incompatible_inputs(agent, project, item):
    url = _root(project) + f"issues/{item['id']}/"
    gap = _grade(project, 1, "run:gap", probability=None, needed_evidence="Representative cohort")
    incomplete = _send(agent.patch, url, gap)
    assert incomplete["atpp"]["code"] == "ATPP-11" and incomplete["priority"] == "none"
    assert incomplete["atpp"]["severity"] == "S1" and incomplete["atpp"]["scope"] == "Undecidable"
    completed = _send(agent.patch, url, _grade(project, 2, "run:cohort", probability="P1"))
    assert completed["atpp"]["code"] == "ATPP-02" and not completed["atpp"].get("needed_evidence")
    _send(agent.patch, url, _grade(project, 3, "run:idea", kind="idea"), 400)
    idea = _send(agent.patch, url, _grade(project, 3, "run:idea", kind="idea", decision_ref="owner:1"))
    assert idea["priority"] == "none" and idea["atpp"]["code"] is None and idea["atpp"]["status"] == "pending"
    task = _grade(
        project,
        4,
        "run:plan",
        kind="task",
        task_anchor="05",
        rationale="Schedule the route review",
        subtype="level-design",
        decision_ref="owner:2",
    )
    planned = _send(agent.patch, url, task)
    assert planned["priority"] == "medium" and planned["atpp"]["scope"] == "Task"
    assert planned["atpp"]["subtype"] == "level-design" and planned["atpp"]["severity"] is None
    grade = IssueAssessment.objects.get(issue_id=item["id"])
    assert not {"severity", "probability", "tr", "needed_evidence"}.intersection(grade.inputs)
    conversion = AssessmentEvent.objects.get(issue_id=item["id"], revision=4)
    assert conversion.before["evidence"] == "run:cohort" and conversion.after["decision_ref"] == "owner:1"


def test_conflict_does_not_disclose_hidden_or_deleted_claims(project, agent, payload):
    # Setup below ordinary guards: these rows model pre-upgrade metadata.
    owner = Issue.objects.create(project=project, state_id=payload["state"], name="Internal", is_draft=True)
    old = Issue._base_manager.filter(pk=owner.id)
    old.update(external_source="\u2002transit\t", external_id=" 0 ")
    url = _root(project) + "work-items/"
    assert _send(agent.post, url, payload, 409) == {"code": "key_conflict"}
    old.update(is_draft=False, deleted_at=timezone.now())
    assert _send(agent.post, url, payload, 409) == {"code": "key_conflict"}
    assert Issue.all_objects.filter(project=project).count() == 1
    assert not AssessmentEvent.objects.filter(issue=owner).exists()


def test_operation_boundaries_and_state_aba(project, item, agent):
    url = _root(project) + f"issues/{item['id']}/"
    foreign = Project.objects.create(workspace=project.workspace, name="River", identifier="RVR")
    wrong_state = State.objects.create(project=foreign, name="Testing", group="started")
    guards = _guards(item, project)
    grade = _grade(project, 1, "run:B")
    for body in (
        {**grade, **guards},
        {**grade, "priority": "urgent"},
        {**grade, "atpp": None},
        _grade(project, 1, "run:B", code="ATPP-01"),
        _grade(project, 1, "run:B", confirm_review=True),
        _grade(project, True, "run:B"),
        {**guards, "state": str(wrong_state.pk)},
        {**guards, "if_state_revision": True},
    ):
        _send(agent.patch, url, body, 400)
    assert _send(agent.patch, url, {**guards, "state": item["state"]})["state_revision"] == 1
    started = _send(agent.patch, url, guards)
    assert started["state_revision"] == 2 and started["atpp"] == item["atpp"]
    restored = _send(agent.patch, url, _guards(started, project, "backlog"))
    assert restored["state"] == item["state"] and restored["state_revision"] == 3
    assert _send(agent.patch, url, guards, 409)["code"] == "state_conflict"
    assert _send(agent.patch, url, {**guards, "state": item["state"]}, 409)["code"] == "state_conflict"
    assert _send(agent.patch, url, grade)["state_revision"] == 3
    assert _send(agent.patch, url, grade, 409)["code"] == "revision_conflict"


def test_injected_event_failure_rolls_back_both_writes(project, agent, payload, monkeypatch):
    root = _root(project) + "issues/"
    item = _send(agent.post, root, payload, 201)
    url = root + f"{item['id']}/"

    def refuse_event(*args, **kwargs):
        raise RuntimeError("synthetic audit failure")

    monkeypatch.setattr(AssessmentEvent, "save", refuse_event)
    _send(agent.patch, url, _grade(project, 1, "run:B", probability="P3"), 500)
    _send(agent.post, root, {**payload, "external_id": "second"}, 500)
    assert Issue.objects.get(project=project).priority == "high"
    assert IssueSequence.objects.filter(project=project).count() == 1
    assert IssueAssessment.objects.get(issue_id=item["id"]).revision == 1
    assert AssessmentEvent.objects.get(issue_id=item["id"]).evidence == "run:A"


def test_disable_edit_restore_and_confirm_once(agent, item, project):
    root = _root(project)
    url = root + f"issues/{item['id']}/"
    _send(agent.patch, url, _grade(project, 1, "run:B", probability="P1"))
    stale = _grade(project, 2, "run:B", confirm_review=True)
    decision = {"if_policy_revision": project.policy_revision, "priority_mode": "standard", "decision_ref": "owner:1"}
    _send(agent.patch, root + "policy/", decision)
    issue = Issue.objects.get(pk=item["id"])
    for priority in ("low", "high"):
        issue.priority = priority
        issue.save(update_fields=["priority"])
    project.refresh_from_db()
    _send(agent.patch, url, _grade(project, 2, "run:B"), 400)
    _send(
        agent.patch,
        root + "policy/",
        {
            "if_policy_revision": project.policy_revision,
            "priority_mode": "atpp",
            "development_phase": "Build",
            "phase_ref": "policy:08",
            "decision_ref": "owner:2",
        },
    )
    project.refresh_from_db()
    assert _send(agent.patch, url, stale, 409)["code"] == "policy_conflict"
    disputed = agent.get(url).json()
    assert disputed["atpp"]["status"] == "review_required" and disputed["atpp"]["code"] is None
    assert [e["after"] for e in disputed["band_history"]] == ["low", "high"]
    assert _send(agent.patch, url, _grade(project, 2, "run:B"), 409)["code"] == "review_required"
    confirm = _grade(project, 2, "run:B", confirm_review=True)
    result = _send(agent.patch, url, confirm)
    assert result["atpp"]["revision"] == 3 and result["atpp"]["code"] == "ATPP-02"
    assert _send(agent.patch, url, confirm, 409)["code"] == "revision_conflict"
    event = AssessmentEvent.objects.get(issue=issue, revision=3)
    assert event.before["status"] == "review_required" and event.policy["phase_ref"] == "policy:08"
    assert AssessmentEvent.objects.get(issue=issue, revision=1).after["scope"] == "OutOfPhase"


def test_note_is_a_separate_verified_bound_effect(project, agent, item, create_bot_user, workspace):
    url = _root(project) + f"issues/{item['id']}/"
    comments = url + "comments/"
    guards = _guards(item, project)
    body = _note(guards)
    pair = {key: body[key] for key in ("external_source", "external_id")}
    _send(agent.post, comments, {**body, "comment_html": "<p> </p>"}, 400)
    _send(agent.post, comments, {**body, "if_state_revision": 0}, 409)
    assert not IssueComment.objects.filter(issue_id=item["id"]).exists()
    note = _send(agent.post, comments, body, 201)
    assert note["binding"] == guards and note["actor"] == item["created_by"]
    assert note["comment_html"] == "<p>Testing requested</p>" and note["external_source"] == "transit"
    assert _send(agent.post, comments, body, 409) == {"code": "key_conflict"}
    assert agent.get(comments, pair).json() == note
    assert agent.get(comments, {**pair, "per_page": 1}).status_code == 400
    assert agent.get(comments, {**pair, "external_source": ["transit", "transit"]}).status_code == 400
    assert agent.get(url).json()["state_revision"] == 1
    bound = {**guards, "if_note_id": note["id"]}
    other = _guards(item, project, "completed")
    assert _send(agent.patch, url, {**bound, **other}, 409)["code"] == "state_conflict"
    WorkspaceMember.objects.create(workspace=workspace, member=create_bot_user, role=15)
    member = ProjectMember.objects.create(project=project, member=create_bot_user, role=15)
    second = _web(create_bot_user)
    web_url = _root(project, web=True) + f"issues/{item['id']}/"
    assert _send(second.patch, web_url, bound, 409)["code"] == "state_conflict"
    member.role = 5
    member.save(update_fields=["role"])
    assert second.get(web_url).status_code == 200
    assert second.get(web_url + "comments/", pair).status_code == 404
    _send(second.patch, web_url, guards, 403)
    moved = _send(agent.patch, url, bound)
    assert moved["state"] == guards["state"] and moved["state_revision"] == 2
    assert agent.get(comments, pair).json() == note
    assert _send(agent.patch, url, bound, 409)["code"] == "state_conflict"


def test_edited_and_deleted_notes_do_not_authorize_or_release_keys(project, item, agent):
    url = _root(project) + f"work-items/{item['id']}/"
    comments = url + "comments/"
    guards = _guards(item, project)
    body = _note(guards)
    note = _send(agent.post, comments, body, 201)
    bound = {**guards, "if_note_id": note["id"]}
    pair = {"external_source": note["external_source"], "external_id": note["external_id"]}
    # Simulate inconsistent historic edits below the ordinary write guards.
    row = IssueComment._base_manager.filter(pk=note["id"])
    row.update(comment_html="<p>Changed</p>")
    _send(agent.patch, url, bound, 409)
    assert agent.get(comments, pair).status_code == 409
    row.update(comment_html=note["comment_html"], access="EXTERNAL")
    _send(agent.patch, url, bound, 409)
    row.update(access=note["access"], deleted_at=timezone.now())
    assert agent.get(comments, pair).status_code == 404
    assert _send(agent.post, comments, body, 409) == {"code": "key_conflict"}
    _send(agent.patch, url, bound, 409)
    assert Issue.objects.get(pk=item["id"]).state_revision == 1


def _race(token, method, operations):
    start = Barrier(len(operations), timeout=10)

    def send(operation):
        url, body = operation
        try:
            client = _client(token)
            start.wait()
            response = getattr(client, method)(url, body, format="json")
            return response.status_code, response.json()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(operations)) as pool:
        return sorted(pool.map(send, operations), key=lambda result: result[0])


@pytest.mark.django_db(transaction=True)
def test_concurrent_normalized_create_regrade_and_note_across_aliases(api_token, project, payload):
    paths = [_root(project) + alias + "/" for alias in ("issues", "work-items")]
    other = {**payload, "external_id": " 0 ", "external_source": "transit"}
    created, collision = _race(api_token.token, "post", [(paths[0], payload), (paths[1], other)])
    assert created[0] == 201 and collision == (409, {"code": "key_conflict"})
    item = created[1]
    paths = [path + f"{item['id']}/" for path in paths]
    operations = [(url, _grade(project, 1, f"run:{i}")) for i, url in enumerate(paths)]
    winner, stale = _race(api_token.token, "patch", operations)
    assert winner[0] == 200 and stale[0] == 409 and stale[1]["code"] == "revision_conflict"
    committed = AssessmentEvent.objects.get(issue_id=item["id"], revision=2)
    assert committed.after["evidence"] == winner[1]["atpp"]["evidence"]
    note = _note(_guards(item, project))
    written, conflict = _race(api_token.token, "post", [(url + "comments/", note) for url in paths])
    assert written[0] == 201 and conflict == (409, {"code": "key_conflict"})
    assert str(IssueComment.all_objects.get(issue_id=item["id"]).pk) == written[1]["id"]
    assert Issue.objects.get(project=project).state_revision == 1


@pytest.mark.django_db(transaction=True)
def test_policy_and_grade_use_one_serial_order(project, api_token, item):
    root = _root(project)
    policy = {
        "if_policy_revision": project.policy_revision,
        "development_phase": "Build",
        "phase_ref": "policy:08",
        "decision_ref": "decision:second",
    }
    operations = [
        (root + "policy/", policy),
        (root + f"work-items/{item['id']}/", _grade(project, 1, "run:B")),
    ]
    results = _race(api_token.token, "patch", operations)
    project.refresh_from_db()
    assert project.development_phase == "Build" and project.policy_revision == policy["if_policy_revision"] + 1
    events = AssessmentEvent.objects.filter(issue_id=item["id"])
    if results[1][0] == 409:
        assert results[1][1]["code"] == "policy_conflict" and events.count() == 1
    else:
        assert [code for code, _ in results] == [200, 200]
        event = events.get(revision=2)
        assert event.policy["phase_ref"] == "policy:07" and event.after["scope"] == "OutOfPhase"


@pytest.mark.django_db(transaction=True)
def test_legacy_and_native_create_share_the_sequence_and_reservation(project, payload, api_token):
    legacy = {k: v for k, v in payload.items() if k not in {"atpp", "if_policy_revision"}}
    legacy.update(external_source="transit", external_id="0")
    operations = [
        (_root(project) + "issues/", payload),
        (_root(project).removesuffix("atpp/v1/") + "work-items/", legacy),
    ]
    created, conflict = _race(api_token.token, "post", operations)
    assert (created[0], conflict[0]) == (201, 409)
    issue = Issue.all_objects.get(project=project)
    assert str(issue.pk) == created[1]["id"]
    assert IssueSequence.objects.get(project=project).issue_id == issue.id
    assert (issue.external_source, issue.external_id) == ("transit", "0")
