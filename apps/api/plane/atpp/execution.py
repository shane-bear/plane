# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Both authenticated entry points use the same primary-database transaction and receipt journal."""

import json
from copy import deepcopy
from uuid import UUID, uuid4

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.response import Response

from plane.db.models import ExecutionEvent, ExecutionPolicy, Issue, IssueRelation, State

from .access import authorize
from .core import fail, lock_project, require_capability, require_keys, trusted_write
from .events import publish
from .execution_policy import catalog, members, transition
from .execution_rules import FIELDS, LIVE, decision, eligible, expect, fields, initial
from .projection import item_data
from .reads import visible_issues


def resolve(request, project, ref):
    lookup = {}
    prefix = project.identifier + "-"
    if ref.startswith(prefix) and ref[len(prefix) :].isdecimal() and len(ref[len(prefix) :]) <= 10:
        lookup["sequence_id"] = int(ref[len(prefix) :])
    else:
        try:
            lookup["pk"] = UUID(ref)
        except ValueError:
            fail("not_found", 404)
    rows = visible_issues(request, project).select_related("state", "assessment").select_for_update(of=("self",))
    try:
        return rows.get(**lookup)
    except (Issue.DoesNotExist, Issue.MultipleObjectsReturned):
        fail("not_found", 404)


def relation_gap(issue):
    if (
        issue.parent_id
        or Issue.objects.using("default").filter(parent=issue).exists()
        or IssueRelation.objects.using("default")
        .filter(Q(issue=issue) | Q(related_issue=issue), deleted_at__isnull=True)
        .exists()
    ):
        return "unsupported_relationship"
    return None


def guards(issue, policy, flow, revision, grade):
    return {
        "item": str(issue.pk),
        "policy_revision": policy,
        "state_revision": issue.state_revision,
        "state": str(issue.state_id),
        "approval_revision": flow["approval"]["revision"],
        "round_id": flow["round_id"],
        "budget_revision": flow["approval"]["budget"]["revision"],
        "assignment_revision": (flow["assignment"] or {}).get("revision"),
        "basis_revision": revision,
        "grade_revision": (grade or {}).get("revision"),
    }


def next_step(flow, state, reasons):
    t = flow["assignment"] or {}
    if flow["holds"]:
        return "resolve_hold", next(iter(flow["holds"].values()))["owner"]
    if state == "Backlog":
        return "submit", "human"
    if state == "Submitted":
        return "approve", "producer"
    if state in ("Done", "Closed"):
        return "finished", None
    if not flow["claim"]:
        return ("review_blockers" if reasons else "claim"), "pm"
    if not t:
        return "assign", "pm"
    if not t["accepted"]:
        return "accept", t["lead"]
    if state == "In Progress":
        return "deliver", t["lead"]
    v = flow["acceptance"]
    result = v.get("verification", {}).get("result")
    if result == "failed" or any(x["result"] == "failed" for x in v["observations"].values()):
        b = flow["approval"]["budget"]
        return ("reopen", "pm") if b["max_rounds"] > b["rounds_used"] else ("reconsider", "producer")
    if result != "passed":
        return "verify", t["validator"]
    if flow["approval"]["playtest"]:
        if not t["observers"]:
            return "assign", "pm"
        if state == "In Review":
            return "playtest", "pm"
        for person in t["observers"]:
            if v["observations"].get(person, {}).get("result") != "passed":
                return "observe", person
    return "sign", flow["approval"]["signer"]


def overview(issue, item, flow, guard, r, gap, history):
    state = issue.state.name
    reasons = eligible(flow, state, r, item["atpp"])
    action, owner = next_step(flow, state, reasons) if not gap else ("review_blockers", "pm")
    return {
        "item": item,
        "as_of": timezone.now().isoformat(),
        "guard": guard,
        "complete": not gap,
        "gap": gap,
        "state": {
            "id": str(issue.state_id),
            "name": state,
            "group": issue.state.group,
            "revision": issue.state_revision,
        },
        "role": "Execution" if not gap else None,
        "atpp": item["atpp"],
        "hierarchy": None if gap else {"parent": None, "children": []},
        "dependencies": None if gap else {"blocks": [], "blocked_by": []},
        **flow,
        "dispatch": {
            "eligible": False if gap else not reasons,
            "reasons": [gap] if gap else reasons,
            "claim": flow["claim"],
        },
        "next": {"action": action, "owner": owner},
        "fields": FIELDS,
        "history": history,
    }


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False)


def receipt(event):
    return {
        "id": str(event.pk),
        "item": str(event.issue_id),
        "request_id": str(event.request_id),
        "revision": event.revision,
        "late": event.late,
    }


def late_accept(issue, actor, prior):
    return ExecutionEvent.objects.filter(
        issue=issue,
        late=False,
        revision=prior.get("basis_revision"),
        snapshot__assignment__lead=actor,
        snapshot__round_id=prior.get("round_id"),
        snapshot__assignment__revision=prior.get("assignment_revision"),
    ).exists()


def persist_state(issue, policy, target, user, event_id):
    if issue.state.name == target:
        return
    old = issue.state
    issue.state = State.objects.get(pk=policy.states[target], project=issue.project)
    issue.updated_by = user
    with transition(issue), trusted_write():
        issue.save(using="default", update_fields=["state", "updated_by", "updated_at"], disable_auto_set_user=True)
    publish(
        issue,
        user,
        event_id,
        verb="updated",
        field="state",
        comment="updated the state to",
        old_identifier=old.pk,
        new_identifier=issue.state_id,
        old_value=old.name,
        new_value=target,
    )


@transaction.atomic(using="default")
def execution(request, project, ref):
    if request.query_params:
        fail("invalid_input")
    project = lock_project(project.pk, project.workspace.slug)
    authorize(request, project, "history")
    require_capability(project, "create")
    policy = ExecutionPolicy.objects.using("default").filter(project=project).first()
    if not policy:
        fail("unsupported_contract")
    r = policy.roster
    actor = str(request.user.pk)
    if actor not in {*r["people"], *r["workers"], r["pm"], r["producer"]}:
        fail("not_authorized", 403)
    issue = resolve(request, project, ref)
    events = ExecutionEvent.objects.using("default").filter(issue=issue)
    last = events.filter(late=False).order_by("-revision").first()
    flow = deepcopy(last.snapshot) if last else initial()
    revision = last.revision if last else 0
    item = item_data(issue, project)
    guard = guards(issue, project.policy_revision, flow, revision, item["atpp"])
    gap = relation_gap(issue)
    if (
        not issue.state_id
        or policy.states != catalog(project)
        or policy.states.get(issue.state.name) != str(issue.state_id)
    ):
        fail("unmapped_state", 409)
    if request.method == "GET":
        if flow["approval"]["valid"]:
            required = {r["pm"], r["producer"], flow["approval"]["signer"]}
            if members(project, required) != required:
                gap = gap or "invalid_member"
        history = [
            {
                **receipt(e),
                "by": str(e.actor_id),
                "at": e.created_at.isoformat(),
                "action": e.command["action"],
                "data": e.command["data"],
            }
            for e in events.order_by("created_at", "pk")
        ]
        return Response(overview(issue, item, flow, guard, r, gap, history))
    raw = request.data
    keys = {"request_id", "action", "data", "guard"}
    require_keys(raw, keys, keys)
    try:
        request_id = UUID(str(raw["request_id"]))
    except ValueError:
        fail("invalid_input")
    previous = ExecutionEvent.objects.filter(project=project, actor=request.user, request_id=request_id).first()
    if previous:
        expect(previous.issue_id == issue.pk and canonical(previous.command) == canonical(raw), "request_conflict")
        return Response(receipt(previous))
    action, data, prior = raw["action"], raw["data"], raw["guard"]
    fields(action, data)
    if not isinstance(prior, dict) or prior.get("item") != str(issue.pk):
        fail("invalid_input")
    event_id = uuid4()
    late = False
    if canonical(guard) != canonical(prior):
        if action != "accept" or type(prior.get("basis_revision")) is not int or not late_accept(issue, actor, prior):
            fail("execution_conflict", 409)
        late = True
    else:
        if gap and action not in ("reconsider", "terminate", "hold", "release"):
            fail(gap, 409)
        target = decision(
            flow,
            issue.state.name,
            issue.state_revision,
            item["atpp"],
            r,
            actor,
            action,
            data,
            str(event_id),
            timezone.now().isoformat(),
        )
        if (target in LIVE and flow["approval"]["valid"] and action not in ("hold", "release")) or target == "Done":
            required = {r["pm"], r["producer"], flow["approval"]["signer"]}
            if t := flow["assignment"]:
                required.update([t["lead"], t["validator"], *t["observers"], *t["collaborators"]])
            expect(members(project, required) == required, "invalid_member")
        persist_state(issue, policy, target, request.user, event_id)
        revision += 1
    event = events.create(
        id=event_id,
        project=project,
        issue=issue,
        actor=request.user,
        request_id=request_id,
        revision=revision,
        command=raw,
        snapshot=flow,
        late=late,
    )
    return Response(receipt(event))
