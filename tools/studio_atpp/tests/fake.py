# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Synthetic contract peer with separately observable commits, responses and page faults."""

import json
from copy import deepcopy
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from studio_atpp import Binding
from studio_atpp.wire import Response

STAMP = "2026-05-01T01:00:00.000000Z"
PRIMARY = {"Plane-Read": "atpp-v1-primary", "Cache-Control": "no-store"}
ACTOR = str(UUID(int=9000))
TOKEN = "private-test-value"
BUG = {"kind": "bug", "severity": "S1", "probability": "P2", "tr": {"untested": True}, "evidence": "run:A"}
ADD = {"name": "Boarding stops", "external_id": "transit:default", "atpp": BUG}
CHANGE = {"atpp": {"probability": "P1", "change_reason": "Observed wider exposure", "evidence": "run:B"}}
NOTE = {"text": "Awaiting result", "access": "INTERNAL"}
STATUS = {"destination": "in_progress", "note": NOTE}
PROFILES = Path(__file__).resolve().parents[1] / "studio_atpp" / "profiles"


def uid(n):
    return str(UUID(int=n))


def project(name):
    return json.loads((PROFILES / (name + ".json")).read_bytes())


def graded(inputs, revision, phase):
    data = {
        "direct_requirement": False,
        "severity": None,
        "probability": None,
        "task_anchor": None,
        "subtype": None,
        "has_decision": bool(inputs.get("decision_ref")),
        "rules_version": "ATPP-1.1",
        "revision": revision,
        "status": "rated",
        **inputs,
    }
    if data["kind"] == "idea":
        data.update(code=None, scope=None, status="pending")
    elif data["kind"] == "task":
        data.update(code="ATPP-" + data["task_anchor"], scope="Task")
    elif not data["probability"] or not data["severity"]:
        data.update(code="ATPP-11", status="needs_evidence", scope="Undecidable")
    else:
        code = {"P1": "02", "P2": "04", "P3": "06"}[data["probability"]]
        scope = "Unfiltered" if phase is None else "InPhase" if phase == "Build" or code == "02" else "OutOfPhase"
        data.update(code="ATPP-" + code, scope="Direct" if data["direct_requirement"] else scope)
    return data


class Peer:
    def __init__(self, name="ride"):
        self.profile = project(name)
        self.project_id = self.profile["project_id"]
        self.source = self.profile["external_source"]
        self.phase = {
            "source": self.profile["phase_source"],
            "development_phase": "Build" if name == "reef" else "Explore",
            "phase_ref": "policy:7",
        }
        self.capabilities = [
            "read",
            "stable",
            "filter",
            "history",
            "create",
            "regrade",
            "state_cas",
            "transition_note",
            "idea",
        ]
        self.contract = {
            "schema": 1,
            "rules_version": "ATPP-1.1",
            "capabilities": self.capabilities,
            "policy_revision": 3,
            "development_phase": self.phase["development_phase"],
            "phase_ref": "policy:7",
        }
        self.detail = {
            "priority_mode": "standard" if name == "control" else "atpp",
            "atpp_contract": self.contract,
            "allowed_actions": self.capabilities + ["comment"],
            "id": self.project_id,
            "workspace_slug": self.profile["workspace"],
            "identifier": self.profile["identifier"],
        }
        if name == "control":
            self.contract["capabilities"] = []
        self.states = [
            {**state, "id": uid(1000 + i), "project": self.project_id, "is_triage": False, "default": not i}
            for i, state in enumerate(self.profile["states"].values())
        ]
        self.items = {}
        self.events = {}
        self.comments = {}
        self.activities = {}
        self.calls = []
        self.lose = set()
        self.fault = None
        self.origin = "https://test.invalid"
        self.actor = ACTOR
        self.grants = {}

    def binding(self, directory):
        return Binding(
            self.profile,
            self.origin,
            ACTOR,
            lambda: TOKEN,
            lambda: self.phase,
            True,
            Path(directory) / "journal.db",
            lambda op, intent: self.grants.get(intent),
        )

    def grant(self, preview):
        self.grants[preview["intent"]] = {"operation": preview["operation"], "mandate_ref": "request:1"}
        return {"operation_id": preview["operation_id"], "intent": preview["intent"], "mode": "write"}

    @property
    def mutations(self):
        return [x for x in self.calls if x[0] != "GET"]

    def seed(self, n=17, *, name="Boarding stops", facts=BUG, source=None, external_id=None, state=0):
        item = {
            "id": uid(n),
            "sequence_id": n,
            "name": name,
            "project": self.project_id,
            "created_at": STAMP,
            "created_by": ACTOR,
            "priority": "none",
            "external_source": source,
            "external_id": external_id,
            "is_draft": False,
            "archived_at": None,
            "state": self.states[state]["id"],
            "state_revision": 1,
            "state_group": self.states[state]["group"],
            "policy_revision": self.contract["policy_revision"],
        }
        self.items[uid(n)] = item
        self.comments[uid(n)], self.activities[uid(n)], self.events[uid(n)] = [], [], []
        if self.detail["priority_mode"] == "atpp":
            item["atpp"] = None
            if facts:
                self.assess(item, facts)
        return item

    def assess(self, item, changes):
        old = item["atpp"]
        prior = {} if not old or changes.get("kind", old["kind"]) != old["kind"] else old
        facts = {
            k: v
            for k, v in {**prior, **changes}.items()
            if k not in {"change_reason", "status", "code", "scope", "revision", "confirm_review", "has_decision"}
            and v is not None
        }
        if facts.get("probability") and facts.get("severity"):
            facts.pop("needed_evidence", None)
        number = len(self.events[item["id"]]) + 1
        item["atpp"] = a = graded(facts, number, self.contract["development_phase"])
        self.events[item["id"]].insert(
            0,
            {
                "id": uid(number + 2000),
                "issue": item["id"],
                "created_at": STAMP,
                "actor": ACTOR,
                "revision": number,
                "before": old,
                "after": a,
                "reason": changes.get("change_reason", "created"),
                "evidence": changes.get("evidence", ""),
                "policy": deepcopy(self.contract),
                "previous_priority": item["priority"],
            },
        )
        bands = ("urgent", "high", "high", "high", "medium", "medium", "medium", "low", "low", "low", "none")
        item["priority"] = bands[int(a["code"][-2:]) - 1] if a["code"] else "none"

    def page(self, kind, rows, params):
        size = int(params.get("per_page", "100"))
        cursor = params.get("cursor", kind + ":0")
        if not cursor.startswith(kind + ":"):
            return Response(400, PRIMARY, {"code": "invalid_cursor"})
        offset = int(cursor.split(":")[1])
        page = rows[offset : offset + size]
        more = len(rows) > offset + size
        echo = {
            "order_by": {"states": "id", "history": "-revision"}.get(kind, "-created_at,-id"),
            "fields": [],
            "expand": [],
            "population": params.get("population", "regular"),
            "lifecycle": params.get("lifecycle", "all"),
            "external_source": params.get("external_source"),
            "per_page": size,
        }
        if params.get("fields"):
            echo["fields"] = params["fields"].split(",")
        body = {
            "count": len(page),
            "results": page,
            "pagination": "stable",
            "next_page_results": more,
            "next_cursor": f"{kind}:{offset + size}" if more else None,
            "policy_revision": 3,
            "selection": echo,
            "applied_atpp_filters": {k: v.split(",") for k, v in params.items() if k.startswith("atpp_")},
        }
        if kind == "history":
            body["head_revision"] = len(rows)
        return Response(200, PRIMARY, body)

    def __call__(self, method, url, headers, body, timeout):
        assert url.startswith(self.origin + "/api/v1/")
        assert headers["Plane-Read"] == PRIMARY["Plane-Read"] and headers["X-API-Key"] == TOKEN
        parsed = urlsplit(url)
        params = parse_qs(parsed.query)
        assert all(len(v) == 1 for v in params.values())
        params = {k: v[0] for k, v in params.items()}
        path = parsed.path.removeprefix("/api/v1/")
        self.calls.append((method, path, params, deepcopy(body)))
        reply = self.route(method, path, params, body)
        if method in self.lose:
            raise TimeoutError(TOKEN)
        reply = deepcopy(reply)
        if self.fault:
            return self.fault(method, path, params, reply)
        return reply

    def route(self, method, path, params, body):
        if path == "users/me/":
            return Response(200, PRIMARY, {"id": self.actor, "private": TOKEN})
        if path.endswith(self.project_id + "/"):
            return Response(200, PRIMARY, self.detail)
        if path.endswith("states/"):
            return self.page("states", self.states, params)
        tail = path.split("work-items/")[1].strip("/").split("/")
        if not tail[0]:
            if method == "POST":
                return Response(
                    201,
                    PRIMARY,
                    self.seed(
                        name=body["name"],
                        external_id=body["external_id"],
                        source=body["external_source"],
                        facts=body["atpp"],
                    ),
                )
            rows = sorted(self.items.values(), key=lambda r: r["id"], reverse=True)
            if "external_source" in params:
                rows = [item for item in rows if item["external_source"] == params["external_source"]]
            if "external_id" in params:
                assert set(params) == {"external_id", "external_source"}
                for item in rows:
                    if item["external_id"] == params["external_id"]:
                        return Response(200, PRIMARY, item)
                return Response(404, PRIMARY, {"code": "not_found"})
            if params.get("lifecycle") == "active":
                rows = [item for item in rows if item["state_group"] not in ("completed", "cancelled")]
            return self.page("items", rows, params)
        if tail[0] == "search":
            return Response(
                200,
                PRIMARY,
                {
                    "issues": [
                        {
                            "id": i["id"],
                            "sequence_id": i["sequence_id"],
                            "project_id": i["project"],
                            "workspace__slug": "sandbox",
                            "project__identifier": self.profile["identifier"],
                        }
                        for i in list(self.items.values())[:10]
                    ]
                },
            )
        pk = uid(int(tail[0].split("-")[-1])) if tail[0].startswith(self.profile["identifier"] + "-") else tail[0]
        if pk not in self.items:
            return Response(404, PRIMARY, {"code": "not_found"})
        item = self.items[pk]
        if len(tail) == 1:
            if method == "PATCH":
                assert "atpp/v1/" in path
                if "atpp" in body:
                    self.assess(item, body["atpp"])
                elif body["state"] != item["state"]:
                    item.update(
                        state=body["state"],
                        state_revision=item["state_revision"] + 1,
                        state_group=next(s["group"] for s in self.states if s["id"] == body["state"]),
                    )
            return Response(200, PRIMARY, item)
        if tail[1] == "comments":
            if method == "POST":
                saved = {
                    "id": uid(3000 + len(self.comments[pk])),
                    "issue": pk,
                    "actor": ACTOR,
                    "created_at": STAMP,
                    **{k: body[k] for k in ("external_source", "external_id", "comment_html", "access")},
                }
                if "atpp/v1/" in path:
                    saved["binding"] = {
                        k: body[k] for k in ("if_policy_revision", "if_state", "if_state_revision", "state")
                    }
                self.comments[pk].insert(0, saved)
                return Response(201, PRIMARY, saved)
            if "external_id" in params:
                assert set(params) == {"external_id", "external_source"}
                found = [c for c in self.comments[pk] if c["external_id"] == params["external_id"]]
                return Response(200, PRIMARY, found[0]) if found else Response(404, PRIMARY, {"code": "not_found"})
            return self.page("comments", self.comments[pk], params)
        if tail[1] == "activities":
            return self.page("activities", self.activities[pk], params)
        return self.page("history", self.events[pk], params)
