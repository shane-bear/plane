# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from copy import deepcopy


from fake import ACTOR, PRIMARY, uid
from studio_atpp.config import EXECUTION_STATES
from studio_atpp.wire import Response
from test_contract import Case


class Execution(Case):
    def setUp(self):
        super().setUp()
        p = self.peer
        p.profile["execution_states"] = deepcopy(EXECUTION_STATES)
        p.states = [
            {**x, "id": uid(1000 + i), "project": p.project_id, "is_triage": False, "default": not i}
            for i, x in enumerate(EXECUTION_STATES.values())
        ]
        p.detail["execution_states"] = {x["name"]: x["id"] for x in p.states}
        item = p.seed(state=2)
        self.guard = {"policy_revision": 3, "item": item["id"], "state": item["state"]}
        self.row = dict(
            item=item,
            guard=self.guard,
            complete=True,
            atpp=item["atpp"],
            state={"id": item["state"]},
            role="Execution",
            hierarchy={},
            dependencies={},
            estimate={},
            approval={},
            holds={},
            resolution=None,
            acceptance={},
            history=[],
            fields={"claim": "reason"},
        )
        old = p.route

        def route(method, path, params, body):
            if not path.endswith("/execution/"):
                return old(method, path, params, body)
            if method == "GET":
                return Response(200, PRIMARY, self.row)
            receipt = {"request_id": body["request_id"], "item": item["id"], "id": uid(101)}
            self.row["history"] = [{**receipt, "action": body["action"], "data": body["data"], "by": ACTOR}]
            return Response(200, PRIMARY, receipt)

        p.route = route

    def test_calls_and_replay(self):
        value = self.call("overview", ref="RIDE-17")
        self.assertTrue(value["ok"], value)
        self.assertEqual(len(self.peer.calls), 4)
        self.assertEqual(sum("work-items" in c[1] for c in self.peer.calls), 1)
        options = self.approve("execute", {"guard": self.guard, "action": "claim", "data": {"reason": "go"}})
        self.peer.lose.add("PATCH")
        self.assertEqual(self.call("execute", **options)["write_effect"], "unknown")
        self.assertEqual(len(self.peer.mutations), 1)
        self.peer.lose.clear()
        self.assertEqual(self.call("execute", **options)["write_effect"], "confirmed")
        options["data"]["data"]["reason"] = "changed"
        self.assertEqual(self.call("execute", **options)["code"], "intent_mismatch")
        self.assertEqual(len(self.peer.mutations), 2)

    def test_ambiguous_state(self):
        self.peer.states.append({**self.peer.states[1], "id": uid(4000)})
        self.assertFalse(self.call("doctor")["execution_ready"])
        self.assertFalse(self.call("overview", ref="RIDE-17")["ok"])
        self.assertFalse(self.peer.mutations)
