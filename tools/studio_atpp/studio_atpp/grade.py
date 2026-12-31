# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Contract 1 input checks and estimates. Never derive a grade from a band or a title."""

from typing import Any

from .config import PHASES, Data, fields, positive, require, text

RULES = "ATPP-1.1"
TABLE = {
    "S1": {"P0": "01", "P1": "02", "P2": "04", "P3": "06"},
    "S2": {"P1": "03", "P2": "05", "P3": "08"},
    "S3": {"P1": "07", "P2": "09", "P3": "10"},
}
ANCHORS = ("01", "02", "04", "05", "06", "08")
COMMON = {"kind", "evidence", "decision_ref", "direct_requirement", "requirement_ref"}
KINDS = {
    "bug": {"tr", "severity", "probability", "smoke_block", "smoke_ref", "needed_evidence"},
    "task": {"subtype", "task_anchor", "rationale"},
    "idea": set(),
}
SUMMARY = {
    "kind",
    "subtype",
    "status",
    "code",
    "severity",
    "probability",
    "task_anchor",
    "direct_requirement",
    "has_decision",
    "scope",
    "rules_version",
    "revision",
}
FACTS = COMMON.union(*KINDS.values())
FILTERS = {
    "atpp_kind": set(KINDS),
    "atpp_code": {f"ATPP-{i:02d}" for i in range(1, 12)},
    "atpp_status": {"rated", "pending", "needs_evidence", "unclassified", "review_required"},
    "atpp_scope": {"InPhase", "OutOfPhase", "Unfiltered", "Direct", "Task", "Undecidable"},
}


def projection(facts: Data, phase: str | None) -> Data:
    direct = facts.get("direct_requirement", False)
    if facts["kind"] == "idea":
        return {"code": None, "scope": None, "status": "pending", "priority": "none"}
    if facts["kind"] == "task":
        grade, scope = facts["task_anchor"], "Task"
        require(grade in ANCHORS, field="task_anchor")
    else:
        severity, probability = facts.get("severity"), facts.get("probability")
        require(severity in (*TABLE, None), field="severity")
        require(probability in (*TABLE["S1"], None), field="probability")
        if probability == "P0":
            require(severity == "S1", field="probability")
        if severity is None or probability is None:
            grade, scope = "11", "Undecidable"
        else:
            grade = TABLE[severity][probability]
            if direct:
                scope = "Direct"
            elif phase is None:
                scope = "Unfiltered"
            else:
                scope = "InPhase" if int(grade) <= PHASES[phase] else "OutOfPhase"
    priority = next(
        band
        for limit, band in (("01", "urgent"), ("04", "high"), ("07", "medium"), ("10", "low"), ("11", "none"))
        if grade <= limit
    )
    return {
        "code": "ATPP-" + grade,
        "scope": scope,
        "status": "needs_evidence" if grade == "11" else "rated",
        "priority": priority,
    }


def validate_tr(tr: Any) -> None:
    require(isinstance(tr, dict), field="tr")
    if tr.get("untested") is True:
        fields(tr, {"untested"})
        return
    fields(tr, {"revision", "environment", "setup", "successes", "attempts"})
    require(all(text(tr[k]) for k in ("revision", "environment", "setup")), field="tr")
    require(
        positive(tr["attempts"]) and type(tr["successes"]) is int and 0 <= tr["successes"] <= tr["attempts"], field="tr"
    )


def inputs(assessment: Data | None) -> Data:
    return {k: v for k, v in (assessment or {}).items() if k in FACTS and v is not None}


def estimate(changes: Data, current: Data | None, phase: str | None, *, create: bool = False) -> tuple[Data, Data]:
    fields(
        changes, {"kind"} if create else {"change_reason", "evidence"}, FACTS if create else FACTS | {"confirm_review"}
    )
    previous = inputs(current)
    kind = changes.get("kind", previous.get("kind"))
    require(kind in tuple(KINDS), field="kind")
    converting = bool(previous and previous["kind"] != kind)
    disputed = (current or {}).get("status") == "review_required"
    if disputed or "confirm_review" in changes:
        require(disputed and changes.get("confirm_review") is True, "review_required")
    if not create:
        require(text(changes["change_reason"]) and text(changes["evidence"]), field="change_reason")
    if converting:
        require(text(changes.get("decision_ref")), field="decision_ref")
    facts = {} if converting else previous.copy()
    for k, v in changes.items():
        if k not in FACTS:
            continue
        require(k in COMMON | KINDS[kind] and not (kind == "idea" and k == "requirement_ref"), field=k)
        if v is None:
            axis = k in ("severity", "probability")
            require(
                axis
                or (
                    previous
                    and not converting
                    and k
                    in ("subtype", "decision_ref", "needed_evidence", "smoke_block", "smoke_ref", "requirement_ref")
                ),
                field=k,
            )
            if axis and not converting and k in previous:
                require(text(changes.get("needed_evidence")), field="needed_evidence")
            facts.pop(k, None)
            continue
        if k == "direct_requirement":
            require(type(v) is bool, field=k)
        elif k == "tr":
            validate_tr(v)
        else:
            require(text(v), field=k)
        facts[k] = v
    facts.setdefault("direct_requirement", False)
    if facts["direct_requirement"]:
        require(kind != "idea" and text(facts.get("requirement_ref")), field="requirement_ref")
    else:
        require(not changes.get("requirement_ref"), field="requirement_ref")
        facts.pop("requirement_ref", None)
    if kind == "bug":
        require(text(facts.get("evidence")), field="evidence")
        validate_tr(facts.get("tr"))
        if facts.get("probability") == "P0":
            require(text(facts.get("smoke_block")) and text(facts.get("smoke_ref")), field="smoke_block")
        else:
            for field in ("smoke_block", "smoke_ref"):
                require(not changes.get(field), field=field)
                facts.pop(field, None)
        if not facts.get("severity") or not facts.get("probability"):
            require(text(facts.get("needed_evidence")), field="needed_evidence")
        else:
            require(not changes.get("needed_evidence"), field="needed_evidence")
            facts.pop("needed_evidence", None)
    if kind == "task":
        require(text(facts.get("rationale")), field="rationale")
        require("task_anchor" in facts, field="task_anchor")
    return facts, projection(facts, phase)
