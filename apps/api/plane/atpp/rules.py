# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from typing import Any, Protocol

from .core import RULES, fail, require_keys


class AssessmentPolicy(Protocol):
    development_phase: str | None
    rules_version: str
    atpp_ideas: bool


_MATRIX = {
    "S1": {"P0": "01", "P1": "02", "P2": "04", "P3": "06"},
    "S2": {"P1": "03", "P2": "05", "P3": "08"},
    "S3": {"P1": "07", "P2": "09", "P3": "10"},
}
_LIMITS = {"Explore": "ATPP-03", "Build": "ATPP-05", "Polish": "ATPP-07", "Finalize": "ATPP-10"}
_ANCHORS = ("01", "02", "04", "05", "06", "08")
_BANDS = {
    None: "none",
    "ATPP-01": "urgent",
    "ATPP-02": "high",
    "ATPP-03": "high",
    "ATPP-04": "high",
    "ATPP-05": "medium",
    "ATPP-06": "medium",
    "ATPP-07": "medium",
    "ATPP-08": "low",
    "ATPP-09": "low",
    "ATPP-10": "low",
    "ATPP-11": "none",
}
_COMMON = {"kind", "decision_ref", "evidence", "direct_requirement"}
_FIELDS = {
    "bug": _COMMON
    | {"severity", "probability", "tr", "smoke_block", "smoke_ref", "needed_evidence", "requirement_ref"},
    "task": _COMMON | {"task_anchor", "rationale", "subtype", "requirement_ref"},
    "idea": _COMMON,
}
_TR_FIELDS = {"revision", "environment", "setup", "successes", "attempts"}


def band(code: str | None) -> str:
    return _BANDS[code]


def scope(code: str | None, kind: str, direct_requirement: bool, phase: str | None) -> str | None:
    if kind == "idea":
        return None
    if kind == "task":
        return "Task"
    if code == "ATPP-11":
        return "Undecidable"
    if direct_requirement:
        return "Direct"
    if phase is None:
        return "Unfiltered"
    if phase not in _LIMITS:
        fail("phase_mismatch")
    if code is None:
        fail("invalid_assessment", field="code")
    return "InPhase" if code <= _LIMITS[phase] else "OutOfPhase"


def _text(value: object, field: str) -> None:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        fail("invalid_assessment", field=field)


def _validate_tr(tr: object) -> None:
    if not isinstance(tr, dict):
        fail("invalid_assessment", field="tr")
    if tr.get("untested") is True and len(tr) == 1:
        return
    require_keys(tr, _TR_FIELDS, _TR_FIELDS)
    for field in ("revision", "environment", "setup"):
        _text(tr[field], f"tr.{field}")
    successes, attempts = tr["successes"], tr["attempts"]
    if type(successes) is not int or type(attempts) is not int or attempts < 1 or not 0 <= successes <= attempts:
        fail("invalid_assessment", field="tr")


def _bug_code(data: dict[str, Any]) -> str:
    _text(data.get("evidence"), "evidence")
    _validate_tr(data.get("tr"))
    severity, probability = data.get("severity"), data.get("probability")
    if severity is not None and severity not in _MATRIX:
        fail("invalid_assessment", field="severity")
    if probability is not None and probability not in _MATRIX["S1"]:
        fail("invalid_assessment", field="probability")
    if probability == "P0":
        if severity != "S1":
            fail("invalid_assessment", field="probability")
        for field in ("smoke_block", "smoke_ref"):
            _text(data.get(field), field)
    elif "smoke_block" in data or "smoke_ref" in data:
        fail("invalid_assessment", field="smoke_block")
    if severity is None or probability is None:
        _text(data.get("needed_evidence"), "needed_evidence")
        return "ATPP-11"
    if "needed_evidence" in data:
        fail("invalid_assessment", field="needed_evidence")
    return "ATPP-" + _MATRIX[severity][probability]


def assess(inputs: dict[str, Any], project: AssessmentPolicy) -> dict[str, Any]:
    """Validate a complete record without inferring exposure, approval or project phase."""
    if project.rules_version != RULES:
        fail("unsupported_contract")
    kind = inputs.get("kind") if isinstance(inputs, dict) else None
    if not isinstance(kind, str) or kind not in _FIELDS:
        fail("invalid_assessment", field="kind")
    require_keys(inputs, _FIELDS[kind])
    direct = inputs.get("direct_requirement", False)
    if not isinstance(direct, bool) or (kind == "idea" and direct):
        fail("invalid_assessment", field="direct_requirement")
    if direct != ("requirement_ref" in inputs):
        fail("invalid_assessment", field="requirement_ref")

    data: dict[str, Any] = {"direct_requirement": direct}
    for field, value in inputs.items():
        if field in ("severity", "probability") and value is None:
            continue
        if field not in ("direct_requirement", "tr"):
            _text(value, field)
        data[field] = value

    if kind == "bug":
        code = _bug_code(data)
    elif kind == "task":
        if data.get("task_anchor") not in _ANCHORS:
            fail("invalid_assessment", field="task_anchor")
        _text(data.get("rationale"), "rationale")
        code = "ATPP-" + data["task_anchor"]
    else:
        if not project.atpp_ideas:
            fail("unsupported_contract", capability="idea")
        code = None
    return {
        **data,
        "code": code,
        "status": "pending" if code is None else "needs_evidence" if code == "ATPP-11" else "rated",
        "scope": scope(code, kind, direct, project.development_phase),
        "rules_version": project.rules_version,
    }


def merge_assessment(
    previous_inputs_or_none: dict[str, Any] | None, incoming: dict[str, Any], project: AssessmentPolicy
) -> dict[str, Any]:
    """Apply a partial regrade. The caller checks event evidence, reason and revisions."""
    previous = previous_inputs_or_none
    if not isinstance(incoming, dict):
        fail("invalid_assessment", field="atpp")
    if previous is None:
        return assess(incoming, project)
    if incoming.get("kind", previous["kind"]) != previous["kind"]:
        _text(incoming.get("decision_ref"), "decision_ref")
        return assess(incoming, project)

    require_keys(incoming, _FIELDS[previous["kind"]])
    merged = previous | incoming
    for axis in ("severity", "probability"):
        if previous.get(axis) is not None and merged.get(axis) is None:
            _text(incoming.get("needed_evidence"), "needed_evidence")
    # Remove dependent facts only when the fact they describe no longer applies.
    # Never discard conflicting new inputs to make a malformed patch pass.
    for field in ("decision_ref", "subtype"):
        if field in incoming and incoming[field] is None:
            merged.pop(field)
    obsolete = []
    if merged.get("severity") is not None and merged.get("probability") is not None:
        obsolete.append("needed_evidence")
    if merged.get("probability") != "P0":
        obsolete.extend(("smoke_block", "smoke_ref"))
    if merged.get("direct_requirement") is False:
        obsolete.append("requirement_ref")
    for field in obsolete:
        if incoming.get(field) is None:
            merged.pop(field, None)
    return assess(merged, project)
