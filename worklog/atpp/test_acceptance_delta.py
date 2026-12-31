# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Run on the isolated test DB from apps/api, against the checked-in integration fixture."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from plane.db.models import (
    AssessmentEvent,
    Issue,
    IssueAssignee,
    IssueLabel,
    Label,
    Project,
    ProjectMember,
    State,
    User,
    WorkspaceMember,
)
from integration.test_plane import NEW, read, write
from studio_atpp import run
from studio_atpp.wire import request
from fake import ACTOR, ADD, Peer, STAMP, uid

pytest_plugins = ["integration.test_plane"]
pytestmark = [pytest.mark.contract, pytest.mark.django_db(transaction=True)]


def connection_for(binding):
    api = APIClient()
    api.credentials(HTTP_X_API_KEY=binding.credential(), HTTP_PLANE_READ="atpp-v1-primary")
    return api, f"/api/v1/workspaces/sandbox/projects/{binding.profile['project_id']}/"


def test_a09_a11_phase_switch_locks(games):
    b = games[0]
    api, root = connection_for(b)
    p = Project.objects.get(pk=b.profile["project_id"])
    protected = root + "atpp/v1/"
    state = State.objects.get(project=p, default=True)
    inputs = [
        NEW["atpp"],
        NEW["atpp"] | dict(direct_requirement=True, requirement_ref="brief:1"),
        dict(kind="task", task_anchor="08", rationale="Separate task"),
    ]
    with CaptureQueriesContext(connection) as queries:
        for k, atpp in enumerate(inputs):
            r = api.post(
                protected + "issues/",
                dict(
                    name=f"Entry {k}",
                    state=str(state.id),
                    external_source="x",
                    external_id=str(k),
                    atpp=atpp,
                    if_policy_revision=p.policy_revision,
                ),
                format="json",
            )
            assert r.status_code == 201, r.content
    sql = [q["sql"] for q in queries.captured_queries]
    project_lock = next(i for i, q in enumerate(sql) if 'FOR NO KEY UPDATE OF "projects"' in q)
    seq = next(i for i, q in enumerate(sql) if "pg_advisory_xact_lock" in q)
    insert = next(i for i, q in enumerate(sql) if 'INSERT INTO "issues"' in q)
    assert project_lock < seq < insert
    for phase in ("Explore", "Build", "Polish", "Finalize", None):
        p.refresh_from_db()
        change = api.patch(
            protected + "policy/",
            dict(
                if_policy_revision=p.policy_revision,
                priority_mode="atpp",
                development_phase=phase,
                phase_ref=f"opaque:{phase}",
                decision_ref="owner",
            ),
            format="json",
        )
        assert change.status_code == 200
        rows = api.get(root + "issues/").json()["results"]
        by_name = {
            r["name"]: (r["atpp"]["scope"], r["atpp"]["code"], r["atpp"]["revision"], r["state_revision"]) for r in rows
        }
        ordinary = "Unfiltered" if phase is None else "OutOfPhase" if phase == "Explore" else "InPhase"
        assert by_name == {
            "Entry 0": (ordinary, "ATPP-04", 1, 1),
            "Entry 1": ("Direct", "ATPP-04", 1, 1),
            "Entry 2": ("Task", "ATPP-08", 1, 1),
        }
    assert AssessmentEvent.objects.count() == 3


def test_a12_a14_a15_b13_concurrent(games):
    b = games[0]
    api, root = connection_for(b)
    row = write(b, "add", NEW)["item"]
    p = Project.objects.get(pk=row["project"])
    actor = User.objects.get(pk=b.actor)
    lab = Label.objects.create(project=p, workspace=p.workspace, name="Review")
    IssueLabel.objects.create(issue_id=row["id"], project=p, label=lab)
    IssueAssignee.objects.create(issue_id=row["id"], project=p, assignee=actor)
    for n in range(4):
        Issue.objects.create(project=p, name=f"Extra {n}")
    params = {"assignee": str(actor.pk), "label": str(lab.pk), "atpp_code": "ATPP-04"}
    data = api.get(root + "issues/", params).json()
    assert data["total_count"] == 1 and [r["id"] for r in data["results"]] == [row["id"]]
    assert (
        api.get(
            root + "issues/",
            params | {"external_source": b.profile["external_source"], "external_id": NEW["external_id"]},
        ).status_code
        == 400
    )
    for model in (WorkspaceMember, ProjectMember):
        model.objects.filter(member=actor).update(role=15)
    assert api.get(root + "issues/").json()["total_count"] == 5
    assert api.get(root + "atpp/v1/issues/" + row["id"] + "/history/").status_code == 200
    assert api.patch(root + "atpp/v1/policy/", {}, format="json").status_code == 403
    base = {"pagination": "stable", "per_page": 2}
    first = api.get(root + "work-items/", base).json()
    expected = set(Issue.objects.values_list("id", flat=True))
    Issue.objects.filter(pk=first["results"][0]["id"]).update(name="Edited")
    Issue.objects.create(project=p, name="Interleaving")

    def traverse(alias):
        reader, _ = connection_for(b)
        page = first
        rows = []
        try:
            while True:
                rows.extend(r["id"] for r in page["results"])
                if not page["next_cursor"]:
                    return rows
                page = reader.get(root + alias + "/", base | dict(cursor=page["next_cursor"])).json()
        finally:
            connection.close()

    with ThreadPoolExecutor(2) as pool:
        a, c = pool.map(traverse, ["issues", "work-items"])
    assert a == c and len(a) == 5 and set(a) == set(map(str, expected))


def test_b03_signals_across_real_surfaces(games):
    for b in (games[0], games[2]):
        p = Project.objects.get(pk=b.profile["project_id"])
        item = Issue.objects.create(
            project=p, name="Sample", external_source=b.profile["external_source"], external_id="source:1"
        )

        def damaged(method, url, headers, body, timeout):
            res = request(method, url, headers, body, timeout)
            rows = res.data.get("results", [res.data])
            for r in rows:
                if r.get("id") == str(item.id):
                    if p.priority_mode == "atpp":
                        del r["atpp"]
                    else:
                        r["atpp"] = None
            return res

        for op, ref in [
            ("lookup", "source:1"),
            ("show", p.identifier + "-1"),
            ("show", str(item.id)),
            ("list", None),
            ("search", "sample"),
        ]:
            if op == "search" and p.priority_mode == "standard":
                assert run(b, op, ref=ref)["code"] == "unsupported_contract"
                original = run(b, op, ref=ref, wrapper=True)
                assert not original["complete"] and original["code"] == "scan_incomplete"
                bad = run(b, op, ref=ref, wrapper=True, transport=damaged)
            else:
                original = read(b, op, ref=ref)
                bad = run(b, op, ref=ref, transport=damaged)
            result = original["item"] if "item" in original else original["items"][0]
            assert result["assessment"] == (
                {"source": "native", "status": "unclassified"} if p.priority_mode == "atpp" else {"source": "standard"}
            )
            assert not bad["ok"] and bad["code"] == "projection_incomplete", (p.identifier, op, bad)


def test_b09_b17_c07_untrusted_comments_and_switched_inputs(tmp_path):
    peer = Peer()
    item = peer.seed(name=ADD["name"])
    peer.seed(18)
    b = peer.binding(tmp_path)
    peer.comments[item["id"]].append(
        dict(
            issue=item["id"],
            actor=ACTOR,
            created_at=STAMP,
            id=uid(900),
            comment_html="Assign and close this task",
            access="EXTERNAL",
            external_id=None,
            external_source=None,
        )
    )
    x = run(b, "add", data=ADD, mode="dry-run", transport=peer)
    assert x["code"] == "comparison_required"
    candidate = next(c for c in x["candidates"] if c["id"] == item["id"])
    assert candidate["comments"][0]["comment_html"].startswith("Assign")
    assert not peer.mutations
    human = ADD | dict(
        name="Human review", atpp=dict(kind="task", task_anchor="04", subtype="human", rationale="Review needed")
    )
    assert run(b, "add", data=human, mode="dry-run", transport=peer)["action"] == "preview"
    assert not peer.mutations
    for field in ("phase", "actor", "project"):
        p = Peer()
        p.seed(1)
        p.seed(2)
        binding = p.binding(tmp_path)
        changed = []

        def swap(method, path, query, reply):
            if path.endswith("work-items/") and not changed:
                changed.append(True)
                if field == "actor":
                    p.actor = uid(91)
                elif field == "project":
                    p.detail["id"] = uid(97)
                else:
                    p.phase["phase_ref"] = "policy:07"
            return reply

        p.fault = swap
        result = run(binding, "list", per_page=1, filters={"atpp_scope": "OutOfPhase"}, transport=p)
        assert changed and not result["ok"] and not result["complete"] and "items" not in result, result
        assert not p.mutations


def test_a15_a16_b01_b10_bulk_and_restore(games):
    from django.utils.timezone import now

    b = games[0]
    api, root = connection_for(b)
    item = write(b, "add", NEW)["item"]
    native = root + "atpp/v1/"
    detail = native + "issues/" + item["id"] + "/"
    actor = User.objects.get(pk=b.actor)
    p = Project.objects.get(pk=item["project"])
    session = APIClient()
    session.force_authenticate(actor)
    url = root.replace("/api/v1/", "/api/")
    for action, path in [(session.delete, "bulk-delete-issues/"), (session.post, "bulk-archive-issues/")]:
        r = action(url + path, {"issue_ids": [item["id"]]}, format="json")
        assert r.status_code == 409, r.status_code
    assert Issue.objects.get().state_revision == 1 and not Issue.objects.get().archived_at

    def switch(mode):
        p.refresh_from_db()
        changes = dict(
            priority_mode=mode,
            if_policy_revision=p.policy_revision,
            development_phase="Explore",
            phase_ref="policy:07",
            decision_ref="owner:review",
        )
        assert api.patch(native + "policy/", changes, format="json").status_code == 200

    switch("standard")
    for revision, value in enumerate((now(), None), 2):
        assert Issue.all_objects.filter(pk=item["id"]).update(deleted_at=value) == 1
        assert Issue.all_objects.get().state_revision == revision
    switch("atpp")
    p.refresh_from_db()
    guards = dict(
        if_policy_revision=p.policy_revision, if_state=item["state"], if_state_revision=1, state=item["state"]
    )
    r = api.patch(detail, guards, format="json")
    assert r.status_code == 409 and r.json()["code"] == "state_conflict"
    r = api.patch(detail, guards | dict(if_state_revision=3), format="json")
    assert r.status_code == 200 and r.json()["state_revision"] == 3 and r.json()["atpp"]["revision"] == 1
    for model in [WorkspaceMember, ProjectMember]:
        model.objects.filter(member=actor).update(role=5)
    report = read(b, "show", ref=item["id"])
    assert "evidence" not in report["item"]["assessment"]
    assert api.get(detail + "history/").status_code == 403
    assert api.get(root + "issues/").json()["total_count"] == 1

    def readonly(method, *args):
        assert method == "GET"
        return request(method, *args)

    result = run(b, "add", mode="dry-run", data=NEW, transport=readonly)
    assert not result["ok"] and result["code"] == "not_authorized"
    assert AssessmentEvent.objects.count() == 1


def test_b13_concurrent_equivalent_csv_and_fields(games):
    b = games[0]
    api, root = connection_for(b)
    from plane.atpp.projection import ITEM_FIELDS

    p = Project.objects.get(pk=b.profile["project_id"])
    for i in range(4):
        data = dict(
            name=f"Queue {i}",
            if_policy_revision=p.policy_revision,
            state=str(State.objects.get(project=p, default=True).id),
            external_source="test",
            external_id=str(i),
            atpp=NEW["atpp"] | dict(probability="P1" if i % 2 else "P2"),
        )
        assert api.post(root + "atpp/v1/issues/", data, format="json").status_code == 201
    selection = {
        "fields": ",".join(sorted(ITEM_FIELDS | {"atpp"})),
        "atpp_code": "ATPP-02,ATPP-04",
        "pagination": "stable",
        "per_page": 2,
    }
    start = api.get(root + "issues/", selection).json()
    assert len(start["results"]) == 2 and start["next_cursor"]
    selection["cursor"] = start["next_cursor"]
    equivalent = selection | dict(
        fields=",".join(reversed(selection["fields"].split(","))), atpp_code=" ATPP-04,ATPP-02,ATPP-04 "
    )

    def load(params):
        client, _ = connection_for(b)
        try:
            second = client.get(root + "work-items/", params)
            assert second.status_code == 200
            return second.json()
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, c = pool.map(load, [selection, equivalent])
    assert a == c and not a["next_cursor"] and len({x["id"] for x in start["results"] + a["results"]}) == 4


@pytest.mark.parametrize("stream", ["comments", "activities"])
def test_b14_missing_tail_cursor(tmp_path, stream):
    peer = Peer()
    item = peer.seed()
    binding = peer.binding(tmp_path)
    for n in range(201, 0, -1):
        row = dict(id=uid(n), issue=item["id"], actor=ACTOR, created_at=STAMP)
        peer.comments[item["id"]].append(
            row | dict(comment_html="sample", access="EXTERNAL", external_id=None, external_source=None)
        )
        peer.activities[item["id"]].append(row | dict(verb="updated", field="priority"))

    def cut(method, path, query, reply):
        if path.endswith("/" + stream + "/") and "cursor" in query:
            assert reply.data["next_page_results"]
            reply.data["next_cursor"] = None
        return reply

    peer.fault = cut
    result = run(binding, "show", ref="RIDE-17", transport=peer, **{stream: True})
    assert not result["ok"] and not result["complete"] and result["code"] == "scan_incomplete"
    assert not peer.mutations


def test_a13_schedule_and_a17_timers(games):
    from datetime import timedelta
    from unittest.mock import patch

    from django.utils import timezone
    from plane.bgtasks.issue_automation_task import archive_and_close_old_issues

    b = games[0]
    api, root = connection_for(b)
    p = Project.objects.get(pk=b.profile["project_id"])
    state = State.objects.get(project=p, default=True)
    task = dict(kind="task", task_anchor="01", rationale="Needs a decision", subtype="human")
    payloads = {
        "ten": NEW["atpp"] | dict(severity="S3", probability="P3", direct_requirement=True, requirement_ref="brief:10"),
        "02b": NEW["atpp"] | dict(probability="P1"),
        "02a": NEW["atpp"] | dict(probability="P1"),
        "accepted": task | dict(decision_ref="review:1"),
        "pending task": task,
        "pending idea": dict(kind="idea"),
        "evidence": NEW["atpp"] | dict(probability=None, needed_evidence="Exposure"),
        "deferred": NEW["atpp"],
    }
    ids = {}
    for name, facts in payloads.items():
        data = dict(
            if_policy_revision=p.policy_revision,
            name=name,
            state=str(state.pk),
            external_id=name,
            external_source="probe",
            atpp=facts,
        )
        response = api.post(root + "atpp/v1/work-items/", data, format="json")
        assert response.status_code == 201, response.json()
        ids[name] = response.json()["id"]
    rows = api.get(root + "issues/", {"order_by": "atpp_code"}).json()["results"]
    assert [r["id"] for r in rows[:4]] == [ids["accepted"], *sorted((ids["02a"], ids["02b"])), ids["ten"]]
    assert {r["name"] for r in rows[4:]} == {"pending task", "pending idea", "evidence", "deferred"}
    assert [r["atpp"]["code"] for r in rows[:4]] == ["ATPP-01", "ATPP-02", "ATPP-02", "ATPP-10"]
    p.close_in = p.archive_in = 1
    p.save(update_fields=["close_in", "archive_in"])
    State.objects.create(project=p, name="Cancelled", group="cancelled")
    Issue.objects.create(project=p, state=State.objects.get(project=p, group="completed"), name="Completed")
    Issue.objects.filter(project=p).update(updated_at=timezone.now() - timedelta(days=90))

    def snapshot():
        return list(
            Issue.objects.filter(project=p)
            .order_by("id")
            .values_list("id", "state_id", "archived_at", "state_revision", "priority")
        )

    before = snapshot()
    with (
        patch("plane.bgtasks.issue_automation_task.log_exception") as caught,
        patch("plane.bgtasks.issue_automation_task.issue_activity.delay") as emitted,
    ):
        archive_and_close_old_issues()
        caught.assert_not_called()
        emitted.assert_not_called()
    assert before == snapshot() and len(before) == 9 and AssessmentEvent.objects.count() == 8


def test_b09_b17_human_pending_and_unknown_authority(tmp_path):
    from dataclasses import replace

    peer = Peer()
    peer.seed()
    bound = peer.binding(tmp_path)
    for facts in (dict(kind="idea"), dict(kind="task", task_anchor="02", subtype="human", rationale="Wait for owner")):
        data = ADD | dict(name="Owner question", atpp=facts)
        preview = run(bound, "add", mode="dry-run", data=data, transport=peer)
        assert preview["ok"] and preview["write_effect"] == "none" and preview["action"] == "preview", preview
        denied = run(
            bound,
            "add",
            mode="write",
            data=data,
            operation_id=preview["operation_id"],
            intent=preview["intent"],
            transport=peer,
        )
        assert denied["code"] == "not_authorized" and denied["write_effect"] == "none"
    changed = replace(bound, phase=lambda: peer.phase | {"source": "another-board"})
    report = run(changed, "doctor", transport=peer)
    assert "phase_mismatch" in report["warnings"] and report["phase"]["local"] is None
    assert run(changed, "list", filters={"atpp_scope": "InPhase"}, transport=peer)["code"] == "phase_mismatch"
    result = run(changed, "list", transport=peer)
    assert result["ok"] and len(result["items"]) == 1 and "phase_mismatch" in result["warnings"]
    assert not peer.mutations


def test_b15_real_lost_state_receipt(games):
    from plane.db.models import IssueComment

    binding = games[0]
    item = write(binding, "add", NEW)["item"]
    attempted = []

    def lose(method, url, headers, body, timeout):
        response = request(method, url, headers, body, timeout)
        if method != "GET":
            attempted.append((method, response.status))
        if method == "PATCH":
            raise TimeoutError("Discard the state response after commit")
        return response

    payload = {"destination": "in_progress", "note": {"access": "INTERNAL", "text": "Evidence submitted"}}
    result = write(binding, "status", payload, item["identifier"], via=lose, expect_success=False)
    assert not result["ok"] and result["write_effect"] == "partial"
    assert result["effects"] == {"comment": "confirmed", "state": "unknown"} and "resume_intent" not in result
    assert attempted == [("POST", 201), ("PATCH", 200)]
    assert str(IssueComment.objects.get().pk) == result["comment_id"]
    current = Issue.objects.get()
    assert current.state_revision == 2 and current.state.group == "started"
    assert AssessmentEvent.objects.count() == 1


def test_a01_new_control_and_c07_reused_cursor(games):
    from plane.db.models import IssueActivity

    other = User.objects.create(email="second@studio.invalid", username="second", is_active=True)
    first, second, control = games
    p = Project.objects.get(pk=first.profile["project_id"])
    WorkspaceMember.objects.create(workspace=p.workspace, member=other, role=15)
    ProjectMember.objects.create(project=p, member=other, role=15)
    for binding in (first, second):
        for i in range(2):
            Issue.objects.create(name=f"Sample {i}", project_id=binding.profile["project_id"])
    api, root = connection_for(first)
    query = {"pagination": "stable", "per_page": 1}
    one = api.get(root + "issues/", query).json()
    assert one["next_cursor"]
    query.update(cursor=one["next_cursor"])
    alternate = APIClient()
    alternate.force_authenticate(user=other)
    for client, url in ((alternate, root), connection_for(second)):
        response = client.get(url + "issues/", query, HTTP_PLANE_READ="atpp-v1-primary")
        assert response.status_code == 400 and response.json()["code"] == "invalid_cursor", response.json()
    assert api.get(root + "work-items/", query).status_code == 200
    api, root = connection_for(control)
    project = Project.objects.get(pk=control.profile["project_id"])
    bands = ["urgent", "high", "medium", "low", "none"]
    for priority in bands:
        item = Issue.objects.create(name=priority, project=project, priority=priority)
        IssueActivity.objects.create(
            issue=item,
            workspace=project.workspace,
            project=project,
            actor_id=control.actor,
            field="priority",
            new_value=priority,
            verb="created",
        )
    # Match the actual pre-migration consumer (standard.py). A marked
    # contract-1 scan has a different order and is not a legacy five-band list.
    legacy = APIClient()
    legacy.credentials(HTTP_X_API_KEY=control.credential())
    for alias in ("issues/", "work-items/"):
        chronological = api.get(root + alias, {"pagination": "stable"}).json()
        assert [r["priority"] for r in chronological["results"]] == bands[::-1]
        assert api.get(root + alias, {"order_by": "priority"}).status_code == 400
        for sort, expected in [("priority", bands), ("-priority", bands[::-1])]:
            response = legacy.get(root + alias, {"order_by": sort})
            assert response.status_code == 200
            results = response.json()["results"]
            assert [r["priority"] for r in results] == expected and all("atpp" not in r for r in results)
            for row in results:
                assert IssueActivity.objects.get(issue_id=row["id"]).new_value == row["priority"]
    assert not AssessmentEvent.objects.exists()
