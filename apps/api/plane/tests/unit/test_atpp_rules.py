# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from types import SimpleNamespace

import pytest
from rest_framework.exceptions import APIException

from plane.atpp.rules import assess, band, merge_assessment, scope

pytestmark = pytest.mark.unit

TR = {"revision": "build-7", "environment": "test", "setup": "rare route", "successes": 10, "attempts": 10}
BUG = {"kind": "bug", "severity": "S1", "probability": "P2", "tr": TR, "evidence": "Run A: route blocked"}
DIRECT = {"direct_requirement": True, "requirement_ref": "spec:5"}
SMOKE = {"smoke_block": "Startup blocks QA and project work; immediate intervention required", "smoke_ref": "qa:A"}
TASK = {"kind": "task", "task_anchor": "04", "rationale": "Enable route testing"}


def policy(phase="Explore", *, ideas=True):
    return SimpleNamespace(rules_version="ATPP-1.1", development_phase=phase, atpp_ideas=ideas)


def rejected(inputs):
    with pytest.raises(APIException) as error:
        assess(inputs, policy())
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "severity,probability,number,priority",
    [
        ("S1", "P0", "01", "urgent"),
        ("S1", "P1", "02", "high"),
        ("S1", "P2", "04", "high"),
        ("S1", "P3", "06", "medium"),
        ("S2", "P0", None, None),
        ("S2", "P1", "03", "high"),
        ("S2", "P2", "05", "medium"),
        ("S2", "P3", "08", "low"),
        ("S3", "P0", None, None),
        ("S3", "P1", "07", "medium"),
        ("S3", "P2", "09", "low"),
        ("S3", "P3", "10", "low"),
    ],
)
def test_bug_matrix_and_compatibility(severity, probability, number, priority):
    inputs = dict(BUG, severity=severity, probability=probability)
    if probability == "P0":
        inputs.update(SMOKE)
    if not number:
        rejected(inputs)
        return
    result = assess(inputs, policy())
    assert result["status"] == "rated"
    assert result["code"] == f"ATPP-{number}"
    assert band(result["code"]) == priority
    assert result["direct_requirement"] is False


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"smoke_ref": "qa:A"},
        {"smoke_block": "Crash"},
        dict(SMOKE, smoke_block="  "),
        dict(SMOKE, smoke_ref=False),
        dict(SMOKE, severity=None, needed_evidence="Consequence"),
    ],
)
def test_p0_requires_s1_blocking_account_and_reference(extra):
    rejected(dict(BUG, probability="P0") | extra)


@pytest.mark.parametrize("axes", [{}, {"severity": "S1"}, {"probability": "P3"}])
@pytest.mark.parametrize("tr", [TR, {"untested": True}])
@pytest.mark.parametrize("phase", [None, "Finalize"])
def test_reproduction_does_not_supply_missing_axes(axes, tr, phase):
    inputs = {"kind": "bug", "tr": tr, "evidence": "Report A", **axes, **DIRECT}
    rejected(inputs)
    inputs["needed_evidence"] = "Representative run"
    result = assess(inputs, policy(phase))
    assert result == {
        **inputs,
        "code": "ATPP-11",
        "status": "needs_evidence",
        "scope": "Undecidable",
        "rules_version": "ATPP-1.1",
    }
    assert band(result["code"]) == "none"


@pytest.mark.parametrize("anchor", [f"{number:02d}" for number in range(1, 12)])
def test_task_anchors(anchor):
    inputs = dict(TASK, task_anchor=anchor)
    if anchor not in ("01", "02", "04", "05", "06", "08"):
        rejected(inputs)
        return
    result = assess(inputs, policy())
    assert result["code"] == f"ATPP-{anchor}"
    assert result["status"] == "rated"
    assert result["scope"] == "Task"
    assert "decision_ref" not in result


@pytest.mark.parametrize("phase,maximum", [("Explore", 3), ("Build", 5), ("Polish", 7), ("Finalize", 10)])
def test_phase_limits_apply_only_to_graded_additional_bugs(phase, maximum):
    for n in range(1, 11):
        code = f"ATPP-{n:02d}"
        assert scope(code, "bug", False, phase) == ("InPhase" if n <= maximum else "OutOfPhase")
        assert scope(code, "bug", True, phase) == "Direct"
        assert scope(code, "bug", False, None) == "Unfiltered"
    assert scope("ATPP-11", "bug", False, phase) == "Undecidable"
    for inputs in (TASK, TASK | DIRECT):
        assert assess(inputs, policy(phase)) == assess(inputs, policy(None))


def test_same_grade_different_projects():
    explore, build = (assess(BUG, policy(phase)) for phase in ("Explore", "Build"))
    assert explore["code"] == build["code"] == "ATPP-04"
    assert explore.pop("scope") == "OutOfPhase"
    assert build.pop("scope") == "InPhase"
    assert explore == build
    for phase in ("Explore", "Build"):
        assert assess(BUG | DIRECT, policy(phase))["scope"] == "Direct"


@pytest.mark.parametrize(
    "tr",
    [
        None,
        [],
        {},
        {"untested": 1},
        {"untested": False},
        dict(TR, untested=True),
        dict(TR, successes=-1),
        dict(TR, successes=11),
        dict(TR, successes=0, attempts=0),
        dict(TR, successes=True),
        dict(TR, attempts=10.0),
        dict(TR, successes="3"),
        dict(TR, setup=[]),
        dict(TR, revision=""),
        dict(TR, environment="\t"),
        {key: value for key, value in TR.items() if key != "setup"},
    ],
)
def test_strict_tr(tr):
    rejected(dict(BUG, tr=tr))


@pytest.mark.parametrize(
    "inputs",
    [
        None,
        [],
        {},
        {"kind": ["bug"]},
        {"kind": "unknown"},
        dict(BUG, tr={"untested": True}, evidence=" "),
        {key: value for key, value in BUG.items() if key != "tr"},
        dict(BUG, severity="S0"),
        dict(BUG, severity=[]),
        dict(BUG, probability="P4"),
        dict(BUG, probability=2),
        dict(BUG, direct_requirement=1),
        dict(BUG, direct_requirement=True),
        dict(BUG, direct_requirement=True, requirement_ref=" "),
        dict(BUG, requirement_ref="ref:A"),
        dict(BUG, needed_evidence="Unrelated"),
        dict(BUG, task_anchor="04"),
        dict(TASK, rationale=None),
        dict(TASK, task_anchor=4),
        dict(TASK, task_anchor="4"),
        dict(TASK, subtype={}),
        dict(TASK, tr=TR),
        dict(TASK, severity=None),
        {"kind": "idea", **DIRECT},
        {"kind": "idea", "task_anchor": "01"},
        {"kind": "idea", "probability": "P3"},
        {"kind": "idea", "tr": TR},
    ],
)
def test_malformed_and_incompatible_inputs(inputs):
    rejected(inputs)


@pytest.mark.parametrize("field", ["priority", "scope", "code", "rules_version", "revision", "status", "unknown"])
def test_computed_and_unknown_fields_rejected(field):
    rejected(BUG | {field: "unexpected"})
    with pytest.raises(APIException):
        merge_assessment(BUG, {field: None}, policy())


def test_zero_reproductions_cannot_override_observed_exposure():
    inputs = dict(BUG, tr=dict(TR, successes=0))
    result = assess(inputs, policy())
    assert result["code"] == "ATPP-04"
    assert result["tr"]["successes"] == 0


def test_partial_regrade_withdrawal_and_completion():
    before = BUG | DIRECT
    updated = merge_assessment(before, {"probability": "P1", "evidence": "Run B"}, policy())
    assert updated["code"] == "ATPP-02"
    assert updated["scope"] == "Direct"
    assert updated["tr"] == TR
    assert updated["severity"] == "S1"
    with pytest.raises(APIException):
        merge_assessment(before, {"probability": None}, policy())
    patch = {"probability": None, "needed_evidence": "Check exposure"}
    withdrawn = merge_assessment(before, patch, policy())
    assert withdrawn["code"] == "ATPP-11"
    assert withdrawn["scope"] == "Undecidable"
    assert withdrawn["requirement_ref"] == "spec:5"
    completed = merge_assessment(before | patch, {"probability": "P3"}, policy())
    assert completed["code"] == "ATPP-06"
    assert completed["scope"] == "Direct"
    assert "needed_evidence" not in completed
    assert before == BUG | DIRECT


def test_obsolete_blocking_and_requirement_details_do_not_survive_regrade():
    before = dict(BUG, probability="P0") | DIRECT | SMOKE
    result = merge_assessment(before, {"probability": "P2", "direct_requirement": False}, policy())
    assert result == assess(BUG, policy())
    with pytest.raises(APIException):
        merge_assessment(BUG, {"probability": "P0"}, policy())


def test_optional_task_fields_distinguish_omission_from_explicit_clear():
    task = dict(TASK, subtype="terrain", decision_ref="review:1")
    retained = merge_assessment(task, {"rationale": "New plan"}, policy())
    assert retained["subtype"] == "terrain"
    assert retained["decision_ref"] == "review:1"
    cleared = merge_assessment(task, {"subtype": None, "decision_ref": None}, policy())
    assert cleared == assess(TASK, policy())
    with pytest.raises(APIException):
        merge_assessment(BUG, dict(task, decision_ref=None), policy())


def test_conversion_replaces_inputs_requires_decision_and_preserves_history():
    before = BUG | DIRECT
    task = dict(TASK, subtype="lighting-pass", evidence="Run B")
    with pytest.raises(APIException):
        merge_assessment(before, task, policy())
    task["decision_ref"] = "decision:1"
    with pytest.raises(APIException):
        merge_assessment(before, dict(task, severity="S1"), policy())
    assert merge_assessment(before, task, policy()) == assess(task, policy())
    assert before == BUG | DIRECT
    changed = merge_assessment(task, {"evidence": "Run C"}, policy())
    assert changed["subtype"] == "lighting-pass"
    assert task["evidence"] == "Run B"
    idea = {"kind": "idea", "decision_ref": "decision:2", "evidence": "Run D"}
    pending = merge_assessment(task, idea, policy())
    assert pending["status"] == "pending"
    assert pending["code"] is pending["scope"] is None
    assert band(pending["code"]) == "none"
    assert not ({"subtype", "rationale", "task_anchor"} & pending.keys())
    with pytest.raises(APIException):
        merge_assessment(idea, {"kind": "bug", "decision_ref": "decision:3"}, policy())
    bug = dict(BUG, decision_ref="decision:3")
    assert merge_assessment(idea, bug, policy()) == assess(bug, policy())
    assert merge_assessment(None, BUG, policy()) == assess(BUG, policy())


def test_unsupported_policy_does_not_silently_grade():
    with pytest.raises(APIException):
        assess({"kind": "idea"}, policy(ideas=False))
    with pytest.raises(APIException):
        assess(BUG, policy("Unknown"))
    future = policy()
    future.rules_version = "ATPP-2.0"
    with pytest.raises(APIException):
        assess(BUG, future)
