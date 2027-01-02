# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from fake import ACTOR, ADD, BUG, CHANGE, NOTE, PRIMARY, PROFILES, STAMP, STATUS, TOKEN, Peer, uid
from studio_atpp import legacy_result, portfolio, resolve, run
from studio_atpp.cli import main
from studio_atpp.config import Problem
from studio_atpp.grade import estimate
from studio_atpp.pages import ITEM
from studio_atpp.wire import Response


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.use(Peer())

    def use(self, peer):
        self.peer = peer
        self.binding = peer.binding(self.root)

    def call(self, operation, **options):
        return run(self.binding, operation, transport=self.peer, **options)

    def approve(self, operation, data, ref="RIDE-17"):
        options = {"data": data, "ref": ref}
        count = len(self.peer.mutations)
        preview = self.call(operation, mode="dry-run", **options)
        self.assertTrue(preview["ok"], preview)
        self.assertEqual(preview["action"], "preview")
        self.assertEqual(count, len(self.peer.mutations))
        return {**options, **self.peer.grant(preview)}


class Estimate(unittest.TestCase):
    def test_consequence_exposure_table_and_task_anchors(self):
        for severity, grades in {
            "S1": ["01", "02", "04", "06"],
            "S2": [None, "03", "05", "08"],
            "S3": [None, "07", "09", "10"],
        }.items():
            for index, grade in enumerate(grades):
                data = {**BUG, "severity": severity, "probability": f"P{index}"}
                if index == 0:
                    data.update(smoke_block="QA and work stopped", smoke_ref="smoke:1")
                if grade is None:
                    with self.assertRaises(Problem):
                        estimate(data, None, "Explore", create=True)
                else:
                    prediction = estimate(data, None, "Explore", create=True)[1]
                    self.assertEqual(prediction["code"], "ATPP-" + grade)
                    self.assertEqual(prediction["scope"], "InPhase" if grade <= "03" else "OutOfPhase")
        for n in range(1, 12):
            task = {"kind": "task", "task_anchor": f"{n:02d}", "rationale": "milestone"}
            if n in (1, 2, 4, 5, 6, 8):
                self.assertEqual(estimate(task, None, None, create=True)[1]["code"], f"ATPP-{n:02d}")
            else:
                with self.assertRaises(Problem):
                    estimate(task, None, None, create=True)

    def test_ten_of_ten_and_withdrawal_require_gap_not_exposure(self):
        tr = {"successes": 10, "attempts": 10, "setup": "conditional", "revision": "build:7", "environment": "test"}
        unknown = {"kind": "bug", "tr": tr, "needed_evidence": "exposure unknown", "evidence": "run:A"}
        for axes in ({}, {"severity": "S1"}, {"probability": "P2"}):
            self.assertEqual(estimate({**unknown, **axes}, None, "Build", create=True)[1]["code"], "ATPP-11")
        with self.assertRaises(Problem):
            estimate({"change_reason": "withdrawn", "evidence": "run:B", "probability": None}, BUG, "Build")


class Reads(Case):
    def test_identity_before_project_no_response_disclosure(self):
        self.peer.actor = uid(99)
        result = self.call("doctor")
        self.assertEqual(result["code"], "identity_mismatch")
        self.assertNotIn(TOKEN, json.dumps(result))
        self.assertEqual([c[1] for c in self.peer.calls], ["users/me/"])
        self.peer.actor = ACTOR
        self.peer.detail["workspace_slug"] = "another"
        self.assertEqual(self.call("doctor")["code"], "target_mismatch")
        self.assertFalse(self.peer.mutations)

    def test_coverage_populations(self):
        for n, source in enumerate([self.peer.source, None, "external", self.peer.source], 1):
            self.peer.seed(n, source=source, state=-1 if n == 4 else 0)
        for managed, all_states, expected in [
            (False, False, [1, 2, 3]),
            (False, True, [1, 2, 3, 4]),
            (True, False, [1]),
            (True, True, [1, 4]),
        ]:
            result = self.call("list", visible=True, managed=managed, all_states=all_states, per_page=2)
            self.assertTrue(result["complete"], result)
            self.assertFalse(result["snapshot"])
            self.assertEqual(expected, sorted(row["sequence_id"] for row in result["items"]))
            self.assertEqual(result["coverage"]["population"], "visible")

    def test_legacy_native_null_and_dispute_are_distinct(self):
        row = self.peer.seed(name="[ATPP-02] Boarding stops")
        result = self.call("show", ref="RIDE-17")
        self.assertIn("legacy_title_conflict", result["warnings"])
        self.assertEqual(legacy_result(result)["atpp"], "04")
        row["atpp"] = None
        result = self.call("show", ref=uid(17))
        self.assertIsNone(legacy_result(result)["atpp"])
        self.assertEqual(result["item"]["legacy_hint"], "ATPP-02")
        self.assertEqual(result["item"]["assessment"]["status"], "unclassified")
        del row["atpp"]
        self.assertEqual(self.call("show", ref=uid(17))["code"], "projection_incomplete")
        self.peer.detail.pop("atpp_contract")
        self.assertEqual(self.call("show", ref=uid(17), legacy=True)["item"]["assessment"]["source"], "legacy_title")
        self.assertEqual(self.call("doctor")["priority_mode"], "unknown")
        self.use(Peer("control"))
        row = self.peer.seed()
        self.assertEqual(self.call("list")["items"][0]["assessment"]["source"], "standard")
        self.assertEqual(self.call("list", filters={"atpp_code": "ATPP-04"})["code"], "unsupported_contract")
        row["atpp"] = None
        self.assertEqual(self.call("show", ref="CTRL-17")["code"], "projection_incomplete")

    def test_flat_readers_keep_names_and_consume_only_complete_discussions(self):
        row = self.peer.seed(name="[ATPP-02][bug] Boarding stops", source=self.peer.source, external_id="0")
        row["description_html"] = "<p>First &amp; second</p><p>Third</p>"
        self.peer.comments[row["id"]].append(
            {
                "id": uid(3000),
                "issue": row["id"],
                "actor": ACTOR,
                "created_at": STAMP,
                "comment_html": "<p>One<br>Two</p>",
                "access": "EXTERNAL",
                "external_source": None,
                "external_id": None,
            }
        )
        expected = {
            "item": "RIDE-17",
            "title": row["name"],
            "state": "Backlog",
            "group": "backlog",
            "atpp": "04",
            "kind": "bug",
            "external_source": self.peer.source,
            "external_id": "0",
        }
        self.assertEqual(legacy_result(self.call("list")), [expected])
        self.assertEqual(legacy_result(self.call("lookup", ref="0")), expected)
        self.assertEqual(legacy_result(self.call("search", ref="Boarding")), [expected])
        self.assertEqual(
            legacy_result(self.call("show", ref="RIDE-17", comments=True)),
            {
                **expected,
                "description": "First & second\nThird",
                "comments": [{"id": uid(3000), "created_at": STAMP, "text": "One\nTwo"}],
            },
        )
        report = legacy_result(self.call("doctor"))
        self.assertEqual(report["project"], "RIDE")
        self.assertEqual(report["uuid"], row["project"])
        self.assertIn(["Backlog", "backlog"], report["available"])
        self.peer.comments[row["id"]][0]["issue"] = uid(42)
        incomplete = legacy_result(self.call("show", ref="RIDE-17", comments=True))
        self.assertFalse(incomplete["ok"])
        self.assertNotIn("comments", incomplete)
        self.assertFalse(self.peer.mutations)

    def test_flat_task_subtypes_and_explicit_historical_pending(self):
        row = self.peer.seed(
            name="[ATPP-pending][idea] Boarding",
            facts={"kind": "task", "subtype": "art", "task_anchor": "08", "rationale": "Props"},
        )
        current = self.call("show", ref="RIDE-17")
        self.assertTrue(current["ok"], current)
        self.assertEqual(current["item"]["priority"], "low")
        self.assertIn("legacy_title_conflict", current["warnings"])
        self.assertEqual(legacy_result(current)["kind"], "art")
        self.assertEqual(legacy_result(current)["atpp"], "08")
        row["atpp"] = None
        self.assertIsNone(legacy_result(self.call("show", ref="RIDE-17"))["atpp"])
        del row["atpp"]
        self.peer.detail.pop("atpp_contract")
        historical = legacy_result(self.call("show", ref="RIDE-17", legacy=True))
        self.assertEqual((historical["kind"], historical["atpp"]), ("idea", "pending"))

    def test_native_projection_required_everywhere(self):
        row = self.peer.seed(source=self.peer.source, external_id="0")
        self.assertEqual(self.call("lookup", ref=0)["item"]["id"], uid(17))
        del row["atpp"]
        for op, kwargs in [
            ("lookup", {"ref": "0"}),
            ("show", {"ref": uid(17)}),
            ("show", {"ref": "RIDE-17"}),
            ("list", {}),
            ("search", {"ref": "boarding"}),
        ]:
            self.assertEqual(self.call(op, **kwargs)["code"], "projection_incomplete")

    def test_search_exhaustive_vs_legacy_slice(self):
        for i in range(1, 12):
            self.peer.seed(i)
        result = self.call("search", ref=" BOARDING   STOPS ")
        self.assertTrue(result["complete"], result)
        self.assertEqual(len(result["items"]), 11)
        self.assertEqual(self.call("search", ref="RIDE-11")["items"][0]["id"], uid(11))
        result = self.call("search", ref="Boarding", wrapper=True)
        self.assertEqual(len(result["items"]), 10)
        self.assertFalse(result["complete"])
        self.assertIn("possibly_truncated", result["warnings"])
        self.peer.items.pop(uid(11))
        self.peer.items.pop(uid(10))
        self.assertFalse(self.call("search", ref="Boarding", wrapper=True)["complete"])

    def test_selection_and_cursor_audit_including_empty_page(self):
        self.peer.seed(1)
        self.peer.seed(2)
        fields = ",".join(sorted(ITEM | {"atpp"}, reverse=True))
        result = self.call("list", per_page=1, filters={"atpp_code": " ATPP-04,ATPP-02,ATPP-04"}, fields=fields)
        self.assertEqual(result["coverage"]["filters"], {"atpp_code": ["ATPP-02", "ATPP-04"]})
        self.assertEqual(result["coverage"]["fields"], sorted(ITEM | {"atpp"}))
        self.assertFalse(self.call("list", fields="id")["ok"])
        for mutate in [
            lambda page: page.update(count=2),
            lambda page: page.update(next_cursor=None),
            lambda page: page.update(applied_atpp_filters={"atpp_status": ["rated"]}),
            lambda page: page["selection"].update(population="visible"),
            lambda page: page.update(next_cursor="comments:1"),
            lambda page: page.update(policy_revision=4),
            lambda page: page["results"][0].update(id=uid(17)),
        ]:

            def fault(method, path, query, reply):
                if path.endswith("work-items/") and reply.status == 200:
                    mutate(reply.data)
                return reply

            self.peer.fault = fault
            result = self.call("list", per_page=1)
            self.assertFalse(result["complete"], result)
            self.assertNotIn("items", result)
        self.peer.items.clear()
        self.peer.fault = (
            lambda m, p, q, r: replace(r, data={**r.data, "selection": {}}) if p.endswith("work-items/") else r
        )
        self.assertEqual(self.call("list")["code"], "scan_incomplete")

    def test_streams_not_interleaved_and_not_truncated(self):
        row = self.peer.seed()
        for n in range(201, 0, -1):
            base = {"issue": row["id"], "actor": ACTOR, "created_at": STAMP, "id": uid(4000 + n)}
            self.peer.activities[row["id"]].append({**base, "verb": "updated", "field": "priority"})
            self.peer.comments[row["id"]].append(
                {**base, "comment_html": "text", "access": "INTERNAL", "external_id": None, "external_source": None}
            )
        result = self.call("show", ref="RIDE-17", comments=True, activities=True, history=True)
        self.assertTrue(result["ok"], result)
        for stream in ("comments", "activities"):
            self.assertEqual(len(result[stream]["rows"]), 201)
            self.assertEqual(result[stream]["rows"][-1]["id"], uid(4001))
        self.peer.comments[row["id"]][-1]["issue"] = uid(99)
        self.assertFalse(self.call("show", ref="RIDE-17", comments=True)["complete"])
        self.peer.events[row["id"]].clear()
        self.assertEqual(self.call("show", ref="RIDE-17", history=True)["code"], "scan_incomplete")

    def test_phase_reference_explicit_absence_and_unknown(self):
        self.peer.phase["phase_ref"] = "policy:07"
        self.assertIn("phase_mismatch", self.call("doctor")["warnings"])
        self.assertEqual(self.call("list", filters={"atpp_scope": "InPhase"})["code"], "phase_mismatch")
        self.peer.phase.update(phase_ref="policy:7", development_phase=None)
        self.peer.contract["development_phase"] = None
        self.peer.seed()
        self.assertEqual(self.call("list")["items"][0]["assessment"]["scope"], "Unfiltered")
        self.binding = replace(self.binding, phase=lambda: None)
        self.assertFalse(self.call("doctor")["phase"]["agreement"])

    def test_restart_discards_prefix_and_reauthenticates(self):
        self.peer.seed(2)
        self.peer.seed(1)
        broken = False

        def once(method, path, params, reply):
            nonlocal broken
            if "cursor" in params and not broken:
                broken = True
                self.peer.seed(3)
                return Response(400, PRIMARY, {"code": "invalid_cursor"})
            return reply

        self.peer.fault = once
        result = self.call("list", per_page=1)
        self.assertIn("scan_restarted", result["warnings"])
        self.assertEqual([i["sequence_id"] for i in result["items"]], [3, 2, 1])
        self.assertEqual(sum(p.endswith("states/") for _, p, _, _ in self.peer.calls), 2)

    def test_unsupported_rules_disable_interpretation_not_ordinary_reads(self):
        self.peer.seed()
        self.peer.contract["rules_version"] = "future"
        result = self.call("show", ref="RIDE-17")
        self.assertTrue(result["ok"])
        self.assertEqual(result["item"]["assessment"]["source"], "unknown")
        self.assertNotIn("code", result["item"]["assessment"])
        self.assertEqual(
            self.call("regrade", mode="dry-run", ref="RIDE-17", data=CHANGE)["code"], "unsupported_contract"
        )
        self.assertFalse(self.peer.mutations)

    def test_page_policy_and_same_key_across_projects(self):
        same = "shared-producer"
        for name, prefix in [("ride", "RIDE"), ("reef", "REEF")]:
            self.use(Peer(name))
            self.peer.profile["external_source"] = same
            self.peer.seed(source=same, external_id="0")
            self.assertEqual(self.call("lookup", ref=" 0 ")["item"]["identifier"], prefix + "-17")
        self.peer.items[uid(17)]["project"] = uid(800)
        self.assertEqual(self.call("lookup", ref="0")["code"], "target_mismatch")
        self.assertEqual(self.call("show", ref=uid(17))["code"], "target_mismatch")
        self.peer.items.clear()

        def drift(method, path, query, reply):
            if path.endswith("work-items/"):
                reply.data["policy_revision"] += 2
            return reply

        self.peer.fault = drift
        self.assertFalse(self.call("list")["complete"])

    def test_isolated_portfolio_and_mid_scan_identity(self):
        reef = Peer("reef")
        self.peer.seed()
        reef.seed()

        def transport(method, url, *args):
            if url.endswith("users/me/"):
                return Response(200, PRIMARY, {"id": ACTOR})
            if reef.project_id in url:
                return Response(403, PRIMARY, {"private": TOKEN})
            return self.peer(method, url, *args)

        result = portfolio([self.binding, reef.binding(self.root)], transport=transport)
        self.assertFalse(result["complete"])
        self.assertIn("ATPP-1.1", result["projects"][0]["groups"])
        self.assertEqual(result["projects"][1]["outcome"], "unknown")
        self.assertNotIn("groups", result["projects"][1])

        def switch(method, path, query, reply):
            if path.endswith("work-items/"):
                self.peer.actor = uid(20)
            return reply

        self.peer.fault = switch
        self.assertEqual(self.call("list")["code"], "identity_mismatch")


class Writes(Case):
    def test_add_human_regrade_fresh_surfaces(self):
        args = self.approve("add", ADD, None)
        result = self.call("add", **args)
        self.assertEqual(result["write_effect"], "confirmed", result)
        self.assertEqual(result["item"]["assessment"]["code"], "ATPP-04")
        self.assertIn("atpp/v1/work-items/", self.peer.mutations[0][1])
        self.peer.assess(self.peer.items[uid(17)], CHANGE["atpp"])
        for row in [
            self.call("show", ref="RIDE-17")["item"],
            self.call("lookup", ref=ADD["external_id"])["item"],
            self.call("list")["items"][0],
            self.call("search", ref="boarding")["items"][0],
        ]:
            self.assertEqual(row["assessment"]["code"], "ATPP-02")
            self.assertEqual(row["state_revision"], 1)
        self.assertEqual(self.call("add", **args)["action"], "existing")
        self.assertEqual(len(self.peer.mutations), 1)

    def test_keyless_web_regrade_and_stale_intent(self):
        row = self.peer.seed()
        args = self.approve("regrade", CHANGE)
        result = self.call("regrade", **args)
        self.assertEqual(result["write_effect"], "confirmed", result)
        self.assertEqual(result["item"]["assessment"]["revision"], 2)
        self.assertIsNone(row["external_id"])
        self.assertNotIn("external_source", self.peer.mutations[0][3])
        self.assertEqual(self.call("regrade", **args)["code"], "intent_mismatch")
        self.assertEqual(len(self.peer.mutations), 1)

    def test_unclassified_direct_missing_axis_and_p0(self):
        self.peer.seed(facts=None)
        partial = {
            **BUG,
            "probability": None,
            "needed_evidence": "Exposure",
            "direct_requirement": True,
            "requirement_ref": "qa:7",
            "change_reason": "Initial classification",
        }
        args = self.approve("regrade", {"atpp": partial})
        result = self.call("regrade", **args)
        self.assertEqual(result["item"]["assessment"]["code"], "ATPP-11")
        self.assertEqual(self.peer.mutations[0][3]["atpp"]["revision"], 0)
        args = self.approve("regrade", CHANGE)
        result = self.call("regrade", **args)
        self.assertEqual(result["item"]["assessment"]["scope"], "Direct")
        self.assertNotIn("needed_evidence", result["item"]["assessment"])
        for facts in ({**BUG, "probability": "P0"}, {**BUG, "tr": {"untested": 1}}, {**BUG, "priority": "urgent"}):
            self.assertEqual(self.call("add", data={**ADD, "atpp": facts}, mode="dry-run")["code"], "invalid_input")

    def test_profile_and_server_capabilities(self):
        for name, expected in [("ride", "OutOfPhase"), ("reef", "InPhase")]:
            self.use(Peer(name))
            result = self.call("add", data=ADD, mode="dry-run")
            self.assertEqual(result["estimate"]["scope"], expected)
            self.assertEqual(result["estimate"]["code"], "ATPP-04")
        idea = self.call("add", data={**ADD, "atpp": {"kind": "idea"}}, mode="dry-run")
        self.assertEqual(idea["code"], "not_authorized")
        self.peer.seed(facts={"kind": "task", "subtype": "audio", "task_anchor": "04", "rationale": "fix mix"})
        result = self.call(
            "regrade", mode="dry-run", ref="REEF-17", data={"atpp": {"evidence": "mix:2", "change_reason": "review"}}
        )
        self.assertEqual(result["facts"]["subtype"], "audio")
        self.peer.detail["allowed_actions"] = ["read", "stable"]
        self.assertEqual(self.call("regrade", mode="dry-run", ref="REEF-17", data=CHANGE)["code"], "not_authorized")

    def test_task_idea_and_conversion_history(self):
        for subtype in ("feature", "art", "research", "human", None):
            self.use(Peer())
            facts = {"kind": "task", "task_anchor": "04", "rationale": "Acceptance"}
            if subtype:
                facts["subtype"] = subtype
            result = self.call("add", **self.approve("add", {**ADD, "atpp": facts}, None))
            self.assertEqual(result["item"]["assessment"]["subtype"], subtype)
            self.assertEqual(result["item"]["assessment"]["scope"], "Task")
        args = self.approve(
            "regrade",
            {"atpp": {"kind": "idea", "decision_ref": "owner:2", "change_reason": "Hold", "evidence": "run:C"}},
        )
        self.assertEqual(legacy_result(self.call("regrade", **args))["atpp"], "pending")
        events = self.call("show", ref="RIDE-17", history=True)["history"]["rows"]
        self.assertEqual(events[0]["after"]["decision_ref"], "owner:2")
        self.assertEqual(events[1]["after"]["kind"], "task")

    def test_bound_origin_and_target_and_missing_mandate(self):
        self.peer.seed()
        args = self.approve("regrade", CHANGE)
        grants = self.peer.grants.copy()
        self.peer.grants.clear()
        self.assertEqual(self.call("regrade", **args)["code"], "not_authorized")
        self.peer.grants.update(grants)
        self.peer.origin = "https://different.invalid"
        self.binding = self.peer.binding(self.root)
        self.assertEqual(self.call("regrade", **args)["code"], "intent_mismatch")
        self.assertEqual(self.call("show", ref="REEF-17")["code"], "target_mismatch")
        self.assertFalse(self.peer.mutations)
        self.use(Peer("reef"))
        self.peer.seed()
        self.peer.grants.update(grants)
        self.assertEqual(self.call("regrade", **{**args, "ref": "REEF-17"})["code"], "intent_mismatch")
        self.assertFalse(self.peer.mutations)

    def test_create_compares_all_candidates_and_exact_key(self):
        owner = self.peer.seed(source=self.peer.source, external_id=ADD["external_id"], name="Different trigger")
        self.assertEqual(self.call("add", data=ADD, mode="dry-run")["code"], "key_intent_conflict")
        owner.update(external_id=None, name=ADD["name"], is_draft=True)
        result = self.call("add", data=ADD, mode="dry-run")
        self.assertEqual(result["code"], "comparison_required")
        self.assertTrue(result["candidates"][0]["is_draft"])
        self.assertIn("comments", result["candidates"][0])
        data = {**ADD, "comparisons": {uid(17): {"same_intent": True, "decision_ref": "triage:2"}}}
        self.assertEqual(self.call("add", data=data, mode="dry-run")["action"], "existing")
        self.assertFalse(self.peer.mutations)

    def test_old_node_and_redacted_conflict(self):
        self.peer.seed()
        args = self.approve("regrade", CHANGE)

        def mixed(method, path, params, reply):
            return Response(200, {}, {"ignored": TOKEN}) if method == "PATCH" else reply

        self.peer.fault = mixed
        result = self.call("regrade", **args)
        self.assertEqual(result["write_effect"], "unknown")
        self.assertEqual(len(self.peer.mutations), 1)
        self.assertNotIn(TOKEN, json.dumps(result))
        self.use(Peer())
        self.peer.seed()
        args = self.approve("regrade", CHANGE)
        self.peer.fault = (
            lambda m, p, q, r: Response(
                409,
                PRIMARY,
                {"code": "revision_conflict", "current_revision": 2, "expected_revision": 1, "private": TOKEN},
            )
            if m == "PATCH"
            else r
        )
        result = self.call("regrade", **args)
        self.assertEqual(result["code"], "revision_conflict")
        self.assertEqual(result["current_revision"], 2)
        self.assertEqual(result["write_effect"], "none")
        self.assertNotIn(TOKEN, json.dumps(result))

    def test_lost_create_grade_and_comment_are_read_only_recoveries(self):
        for op, data in [("add", ADD), ("regrade", CHANGE), ("comment", NOTE)]:
            self.use(Peer())
            if op != "add":
                self.peer.seed()
            args = self.approve(op, data, None if op == "add" else "RIDE-17")
            self.peer.lose = {"POST", "PATCH"}
            result = self.call(op, **args)
            self.assertEqual(result["write_effect"], "unknown", result)
            self.assertTrue(result["observed_match"])
            self.assertNotIn(TOKEN, json.dumps(result))
            recovered = self.call("recover", operation_id=args["operation_id"])
            self.assertEqual(recovered["write_effect"], "unknown", recovered)
            self.assertEqual(len(self.peer.mutations), 1)
            self.assertFalse(
                any(c[0] != "GET" for c in self.peer.calls[self.peer.calls.index(self.peer.mutations[0]) + 1 :])
            )

    def test_comment_confirmed_once_and_journal_refuses_replay(self):
        self.peer.seed()
        args = self.approve("comment", {"text": "<do not run>", "access": "INTERNAL"})
        result = self.call("comment", **args)
        self.assertEqual(result["write_effect"], "confirmed", result)
        self.assertEqual(self.peer.comments[uid(17)][0]["comment_html"], "<p>&lt;do not run&gt;</p>")
        self.assertEqual(self.call("comment", **args)["code"], "already_dispatched")
        self.assertEqual(len(self.peer.mutations), 1)

    def test_lost_note_resumes_only_authorized_missing_step(self):
        self.peer.seed()
        args = self.approve("status", STATUS)
        self.peer.lose.add("POST")
        result = self.call("status", **args)
        self.assertEqual(result["effects"], {"comment": "confirmed", "state": "none"})
        self.assertEqual(result["write_effect"], "partial")
        self.assertEqual(self.peer.calls[-1][0], "GET")
        self.assertEqual(set(self.peer.calls[-1][2]), {"external_id", "external_source"})
        token = result["resume_intent"]
        self.peer.grants[token] = {"operation": "resume", "mandate_ref": "request:2"}
        resume = {"operation_id": args["operation_id"], "mode": "write", "intent": token}
        result = self.call("resume", **resume)
        self.assertEqual(result["write_effect"], "confirmed", result)
        self.assertEqual(self.peer.mutations[1][3]["if_note_id"], uid(3000))
        self.assertFalse(self.call("resume", **resume)["ok"])
        self.assertEqual([c[0] for c in self.peer.mutations], ["POST", "PATCH"])

    def test_edited_note_or_lost_state_never_replayed(self):
        self.peer.seed()
        args = self.approve("status", STATUS)

        def edit(method, path, params, reply):
            if "external_id" in params:
                reply.data["comment_html"] = "edited"
            return reply

        self.peer.fault = edit
        result = self.call("status", **args)
        self.assertEqual(result["write_effect"], "unknown")
        self.assertEqual(len(self.peer.mutations), 1)
        self.use(Peer())
        self.peer.seed()
        args = self.approve("status", STATUS)
        self.peer.lose.add("PATCH")
        result = self.call("status", **args)
        self.assertEqual(result["write_effect"], "partial", result)
        self.assertEqual(result["effects"], {"comment": "confirmed", "state": "unknown"})
        self.assertNotIn("resume_intent", result)
        self.assertFalse(self.call("recover", operation_id=args["operation_id"])["ok"])
        self.assertEqual(len(self.peer.mutations), 2)

    def test_state_barriers_mapping_lifecycle_and_close(self):
        self.use(Peer("reef"))
        row = self.peer.seed()
        for destination in ("verify", uid(1001), "done"):
            self.assertFalse(
                self.call("status", ref="REEF-17", data={"destination": destination}, mode="dry-run")["ok"]
            )
        self.peer.states.append({**self.peer.states[1], "id": uid(1950)})
        self.assertEqual(self.call("status", ref="REEF-17", data=STATUS, mode="dry-run")["code"], "unmapped_state")
        self.peer.states.pop()
        args = self.approve("status", STATUS, "REEF-17")
        row["state_revision"] += 2
        self.assertEqual(self.call("status", **args)["code"], "intent_mismatch")
        verification = {"owner": "QA", "result": "passed", "evidence_refs": ["run:7"], "acceptance_ref": "qa:accept"}
        for invalid in [{"result": "failed"}, {"result": "pending"}, {"evidence_refs": []}]:
            refused = self.call("close", ref="REEF-17", mode="dry-run", data={"verification": verification | invalid})
            self.assertEqual(refused["code"], "verification_required")
            self.assertFalse(self.peer.mutations)
        args = self.approve("close", {"verification": verification}, "REEF-17")
        self.assertEqual(self.call("close", **args)["code"], "not_authorized")
        self.assertFalse(self.peer.mutations)
        self.peer.grants[args["intent"]].update(verified=True, accepted=True, verification=verification)
        self.assertEqual(self.call("close", **args)["write_effect"], "confirmed")
        self.assertFalse(self.call("status", ref="REEF-17", data=STATUS, mode="dry-run")["ok"])

    def test_disputed_grade_requires_explicit_review_and_return_to_same_band(self):
        row = self.peer.seed()
        row["atpp"].update(status="review_required", code=None, scope=None)
        row["band_history"] = [
            {"revision": 1, "before": "high", "after": "low"},
            {"revision": 1, "before": "low", "after": "high"},
        ]
        unconfirmed = self.call("regrade", ref="RIDE-17", mode="dry-run", data=CHANGE)
        self.assertEqual(unconfirmed["code"], "review_required")
        correct = {"atpp": {"evidence": "run:A", "confirm_review": True, "change_reason": "reviewed both edits"}}
        result = self.call("regrade", **self.approve("regrade", correct))
        self.assertEqual(result["item"]["assessment"]["revision"], 2)
        self.assertEqual(result["item"]["assessment"]["code"], "ATPP-04")

    def test_state_rejected_after_note_and_echo(self):
        row = self.peer.seed()
        echo = self.call("status", **self.approve("status", {"destination": "initial"}))
        self.assertEqual(echo["action"], "unchanged")
        self.assertEqual(row["state_revision"], 1)
        args = self.approve("status", STATUS)
        self.peer.fault = lambda m, p, q, r: Response(409, PRIMARY, {"code": "state_conflict"}) if m == "PATCH" else r
        result = self.call("status", **args)
        self.assertEqual(result["code"], "status_unconfirmed")
        self.assertEqual(result["cause"], "state_conflict")
        self.assertEqual(result["effects"], {"comment": "confirmed", "state": "none"})

    def test_hidden_conflict_and_lost_note_miss_disclose_nothing(self):
        args = self.approve("add", ADD, None)
        self.peer.fault = (
            lambda m, p, q, r: Response(
                409, PRIMARY, {"code": "key_conflict", "count": 3, "id": uid(99), "private": TOKEN}
            )
            if m == "POST"
            else r
        )
        result = self.call("add", **args)
        self.assertEqual(result["code"], "key_conflict")
        self.assertNotIn("count", result)
        self.assertNotIn(uid(99), json.dumps(result))
        self.use(Peer())
        self.peer.seed()
        args = self.approve("status", STATUS)
        self.peer.lose.add("POST")
        self.peer.fault = lambda m, p, q, r: Response(404, PRIMARY, {"code": "not_found"}) if "external_id" in q else r
        result = self.call("status", **args)
        self.assertEqual(result["write_effect"], "unknown")
        self.assertNotIn("resume_intent", result)
        self.assertNotIn("comment_id", result)
        self.assertEqual(len(self.peer.mutations), 1)

    def test_no_journal_or_note_permission_prevents_both_effects(self):
        self.peer.seed()
        args = self.approve("status", STATUS)
        self.binding = replace(self.binding, journal=None)
        self.assertEqual(self.call("status", **args)["code"], "journal_required")
        self.peer.detail["allowed_actions"].remove("transition_note")
        self.assertEqual(self.call("status", **args)["code"], "not_authorized")
        self.assertFalse(self.peer.mutations)

    @patch("studio_atpp.wire.time.sleep")
    def test_stale_readback_stops_without_replaying_patch(self, sleep):
        self.peer.seed()
        args = self.approve("regrade", CHANGE)

        def stale(method, path, params, reply):
            if method == "GET" and self.peer.mutations and path.endswith(uid(17) + "/"):
                reply.data["atpp"]["revision"] = 1
            return reply

        self.peer.fault = stale
        result = self.call("regrade", **args)
        self.assertEqual(result["write_effect"], "unknown")
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [0.25, 1.0])
        self.assertEqual(len(self.peer.mutations), 1)

    @patch("studio_atpp.wire.time.sleep")
    def test_only_bounded_gets_honor_retry_after_and_no_unmarked_discovery(self, sleep):
        self.peer.fault = lambda m, p, q, r: Response(503, {"Retry-After": "2"}, {})
        self.assertEqual(self.call("doctor")["code"], "read_unavailable")
        self.assertEqual(len(self.peer.calls), 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [2, 2])
        self.peer.fault = lambda m, p, q, r: replace(r, headers={})
        self.assertEqual(self.call("doctor")["code"], "unsupported_contract")
        self.assertFalse(self.peer.mutations)


class Command(Case):
    def test_private_pinned_profile_and_single_error_object(self):
        path = self.root / "ride.json"
        path.write_bytes((PROFILES / "ride.json").read_bytes())
        config = self.root / "config.json"
        binding = {
            "checkout": str(self.root),
            "profile": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "release": "1.1.0",
            "phase_file": str(self.root / "phase.json"),
        }
        host = {
            "instances": {
                "studio-test": {
                    "origin": self.peer.origin,
                    "actor": ACTOR,
                    "credential_env": "TEST_TOKEN",
                    "verified_personal": True,
                }
            },
            "bindings": {"ride": binding},
        }
        config.write_text(json.dumps(host))
        config.chmod(0o600)
        with patch.dict(
            os.environ, {"STUDIO_ATPP_CONFIG": str(config), "STUDIO_ATPP_CHECKOUT": str(self.root), "TEST_TOKEN": TOKEN}
        ):
            self.assertEqual(resolve(config, checkout=self.root).actor, ACTOR)
            for argv in [
                ["list", "--atpp-code", "ATPP-01", "--atpp-code", "ATPP-02"],
                ["show", "RIDE-17", "--binding", "other"],
                ["comment", "RIDE-17", "--dry-run", "--write"],
                ["list", "--unknown", TOKEN],
            ]:
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertNotEqual(main([*argv, "--format", "agent-v1"]), 0)
                self.assertFalse(json.loads(out.getvalue())["ok"])
                self.assertEqual(len(out.getvalue().splitlines()), 1)
                self.assertNotIn(TOKEN, out.getvalue() + err.getvalue())
            self.peer.seed()
            with patch("studio_atpp.cli.run", side_effect=lambda b, op, **kw: run(b, op, transport=self.peer, **kw)):
                for fmt in ("agent-v1", "legacy"):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        code = main(["show", "RIDE-17", "--format", fmt])
                    response = json.loads(out.getvalue())
                    self.assertEqual(code, 0, response)
                    if fmt == "legacy":
                        self.assertEqual(response["atpp"], "04")
                        self.assertEqual(response["item"], "RIDE-17")
                        self.assertEqual(response["state"], "Backlog")
                        self.assertEqual(response["comments"], [])
                        self.assertEqual(response["description"], "")
                    else:
                        self.assertTrue(response["ok"])
                        self.assertEqual(response["item"]["assessment"]["code"], "ATPP-04")
            path.write_text("{}")
            with self.assertRaises(Problem):
                resolve(config, checkout=self.root)
