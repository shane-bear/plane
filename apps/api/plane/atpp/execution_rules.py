# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Single-ticket protocol. The caller holds the project and issue locks throughout a decision."""

from .core import fail, require_keys

LIVE = {"Submitted", "Open", "Reopen", "In Progress", "In Review", "In Playtest"}
ENDINGS = (
    "Not a Good Idea",
    "Not a Defect",
    "Will Not Fix",
    "Not Feasible",
    "Out of Scope",
    "Duplicate",
    "Superseded",
    "Inconclusive",
)
# Keys also drive the operator form. Evidence and decision references are versioned by the caller.
FIELDS = {
    "submit": "reason",
    "approve": "consensus design_ref scope criteria stop estimate_basis "
    "points max_rounds signer playtest human_required",
    "claim": "reason",
    "assign": "lead validator observers collaborators group_ref write_scope handover",
    "accept": "reason",
    "estimate": "points reason",
    "deliver": "candidate changes reproduce self_test authors playable costs",
    "verify": "candidate result evidence",
    "playtest": "candidate reason",
    "observe": "candidate result evidence",
    "sign": "candidate evidence",
    "reopen": "candidate evidence",
    "reconsider": "evidence",
    "terminate": "cause evidence revisit",
    "hold": "kind reason owner condition",
    "release": "kind evidence",
}


def initial():
    return {
        "approval": {"revision": 0, "valid": False, "budget": {"max_rounds": 0, "rounds_used": 0, "revision": 0}},
        "estimate": None,
        "round_id": None,
        "claim": None,
        "assignment": None,
        "acceptance": {},
        "holds": {},
        "resolution": None,
        "makers": [],
        "failure": None,
    }


def fields(action, data):
    if not isinstance(action, str) or action not in FIELDS:
        fail("invalid_input")
    names = FIELDS[action].split()
    require_keys(data, names, names)
    for name, value in data.items():
        if name in ("human_required", "playtest", "playable"):
            valid = type(value) is bool
        elif name in ("points", "max_rounds"):
            valid = type(value) is int and value > 0 and (name != "points" or value in (1, 2, 3, 5, 8))
        elif name in ("authors", "collaborators", "observers"):
            valid = (
                isinstance(value, list)
                and all(isinstance(x, str) and x for x in value)
                and len(set(value)) == len(value)
            )
        else:
            valid = isinstance(value, str) and bool(value.strip()) and value.strip() == value
        if not valid:
            fail("invalid_input", field=name)
    if data.get("result", "passed") not in ("passed", "failed", "incomplete"):
        fail("invalid_input")


def allow(condition):
    if not condition:
        fail("not_authorized", 403)


def expect(condition, code="execution_conflict"):
    if not condition:
        fail(code, 409)


def signer_ok(r, approval):
    signer = approval["signer"]
    return signer != r["pm"] and (
        signer in r["signers"] or signer == r["producer"] and not (approval["human_required"] or r["human_only"])
    )


def valid_grant(r, approval):
    return (
        approval["valid"]
        and approval["by"] == r["producer"]
        and signer_ok(r, approval)
        and approval["budget"]["max_rounds"] <= r["max_rounds"]
    )


def eligible(flow, state, r, grade):
    a = flow["approval"]
    budget = a["budget"]
    reasons = []
    if state not in ("Open", "Reopen") or not flow["round_id"]:
        reasons.append("not_open")
    if not valid_grant(r, a):
        reasons.append("approval_required")
    if not flow["estimate"]:
        reasons.append("estimate_required")
    if not grade or grade["status"] != "rated" or grade["scope"] == "OutOfPhase":
        reasons.append("grade_required")
    if flow["holds"]:
        reasons.append("on_hold")
    if flow["claim"]:
        reasons.append("already_claimed")
    if state == "Reopen" and not flow["failure"]:
        reasons.append("failure_required")
    if budget["rounds_used"] >= budget["max_rounds"]:
        reasons.append("budget_exhausted")
    return reasons


def team_ok(team, r, signer, makers):
    authors = {team["lead"], *team["collaborators"]}
    observers = set(team["observers"])
    reviewers = {team["validator"], *observers}
    return (
        team["lead"] not in team["collaborators"]
        and team["validator"] not in observers
        and (authors | reviewers) <= set(r["workers"])
        and not (authors | set(makers)) & (reviewers | {signer})
        and not (authors | reviewers) & {r["pm"], signer}
    )


def reset_round(flow, number=None, failure=None):
    flow.update(round_id=number, claim=None, assignment=None, acceptance={}, resolution=None, failure=failure)


def decision(flow, state, revision, grade, r, actor, action, data, receipt, now):
    """Apply only to a detached snapshot; an exception discards it with the transaction."""
    pm, producer = actor == r["pm"], actor == r["producer"]
    a = flow["approval"]
    b = a["budget"]
    t = flow["assignment"]
    v = flow["acceptance"]
    holds = flow["holds"]
    if action == "submit":
        allow(actor in r["people"])
        expect(state == "Backlog")
        return "Submitted"
    if action in ("hold", "release"):
        key = data["kind"]
        allow(producer or pm and key != "Deferred")
        expect(state in LIVE and key in ("Blocked", "Needs Info", "Deferred"))
        if action == "hold":
            expect(key not in holds)
            holds[key] = {**data, "by": actor}
        else:
            expect(key in holds and (state == "Submitted" or valid_grant(r, a)))
            del holds[key]
        return state
    if action == "terminate":
        allow(actor == r["owner"] or producer and not (r["human_only"] or a.get("human_required")))
        expect(state in LIVE and data["cause"] in ENDINGS)
        a["valid"] = False
        reset_round(flow)
        flow.update(holds={}, resolution={**data, "by": actor, "at": now})
        return "Closed"
    if action == "reconsider":
        if state == "Done":
            allow(actor == v["signed_by"] and signer_ok(r, a))
        else:
            allow(producer or actor == r["owner"])
        expect(state in LIVE - {"Submitted"} or state in ("Closed", "Done"))
        a["valid"] = False
        reset_round(flow)
        return "Submitted"
    if action == "approve":
        allow(producer and signer_ok(r, data))
        expect(state == "Submitted" and not holds)
        expect(b["rounds_used"] < data["max_rounds"] <= r["max_rounds"], "budget_exhausted")
        if b["max_rounds"] != data["max_rounds"]:
            b.update(max_rounds=data["max_rounds"], revision=b["revision"] + 1)
        flow["approval"] = {**data, "by": actor, "at": now, "revision": a["revision"] + 1, "valid": True, "budget": b}
        flow["estimate"] = {
            "original_points": data["points"],
            "points": data["points"],
            "basis": data["estimate_basis"],
        }
        reset_round(flow, revision + 1)
        return "Open"
    expect(valid_grant(r, a) and (not holds or action in ("verify", "observe")), "approval_required")
    if action == "claim":
        allow(pm)
        reasons = eligible(flow, state, r, grade)
        if reasons:
            fail(reasons[0], 409)
        b["rounds_used"] += 1
        b["revision"] += 1
        flow["claim"] = {"id": receipt, "by": actor, "at": now}
        return state
    if action == "reopen" and state == "Done":
        allow(actor == v["signed_by"])
        expect(v["candidate"] == data["candidate"] and data["evidence"] != v["signature"])
        expect(b["rounds_used"] < b["max_rounds"], "budget_exhausted")
        reset_round(flow, revision + 1, data)
        return "Reopen"
    expect(state in LIVE and flow["claim"] and flow["claim"]["by"] == r["pm"])
    if action == "assign":
        allow(pm and team_ok(data, r, a["signer"], flow["makers"]))
        if t or flow["failure"]:
            expect(data["handover"] != "initial")
        # Replacing a reviewer invalidates the corresponding evidence, not the prior authorship.
        if v:
            expect(t["lead"] == data["lead"] and t["collaborators"] == data["collaborators"])
            # A new arrangement cannot erase a failure and sign the unchanged candidate.
            expect(
                not any(x.get("result") == "failed" for x in (v.get("verification", {}), *v["observations"].values()))
            )
            if state == "In Playtest":
                expect(data["observers"])
            if t["validator"] != data["validator"]:
                v.pop("verification", None)
                state = "In Review"
            v["observations"] = {}
        accepted = bool(t and t["accepted"] and t["lead"] == data["lead"])
        flow["assignment"] = {**data, "revision": 1 if not t else t["revision"] + 1, "accepted": accepted}
        flow["makers"] = sorted({*flow["makers"], data["lead"], *data["collaborators"]})
        return state
    expect(t and team_ok(t, r, a["signer"], flow["makers"]))
    if action == "accept":
        allow(actor == t["lead"])
        expect(state in ("Open", "Reopen", "In Progress") and not t["accepted"])
        t["accepted"] = True
        return "In Progress"
    expect(t["accepted"])
    if action == "estimate":
        allow(actor == t["lead"])
        expect(state == "In Progress")
        flow["estimate"].update(points=data["points"], basis=data["reason"])
        return state
    if action == "deliver":
        allow(actor == t["lead"] and set(data["authors"]) == {actor, *t["collaborators"]})
        expect(state == "In Progress" and data["candidate"] != (flow["failure"] or {}).get("candidate"))
        expect(not a["playtest"] or data["playable"])
        flow["acceptance"] = {**data, "decision": "pending", "observations": {}}
        return "In Review"
    expect(state in ("In Review", "In Playtest") and data.get("candidate") == v.get("candidate"))
    verification = v.get("verification", {})
    observations = v["observations"]
    if action == "verify":
        allow(actor == t["validator"])
        expect(state == "In Review" and verification.get("result", "incomplete") == "incomplete")
        v["verification"] = {**data, "by": actor}
        return state
    passed = verification.get("result") == "passed" and verification.get("by") == t["validator"]
    if action == "playtest":
        allow(pm)
        expect(state == "In Review" and passed and a["playtest"] and v["playable"] and t["observers"])
        return "In Playtest"
    if action == "observe":
        allow(actor in t["observers"])
        expect(state == "In Playtest" and observations.get(actor, {}).get("result", "incomplete") == "incomplete")
        observations[actor] = data
        return state
    if action == "reopen":
        allow(pm)
        expect(
            any(
                x.get("result") == "failed" and x["evidence"] == data["evidence"]
                for x in (verification, *observations.values())
            )
        )
        expect(b["rounds_used"] < b["max_rounds"], "budget_exhausted")
        reset_round(flow, revision + 1, data)
        return "Reopen"
    allow(action == "sign" and actor == a["signer"])
    expect(
        passed
        and (
            not a["playtest"]
            or state == "In Playtest"
            and t["observers"]
            and all(observations.get(x, {}).get("result") == "passed" for x in t["observers"])
        )
    )
    v.update(decision="accepted", signed_by=actor, signature=data["evidence"])
    flow["resolution"] = {"by": actor, "at": now, **data}
    return "Done"
