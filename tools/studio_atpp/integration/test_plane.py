# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Run from apps/api in the full checkout using its isolated PostgreSQL test stack:

    PYTHONPATH=.:../../tools/studio_atpp API_KEY_RATE_LIMIT=5000/minute \
        uv run python -m pytest -c pytest.ini ../../tools/studio_atpp/integration

These are actual HTTP requests, not fake-transport unit tests. No configured
instance, launcher credentials or prior project data are used.
"""

import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from rest_framework.test import APIClient

from plane.db.models import (
    APIToken,
    AssessmentEvent,
    Issue,
    IssueComment,
    Project,
    ProjectMember,
    State,
    User,
    Workspace,
    WorkspaceMember,
)
from studio_atpp import Binding, legacy_result, portfolio, run
from studio_atpp.wire import request

pytestmark = [pytest.mark.contract, pytest.mark.django_db(transaction=True)]
PROFILES = Path(__file__).parents[1] / "studio_atpp" / "profiles"
BUG = {"kind": "bug", "severity": "S1", "probability": "P2", "evidence": "run:A", "tr": {"untested": True}}
NEW = {"name": "Boarding", "external_id": "transit:boarding", "atpp": BUG}
CHANGE = {"atpp": {"probability": "P1", "change_reason": "Main route", "evidence": "run:B"}}


@pytest.fixture
def games(live_server, tmp_path):
    owner = User.objects.create(email="owner@demo.invalid", username="owner", is_active=True)
    workspace = Workspace.objects.create(name="Demo", slug="sandbox", owner=owner)
    WorkspaceMember.objects.create(workspace=workspace, member=owner, role=20)
    token = APIToken.objects.create(label="Contract", token=str(uuid4()), user=owner)
    result = []
    for name, phase in [("ride", "Explore"), ("reef", "Build"), ("control", None)]:
        profile = json.loads((PROFILES / f"{name}.json").read_text())
        project = Project.objects.create(
            id=profile["project_id"],
            workspace=workspace,
            name=name,
            identifier=profile["identifier"],
            priority_mode="atpp" if phase else "standard",
            development_phase=phase,
            phase_ref="policy:07",
            atpp_ideas=profile["ideas"],
        )
        ProjectMember.objects.create(member=owner, project=project, role=20)
        for alias, state in profile["states"].items():
            State.objects.create(project=project, default=alias == "initial", **state)
        declaration = {"source": profile["phase_source"], "development_phase": phase, "phase_ref": "policy:07"}
        result.append(
            Binding(
                profile,
                live_server.url,
                str(owner.id),
                lambda: token.token,
                lambda declaration=declaration: declaration,
                True,
                tmp_path / "actions.db",
            )
        )
    return result


def read(binding, operation, **opts):
    result = run(binding, operation, **opts)
    assert result["ok"], result
    return result


def write(binding, operation, data, ref=None, *, via=request, expect_success=True):
    plan = read(binding, operation, ref=ref, data=data, mode="dry-run")
    assert plan["action"] == "preview" and plan["write_effect"] == "none"
    grant = {"operation": operation, "mandate_ref": "fixture:1"}
    approved = replace(binding, authorize=lambda op, key: grant if key == plan["intent"] else None)
    result = run(
        approved,
        operation,
        ref=ref,
        data=data,
        mode="write",
        intent=plan["intent"],
        operation_id=plan["operation_id"],
        transport=via,
    )
    if expect_success:
        assert result["ok"] and result["write_effect"] == "confirmed", result
    return result


def test_independent_bindings_and_discovery(games):
    ride, reef, control = games
    assert [read(b, "doctor")["priority_mode"] for b in games] == ["atpp", "atpp", "standard"]
    reef = replace(reef, profile=reef.profile | {"external_source": ride.profile["external_source"]})
    for b in (ride, reef):
        p = Project.objects.get(pk=b.profile["project_id"])
        for index in range(16):
            Issue.objects.create(name=f"Existing {index}", project=p)
    first, second = (write(b, "add", NEW)["item"] for b in (ride, reef))
    assert first["sequence_id"] == second["sequence_id"] == 17 and first["id"] != second["id"]
    assert [item["assessment"]["scope"] for item in [first, second]] == ["OutOfPhase", "InPhase"]
    for current, other in ((ride, reef), (reef, ride)):
        bad = other.profile["identifier"] + "-17"
        assert not run(current, "show", ref=bad)["ok"]
        assert not run(current, "show", ref=read(other, "show", ref=bad)["item"]["id"])["ok"]
        owner = read(current, "lookup", ref=NEW["external_id"])["item"]
        assert owner["project"] == current.profile["project_id"]
    denied = run(reef, "status", ref="REEF-17", mode="dry-run", data={"destination": "verify"})
    assert denied["code"] == "unmapped_state" and denied["write_effect"] == "none"
    assert not run(
        reef,
        "regrade",
        ref="REEF-17",
        mode="dry-run",
        data={"atpp": {"kind": "idea", "evidence": "new", "change_reason": "consider", "decision_ref": "decision"}},
    )["ok"]
    assert not run(control, "add", data=NEW, mode="dry-run")["ok"]
    assert portfolio(games)["complete"]
    assert Issue.objects.count() == 34 and AssessmentEvent.objects.count() == 2


def test_browser_keyless_and_client_round_trip(games):
    ride = games[0]
    info = read(ride, "doctor")
    session = APIClient()
    session.force_authenticate(User.objects.get(pk=ride.actor))
    url = f"/api/workspaces/sandbox/projects/{ride.profile['project_id']}/atpp/v1/issues/"
    result = session.post(
        url,
        {
            "name": "Signal flickers",
            "atpp": BUG,
            "state": info["states"]["initial"],
            "if_policy_revision": info["policy_revision"],
        },
        format="json",
    )
    assert result.status_code == 201, result.content
    updated = write(ride, "regrade", CHANGE, "RIDE-1")["item"]
    assert updated["id"] == result.json()["id"] and updated["external_id"] is updated["external_source"] is None
    for alias in ("work-items", "issues"):
        item = session.get(url.replace("/issues/", f"/{alias}/") + updated["id"] + "/").json()
        assert item["atpp"]["code"] == "ATPP-02" and item["state_revision"] == 1
    assert [row["after"]["code"] for row in read(ride, "show", ref="RIDE-1", history=True)["history"]["rows"]] == [
        "ATPP-02",
        "ATPP-04",
    ]


def test_full_search_and_capped_legacy_wrapper(games):
    ride = games[0]
    created = write(ride, "add", NEW)["item"]
    project = Project.objects.get(pk=created["project"])
    for index in range(10):
        Issue.objects.create(name=f"Boarding {index}", project=project)
    patch = write(ride, "regrade", CHANGE, "RIDE-1")["item"]
    assert patch["priority"] == created["priority"] == "high"
    assert patch["state_revision"] == created["state_revision"] == 1
    full = read(ride, "search", ref="boarding")
    assert full["complete"] and len(full["items"]) == 11
    filtered = read(ride, "list", filters={"atpp_code": "ATPP-02"})
    for row in [
        read(ride, "lookup", ref=NEW["external_id"])["item"],
        read(ride, "show", ref="RIDE-1")["item"],
        filtered["items"][0],
        next(r for r in full["items"] if r["id"] == patch["id"]),
    ]:
        assert row["assessment"]["code"] == "ATPP-02" and row["assessment"]["revision"] == 2
    capped = run(ride, "search", ref="boarding", wrapper=True)
    assert not capped["ok"] and not capped["complete"] and "possibly_truncated" in capped["warnings"], capped


def test_four_populations_and_rollback(games):
    ride, reef, _ = games
    p = Project.objects.get(pk=ride.profile["project_id"])
    other = write(reef, "add", NEW)["item"]
    control = read(reef, "doctor")
    first = write(ride, "add", NEW)["item"]
    Issue.objects.create(name="Manual", project=p)
    Issue.objects.create(name="Imported", project=p, external_source="producer")
    Issue.objects.create(
        name="Finished",
        project=p,
        external_source=ride.profile["external_source"],
        external_id="closed",
        state=State.objects.get(project=p, group="completed"),
    )
    for managed, all_states, expected in [
        (False, False, [1, 2, 3]),
        (False, True, [1, 2, 3, 4]),
        (True, False, [1]),
        (True, True, [1, 4]),
    ]:
        rows = read(ride, "list", visible=True, managed=managed, all_states=all_states, per_page=2)
        assert sorted(r["sequence_id"] for r in rows["items"]) == expected
    url = f"/api/v1/workspaces/sandbox/projects/{p.pk}/atpp/v1/policy/"
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=ride.credential())
    for mode in ("standard", "atpp"):
        p.refresh_from_db()
        change = client.patch(
            url,
            {
                "if_policy_revision": p.policy_revision,
                "priority_mode": mode,
                "decision_ref": "owner:A",
                "development_phase": "Explore",
                "phase_ref": "policy:07",
            },
            format="json",
        )
        assert change.status_code == 200, change.content
        if mode == "standard":
            assert read(ride, "show", ref="RIDE-1")["item"]["assessment"] == {"source": "standard"}
            for band in ("medium", "high"):
                Issue.objects.filter(pk=first["id"]).update(priority=band)
        assert read(reef, "doctor") == control
        assert read(reef, "show", ref="REEF-1", history=True)["item"] == other
    observed = read(ride, "show", ref="RIDE-1", history=True)["item"]
    assert observed["assessment"]["status"] == "review_required" and observed["assessment"]["code"] is None


def test_flat_reader_across_native_and_standard_modes(games):
    ride, _, control = games
    first = write(ride, "add", NEW)["item"]
    write(ride, "comment", {"text": "Check A & B", "access": "INTERNAL"}, first["identifier"])
    old = legacy_result(read(ride, "show", ref=first["identifier"], comments=True))
    assert old["item"] == "RIDE-1" and old["state"] == "Backlog" and old["group"] == "backlog"
    assert old["title"] == NEW["name"] and old["kind"] == "bug" and old["atpp"] == "04"
    assert old["comments"][0]["text"] == "Check A & B"
    Issue.objects.create(project_id=control.profile["project_id"], name="[ATPP-02][bug] On hold", priority="high")
    ordinary = legacy_result(read(control, "list"))
    assert ordinary[0]["item"] == "CTRL-1" and ordinary[0]["atpp"] is None


def test_lost_responses_do_not_repeat_effects(games):
    ride = games[0]
    attempts = []

    def drop(method, url, headers, body, timeout):
        response = request(method, url, headers, body, timeout)
        if method != "GET":
            attempts.append((method, response.status))
            raise TimeoutError
        return response

    for op, payload, ref in [
        ("add", NEW, None),
        ("regrade", CHANGE, "RIDE-1"),
        ("status", {"destination": "in_progress", "note": {"text": "Submitted", "access": "INTERNAL"}}, "RIDE-1"),
    ]:
        result = write(ride, op, payload, ref, via=drop, expect_success=False)
        assert not result["ok"] and result["write_effect"] in ("unknown", "partial"), result
    assert attempts == [("POST", 201), ("PATCH", 200), ("POST", 201)]
    assert Issue.objects.get().state_revision == 1 and IssueComment.objects.count() == 1
    assert AssessmentEvent.objects.count() == 2


@pytest.mark.parametrize("subtype", ["feature", "art", "research", "human", None])
def test_real_task_subtypes_and_pending_decision(games, subtype):
    ride = games[0]
    task = {"kind": "task", "task_anchor": "05", "rationale": "Requires a design decision"}
    if subtype:
        task["subtype"] = subtype
    created = write(ride, "add", NEW | {"atpp": task})["item"]
    assert created["assessment"]["subtype"] == subtype and created["assessment"]["scope"] == "Task"
    assert not created["assessment"]["has_decision"]
    pending = {"atpp": {"kind": "idea", "decision_ref": "owner:defer", "change_reason": "Review", "evidence": "run:C"}}
    result = write(ride, "regrade", pending, "RIDE-1")["item"]
    assert result["state_revision"] == 1 and result["id"] == created["id"]
    history = read(ride, "show", ref="RIDE-1", history=True)["history"]["rows"]
    assert history[0]["after"]["decision_ref"] == "owner:defer" and history[0]["after"]["status"] == "pending"
    assert history[1]["after"]["subtype"] == subtype
    assert not IssueComment.objects.exists() and Issue.objects.count() == 1


def test_unfamiliar_subtype_survives_an_evidence_edit(games):
    reef = games[1]
    task = {"kind": "task", "task_anchor": "04", "subtype": "level-design", "rationale": "Room layout"}
    write(reef, "add", NEW | {"atpp": task})
    restricted = replace(reef, profile=reef.profile | {"task_subtypes": []})
    patch = {"atpp": {"change_reason": "Review", "evidence": "run:B"}}
    current = write(restricted, "regrade", patch, "REEF-1")["item"]
    assert current["assessment"]["subtype"] == "level-design"
    patch["atpp"]["subtype"] = "unknown"
    denied = run(restricted, "regrade", ref="REEF-1", mode="dry-run", data=patch)
    assert not denied["ok"] and denied["code"] == "not_authorized" and AssessmentEvent.objects.count() == 2


def test_no_scope_drift_for_direct_gaps(games):
    for binding in games[:2]:
        bug = BUG | {"direct_requirement": True, "requirement_ref": "brief:1", "needed_evidence": "Ordinary exposure"}
        del bug["probability"]
        created = write(binding, "add", NEW | {"atpp": bug})["item"]
        assert created["assessment"]["code"] == "ATPP-11" and created["assessment"]["direct_requirement"]
        change = {"atpp": {"change_reason": "Exposure confirmed", "probability": "P2", "evidence": "run:B"}}
        result = write(binding, "regrade", change, created["identifier"])["item"]
        assert result["assessment"]["code"] == "ATPP-04" and result["assessment"]["scope"] == "Direct"
        assert result["assessment"]["requirement_ref"] == "brief:1" and result["state_revision"] == 1


def test_approved_note_then_transition_and_readback(games):
    ride = games[0]
    created = write(ride, "add", NEW)["item"]
    note = {"text": "Await validation", "access": "INTERNAL"}
    result = write(ride, "status", {"destination": "in_progress", "note": note}, created["identifier"])
    assert result["effects"] == {"comment": "confirmed", "state": "confirmed"}
    after = read(ride, "show", ref=created["id"], comments=True)["item"]
    assert after["state_revision"] == 2 and after["assessment"] == created["assessment"]
    assert str(IssueComment.objects.get().id) == result["comment_id"]


def test_in_flight_pages_survive_another_projects_rollback(games):
    ride, reef, control = games
    first = write(ride, "add", NEW)["item"]
    peer = write(reef, "add", NEW)["item"]
    Issue.objects.create(project_id=peer["project"], name="Other report")
    before = read(reef, "show", ref=peer["id"], history=True)
    client = APIClient()
    client.credentials(HTTP_X_API_KEY=ride.credential())
    path = f"/api/v1/workspaces/sandbox/projects/{first['project']}/atpp/v1/policy/"
    switched = []

    def interleave(method, url, headers, body, timeout):
        response = request(method, url, headers, body, timeout)
        if "/work-items/?" in url and not switched:
            assert response.data["next_cursor"]
            for mode in ("standard", "atpp"):
                revision = Project.objects.get(pk=first["project"]).policy_revision
                result = client.patch(
                    path,
                    {
                        "priority_mode": mode,
                        "if_policy_revision": revision,
                        "phase_ref": "policy:07",
                        "decision_ref": "review:1",
                        "development_phase": "Explore",
                    },
                    format="json",
                )
                assert result.status_code == 200
                switched.append(mode)
                if mode == "standard":
                    Issue.objects.filter(pk=first["id"]).update(priority="low")
        return response

    scan = read(reef, "list", per_page=1, transport=interleave)
    assert [row["sequence_id"] for row in scan["items"]] == [2, 1] and switched == ["standard", "atpp"]
    assert "scan_restarted" not in scan["warnings"]
    after = read(reef, "show", ref=peer["id"], history=True)
    assert after["history"] == before["history"] and after["item"] == before["item"]
    assert read(ride, "show", ref=first["id"])["item"]["assessment"]["status"] == "review_required"
    assert read(control, "doctor")["priority_mode"] == "standard"


def test_standard_five_bands_preserve_order_and_never_infer_native_grades(games):
    binding = games[2]
    for band in ["urgent", "high", "medium", "low", "none"]:
        Issue.objects.create(project_id=binding.profile["project_id"], name="[ATPP-02] title", priority=band)
    report = read(binding, "list", per_page=2)
    assert [row["priority"] for row in report["items"]] == ["none", "low", "medium", "high", "urgent"]
    assert all(row["assessment"] == {"source": "standard"} for row in report["items"])
    assert not AssessmentEvent.objects.exists()


def test_live_execution_overview_and_approval(games):
    from plane.atpp.execution_policy import STATES, configure
    from studio_atpp.config import EXECUTION_STATES

    binding = games[0]
    project = Project.objects.get(pk=binding.profile["project_id"])
    current = State.objects.get(project=project, name="Verify")
    current.name = "In Review"
    current.save()
    for name, group in STATES.items():
        State.objects.get_or_create(project=project, name=name, defaults={"group": group})
    pm = User.objects.create(email=f"{uuid4()}@invalid.test", username=str(uuid4()), is_active=True)
    WorkspaceMember.objects.create(workspace=project.workspace, member=pm, role=15)
    ProjectMember.objects.create(project=project, member=pm, role=15)
    project.refresh_from_db()
    configure(
        project.id,
        project.policy_revision,
        {
            "owner": binding.actor,
            "people": [binding.actor],
            "producer": binding.actor,
            "pm": str(pm.pk),
            "workers": [],
            "signers": [binding.actor],
            "max_rounds": 2,
            "human_only": True,
        },
        "fixture:owner",
    )
    binding = replace(binding, profile={**binding.profile, "execution_states": EXECUTION_STATES})
    doctor = read(binding, "doctor")
    assert doctor["execution_ready"] and doctor["states"]["initial"] == doctor["states"]["submitted"]
    write(binding, "add", {**NEW, "atpp": {**BUG, "probability": "P1"}})
    calls = []

    def count(method, url, *args):
        calls.append((method, url))
        return request(method, url, *args)

    snapshot = read(binding, "overview", ref="RIDE-1", transport=count)["overview"]
    assert len(calls) == 4 and sum("work-items" in url for _, url in calls) == 1
    assert snapshot["state"]["name"] == "Submitted" and snapshot["next"]["action"] == "approve"
    approval = dict(
        consensus="expert:1",
        scope="route",
        design_ref="route:1",
        criteria="control",
        stop="budget",
        estimate_basis="input",
        points=3,
        max_rounds=2,
        signer=binding.actor,
        playtest=False,
        human_required=True,
    )
    result = write(binding, "execute", {"action": "approve", "guard": snapshot["guard"], "data": approval}, "RIDE-1")
    assert result["overview"]["dispatch"]["eligible"] and result["overview"]["state"]["name"] == "Open"
