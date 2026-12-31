# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Bind consent to the exact proposal, including independent evidence and workflow guards."""

import html

from .config import VERSION, Data, Problem, digest, fields, key, require, text, uuid
from .grade import RULES, estimate
from .pages import TERMINAL
from .reader import Reader, normalized, revision, take

MUTATIONS = {"add", "comment", "regrade", "status", "close"}


def context(reader: Reader) -> Data:
    return {
        "release": VERSION,
        "target": reader.target,
        "origin": reader.binding.origin,
        "profile_digest": digest(reader.profile),
        "phase": reader.phase,
        "policy_revision": reader.policy,
    }


def authority(reader: Reader, operation: str, intent: str, plan: Data) -> str:
    provider = reader.binding.authorize
    grant = provider(operation, intent) if provider else None
    require(
        isinstance(grant, dict) and grant.get("operation") == operation and text(grant.get("mandate_ref")),
        "not_authorized",
    )
    if plan["operation"] == "close":
        require(
            grant.get("verified") is True
            and grant.get("accepted") is True
            and grant.get("verification") == plan["verification"],
            "not_authorized",
        )
    return grant["mandate_ref"]


def discussion(reader: Reader, data: Data, operation_id: str, *, transition: bool) -> Data:
    fields(data, {"text", "access"})
    require(text(data["text"]) and "\0" not in data["text"] and data["access"] in ("INTERNAL", "EXTERNAL"))
    prefix = "atpp-note:v1:" if transition else "atpp-comment:v1:"
    return {
        "external_source": reader.profile["external_source"],
        "external_id": prefix + operation_id,
        "comment_html": "<p>" + html.escape(data["text"], quote=False) + "</p>",
        "access": data["access"],
    }


def compare(reader: Reader, data: Data, plan: Data) -> Data | None:
    """Authoritative lookup is separate from the all-source search. No implicit adoption."""
    try:
        owner = reader.lookup(plan["payload"]["external_id"])
    except Problem as exc:
        if exc.code != "not_found" or exc.facts.get("http_status") != 404:
            raise
        owner = None
    terms = data.get("related", [])
    require(isinstance(terms, list) and all(map(text, terms)))
    # Also match constituent words; operators supply synonyms and related triggers.
    terms = sorted(set(terms + normalized(data["name"]).split()))
    candidates, coverage = reader.search(data["name"], related=terms, discussions=True)
    if owner is not None:
        match = next((c for c in candidates if c["id"] == owner["id"]), None)
        if match is None:
            owner["comments"] = reader.stream(owner, "comments", visible=True, decision=True)
            candidates.append(owner)
        else:
            require(all(match.get(k) == value for k, value in owner.items()), "scan_incomplete")
    decisions = data.get("comparisons", {})
    require(isinstance(decisions, dict) and decisions.keys() <= {c["id"] for c in candidates})
    unresolved, existing = [], []
    for c in candidates:
        decision = decisions.get(c["id"])
        same_key = owner is not None and c["id"] == owner["id"]
        if decision is not None:
            fields(decision, {"same_intent", "decision_ref"})
            require(type(decision["same_intent"]) is bool and text(decision["decision_ref"]))
            same = decision["same_intent"]
        elif same_key:
            original, proposed = c.get("atpp") or {}, data["atpp"]
            same = (
                normalized(c["name"]) == normalized(data["name"])
                and original.get("kind") == proposed.get("kind")
                and original.get("tr", {}).get("setup") == proposed.get("tr", {}).get("setup")
            )
        else:
            unresolved.append(reader.present(c))
            continue
        if same:
            existing.append(c)
        elif same_key:
            raise Problem("key_intent_conflict")
    if unresolved or len(existing) > 1:
        raise Problem(
            "comparison_required", candidates=unresolved + [reader.present(c) for c in existing], coverage=coverage
        )
    plan.update(comparisons=decisions, compared={c["id"]: digest(c) for c in candidates}, related=terms)
    return existing[0] if existing else None


def capabilities(reader: Reader, operation: str, *, note: bool = False) -> None:
    reader.need("read")
    if operation == "add":
        reader.need("create", "stable")
    elif operation == "regrade":
        reader.need("regrade", "history", "stable")
    elif operation == "comment":
        reader.need("comment", "stable")
    else:
        reader.need("state_cas")
        if note:
            reader.need("transition_note")


def proposal(
    reader: Reader, operation: str, operation_id: str, ref: str | None, data: Data
) -> tuple[Data, Data | None]:
    require(operation in MUTATIONS and uuid(operation_id) and isinstance(data, dict))
    capabilities(reader, operation, note="note" in data)
    payload: Data = {"if_policy_revision": reader.policy}
    plan: Data = {**context(reader), "operation_id": operation_id, "operation": operation, "payload": payload}
    before = None
    if operation == "add":
        fields(data, {"name", "external_id", "atpp"}, {"related", "comparisons"})
        require(ref is None and text(data["name"]) and data["name"] == data["name"].strip())
        initial = reader.state("initial")
        require(reader.states[initial]["group"] not in TERMINAL, "unmapped_state")
        payload.update(
            name=data["name"],
            external_source=reader.profile["external_source"],
            external_id=key(data["external_id"]),
            state=initial,
            atpp=data["atpp"],
        )
    else:
        require(text(ref))
        before = reader.show(ref)
        require(
            not before["archived_at"] and not before["is_draft"] and before["state_group"] != "triage", "not_authorized"
        )
        if not uuid(ref):
            require(reader.show(before["id"]) == before, "target_mismatch")
        plan.update(before=before, requested=ref)
    if operation in ("add", "regrade"):
        require(reader.phase_match, "phase_mismatch")
        current = before["atpp"] if before else None
        if current:
            require(current["rules_version"] == RULES, "unsupported_contract")
        if operation == "regrade":
            fields(data, {"atpp"})
            require(isinstance(data["atpp"], dict))
            if current and current["status"] == "review_required":
                require(before.get("band_history"), "projection_incomplete")
                plan["history_digest"] = digest(reader.stream(before, "history"))
            payload["atpp"] = {**data["atpp"], "revision": revision(before)}
        facts, predicted = estimate(
            data["atpp"], current, reader.phase["server"]["development_phase"], create=operation == "add"
        )
        if facts["kind"] == "idea":
            reader.need("idea")
        if "subtype" in data["atpp"] and facts.get("subtype") is not None:
            require(
                facts["subtype"] in reader.profile["task_subtypes"]
                or facts["subtype"] == (current or {}).get("subtype"),
                "not_authorized",
            )
        plan.update(facts=facts, estimate=predicted)
        if operation == "add":
            return plan, compare(reader, data, plan)
    elif operation == "comment":
        plan["payload"] = discussion(reader, data, operation_id, transition=False)
    else:
        if operation == "close":
            reader.need("stable")
            fields(data, {"verification"}, {"note"})
            verification = data["verification"]
            fields(verification, {"owner", "acceptance_ref", "result", "evidence_refs"})
            require(
                verification["result"] == "passed"
                and all(text(verification[k]) for k in ("owner", "acceptance_ref"))
                and isinstance(verification["evidence_refs"], list)
                and verification["evidence_refs"]
                and all(map(text, verification["evidence_refs"])),
                "verification_required",
            )
            plan["verification"] = verification
            destination = "done"
        else:
            fields(data, {"destination"}, {"note"})
            destination = data["destination"]
        state = reader.state(destination)
        source = reader.states.get(before["state"])
        require(
            source and source["group"] == before["state_group"] and source["group"] not in TERMINAL, "unmapped_state"
        )
        group = reader.states[state]["group"]
        require(group == "completed" if operation == "close" else group not in TERMINAL, "not_authorized")
        payload.update(if_state=before["state"], if_state_revision=before["state_revision"], state=state)
        if "note" in data:
            plan["note"] = discussion(reader, data["note"], operation_id, transition=True)
        if operation == "close":
            plan["discussion_digest"] = digest(reader.stream(before, "comments", decision=True))
    return plan, None


def preview(reader: Reader, plan: Data) -> Data:
    shown = take(
        plan, {"operation_id", "payload", "estimate", "facts", "note", "verification", "compared", "comparisons"}
    )
    if "before" in plan:
        shown["current"] = reader.present(plan["before"])
    unchanged = {
        "comment": ["assessment", "state"],
        "regrade": ["state", "external_key"],
        "status": ["assessment", "external_key"],
        "close": ["assessment", "external_key"],
    }
    return {"action": "preview", "intent": digest(plan), "unchanged": unchanged.get(plan["operation"], []), **shown}
