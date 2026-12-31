# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""At-most-once dispatch, followed by independent primary reads, including after a lost reply."""

from uuid import uuid4

from .config import Data, Problem, canonical, digest, require, text, uuid
from .grade import inputs
from .intent import authority, capabilities, context, preview, proposal
from .journal import Journal
from .reader import Reader, revision, take

PAIR = {"external_source", "external_id"}


def same_item(before: Data, current: Data) -> None:
    require(
        all(current[k] == before[k] for k in ("id", "project", "sequence_id", "external_source", "external_id")),
        "target_mismatch",
    )


class Action:
    def __init__(self, reader: Reader):
        self.reader = reader
        self.effects: Data = {}
        self.ack: Data = {}
        self.verified: Data = {}
        self.comment_id: str | None = None
        self.item_id: str | None = None
        self.observed: Data = {}
        self.plan: Data = {}

    def outcome(self) -> Data:
        result = {
            "operation_id": self.plan.get("operation_id"),
            "effects": self.effects,
            "acknowledged": self.ack,
            "verified": self.verified,
            **self.observed,
        }
        if self.comment_id and self.effects.get("comment") == "confirmed":
            result["comment_id"] = self.comment_id
        if (
            self.effects.get("comment") == "confirmed"
            and "state" in self.effects
            and self.effects["state"] != "confirmed"
            and not (self.ack.get("state") and self.verified.get("state"))
        ):
            result["write_effect"] = "partial"
        elif "unknown" in self.effects.values():
            result["write_effect"] = "unknown"
        elif "confirmed" in self.effects.values():
            result["write_effect"] = "confirmed"
        else:
            result["write_effect"] = "none"
        return result

    def run(
        self,
        operation: str,
        *,
        mode: str | None,
        ref: str | None,
        data: Data | None,
        operation_id: str | None,
        intent: str | None,
    ) -> Data:
        if operation in ("recover", "resume"):
            require(not data and not ref and uuid(operation_id))
            require(
                (operation == "recover" and mode is None and intent is None)
                or (operation == "resume" and mode == "write" and text(intent)),
                "not_authorized",
            )
            self.journal = Journal(self.reader.binding.journal, operation_id)
            return self.recover(intent)
        require(mode in ("dry-run", "write") and (mode == "write") == text(intent), "not_authorized")
        if mode == "dry-run":
            operation_id = operation_id or str(uuid4())
        require(uuid(operation_id))
        self.plan, existing = proposal(self.reader, operation, operation_id, ref, data)
        self.reader.guard()
        if existing:
            return {"action": "existing", "item": self.reader.present(existing)}
        if mode == "dry-run":
            return preview(self.reader, self.plan)
        require(digest(self.plan) == intent, "intent_mismatch")
        mandate = authority(self.reader, operation, intent, self.plan)
        self.journal = Journal(self.reader.binding.journal, operation_id)
        self.journal.reserve(self.plan, mandate)
        self.stage = "prepared"
        self.configure()
        if "note" in self.plan:
            self.dispatch("comment")
            self.reader.guard()
        return self.dispatch(self.step)

    def configure(self) -> None:
        self.operation = self.plan["operation"]
        self.payload = self.plan["payload"]
        self.before = self.plan.get("before")
        self.step = {"add": "create", "comment": "comment", "regrade": "assessment"}.get(self.operation, "state")
        self.effects[self.step] = "none"
        if "note" in self.plan:
            self.effects["comment"] = "none"
        self.path = self.reader.protected + (self.before["id"] + "/" if self.before else "")

    def advance(self, stage: str) -> None:
        self.journal.advance(self.stage, stage, comment_id=self.comment_id, item_id=self.item_id)
        self.stage = stage

    def dispatch(self, step: str) -> Data:
        payload = self.payload.copy()
        path = self.path
        method = "PATCH"
        if step == "comment":
            method = "POST"
            if "note" in self.plan:
                payload.update(self.plan["note"])
                path += "comments/"
            else:
                path = self.reader.collection + self.before["id"] + "/comments/"
        elif step == "create":
            method = "POST"
        elif step == "state" and "note" in self.plan:
            require(self.comment_id and self.effects["comment"] == "confirmed", "write_unconfirmed")
            payload["if_note_id"] = self.comment_id
        self.advance(step + "_sent")
        self.effects[step] = "unknown"
        self.ack[step] = self.verified[step] = False
        try:
            reply = self.reader.wire.change(method, path, payload)
        except Problem as error:
            if error.code != "write_unconfirmed":
                self.effects[step] = "none"
                self.advance(step + "_rejected")
                raise
        else:
            if step == "comment":
                require(uuid(reply.get("id")), "write_unconfirmed")
                self.comment_id = reply["id"]
                if "note" in self.plan:
                    self.check_comment(reply)
            else:
                acknowledged = self.reader.item(reply, detail=True)
                self.check_item(acknowledged)
                self.item_id = acknowledged["id"]
            self.ack[step] = True
            self.advance(step + "_ack")
        return self.verify(step)

    def check_item(self, item: Data) -> None:
        if self.before:
            same_item(self.before, item)
        if self.step == "state":
            expected = self.payload["if_state_revision"] + int(self.payload["if_state"] != self.payload["state"])
            require(
                item["state_revision"] == expected
                and item["state"] == self.payload["state"]
                and item["atpp"] == self.before["atpp"],
                "write_unconfirmed",
            )
            return
        if self.step == "create":
            require(
                all(item[k] == self.payload[k] for k in (*PAIR, "name", "state"))
                and item["state_revision"] == 1
                and item.get("created_by") == self.reader.binding.actor,
                "write_unconfirmed",
            )
            expected = 1
        else:
            require(
                item["state"] == self.before["state"] and item["state_revision"] == self.before["state_revision"],
                "write_unconfirmed",
            )
            changed = (
                inputs(self.before["atpp"]) != self.plan["facts"] or self.payload["atpp"].get("confirm_review") is True
            )
            expected = revision(self.before) + int(changed)
        require(
            revision(item) == expected and canonical(inputs(item["atpp"])) == canonical(self.plan["facts"]),
            "write_unconfirmed",
        )
        for k, value in self.plan["estimate"].items():
            require((item[k] if k == "priority" else item["atpp"][k]) == value, "write_unconfirmed")

    def read_item(self) -> Data:
        if self.step == "create":
            item = self.reader.lookup(self.payload["external_id"], behind=lambda row: revision(row) < 1)
            self.check_item(item)
            require(
                item == self.reader.show(self.reader.ref(item), behind=lambda row: revision(row) < 1),
                "write_unconfirmed",
            )
        else:

            def behind(row: Data) -> bool:
                if self.step == "state":
                    return row.get("state_revision", 0) < self.payload["if_state_revision"] + int(
                        self.payload["state"] != self.payload["if_state"]
                    )
                changed = (
                    inputs(self.before["atpp"]) != self.plan["facts"]
                    or self.payload["atpp"].get("confirm_review") is True
                )
                return revision(row) < revision(self.before) + int(changed)

            item = self.reader.show(self.before["id"], behind=behind)
            self.check_item(item)
        require(self.item_id is None or self.item_id == item["id"], "write_unconfirmed")
        if self.step == "assessment" and revision(item) != revision(self.before):
            event = self.reader.stream(item, "history")[0]
            require(
                event["actor"] == self.reader.binding.actor
                and event["reason"] == self.payload["atpp"]["change_reason"].strip()
                and event["evidence"] == self.payload["atpp"]["evidence"]
                and inputs(event["after"]) == inputs(item["atpp"])
                and event["after"].get("code") == item["atpp"]["code"],
                "write_unconfirmed",
            )
        self.reader.guard()
        return item

    def check_comment(self, comment: Data) -> None:
        expected = self.plan.get("note", self.payload)
        require(
            uuid(comment.get("id"))
            and self.comment_id in (None, comment["id"])
            and comment.get("issue") == self.before["id"]
            and comment.get("actor") == self.reader.binding.actor
            and all(comment.get(k) == v for k, v in expected.items()),
            "write_unconfirmed",
        )
        if "note" in self.plan:
            require(canonical(comment.get("binding")) == canonical(self.payload), "write_unconfirmed")

    def read_comment(self) -> None:
        if "note" in self.plan:
            comment = self.reader.wire.get(self.path + "comments/", take(self.plan["note"], PAIR))
        else:
            current = self.reader.show(self.before["id"])
            same_item(self.before, current)
            matches = [
                c
                for c in self.reader.stream(current, "comments", decision=True)
                if take(c, PAIR) == take(self.payload, PAIR)
            ]
            require(len(matches) == 1, "write_unconfirmed")
            comment = matches[0]
            self.reader.guard()
        self.check_comment(comment)
        self.comment_id = comment["id"]

    def verify(self, step: str) -> Data:
        if step == "comment":
            self.read_comment()
            item = self.before
        else:
            item = self.read_item()
        self.verified[step] = True
        if not self.ack.get(step):
            # A bound, reserved note is the one recoverable effect. Even a matching
            # state or event does not identify which request caused it.
            if step == "comment" and "note" in self.plan:
                self.effects[step] = "confirmed"
                self.advance("comment_verified")
                self.observed["resume_intent"] = self.resume_intent()
                raise Problem("status_unconfirmed")
            self.observed["observed_match"] = True
            raise Problem("write_unconfirmed")
        noop = (step == "state" and item["state"] == self.before["state"]) or (
            step == "assessment" and revision(item) == revision(self.before)
        )
        self.effects[step] = "none" if noop else "confirmed"
        self.advance(step + "_verified")
        return {
            "action": "unchanged" if noop else "created" if step in ("create", "comment") else "updated",
            "item": self.reader.present(item),
            **self.outcome(),
        }

    def resume_intent(self) -> str:
        return digest({"resume": digest(self.plan), "comment_id": self.comment_id})

    def recover(self, intent: str | None) -> Data:
        self.plan, self.stage, self.comment_id, self.item_id = self.journal.read()
        require(all(self.plan.get(k) == v for k, v in context(self.reader).items()), "target_mismatch")
        self.configure()
        capabilities(self.reader, self.operation, note="note" in self.plan)
        step, _, stage = self.stage.partition("_")
        require(step in (self.step, "comment") and stage in ("sent", "ack", "verified", "rejected"), "not_dispatched")
        if intent:
            require(
                self.stage == "comment_verified" and "note" in self.plan and self.resume_intent() == intent,
                "not_authorized",
            )
        if stage != "rejected":
            self.effects[step] = "unknown"
        if "note" in self.plan and (step == "state" or stage == "verified"):
            self.effects["comment"] = "unknown"
            self.read_comment()
            self.effects["comment"] = "confirmed"
            self.verified["comment"] = True
            if step == "comment":
                if intent is None:
                    self.observed["resume_intent"] = self.resume_intent()
                    raise Problem("status_unconfirmed")
                require(self.reader.show(self.before["id"]) == self.before, "state_conflict")
                if self.operation == "close":
                    rows = self.reader.stream(self.before, "comments", decision=True)
                    require(
                        digest([c for c in rows if c["id"] != self.comment_id]) == self.plan["discussion_digest"],
                        "intent_mismatch",
                    )
                self.reader.guard()
                authority(self.reader, "resume", intent, self.plan)
                return self.dispatch("state")
        require(stage != "rejected", "write_rejected")
        self.ack[step] = stage in ("ack", "verified")
        result = self.verify(step)
        if step == "comment" and "note" in self.plan:
            self.observed["resume_intent"] = self.resume_intent()
            raise Problem("status_unconfirmed")
        return result
