# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""No implicit approval: bind the grant to the exact guard, payload, target, actor and request key."""

from uuid import uuid4

from .config import Data, Problem, digest, fields, require, uuid
from .intent import authority, context
from .reader import Reader

DIMENSIONS = set("atpp state role hierarchy dependencies estimate approval holds resolution acceptance".split())


def read(reader: Reader, ref: str) -> Data:
    reader.need("read", "history")
    require(reader.execution, "unmapped_state")
    is_id = uuid(ref)
    number = None if is_id else reader.number(ref)
    row = reader.wire.get(reader.protected + ref + "/execution/")
    item = row.get("item", {})
    require(
        DIMENSIONS <= row.keys() and isinstance(row.get("complete"), bool) and isinstance(row.get("history"), list),
        "projection_incomplete",
    )
    require(
        item.get("project") == reader.profile["project_id"]
        and uuid(item.get("id"))
        and (item["id"] == ref if is_id else item.get("sequence_id") == number)
        and row["guard"]["item"] == item["id"],
        "target_mismatch",
    )
    require(
        row["guard"]["policy_revision"] == reader.policy
        and row["state"]["id"] == item["state"] == row["guard"]["state"]
        and item["state"] in reader.mapping.values(),
        "policy_conflict",
    )
    require(row["complete"] or row["dispatch"]["eligible"] is False, "projection_incomplete")
    return row


def execute(
    reader: Reader, ref: str, data: Data, mode: str, operation_id: str | None, intent: str | None, result: Data
) -> None:
    reader.need("read", "history", "create")
    require(reader.execution and reader.phase_match, "not_authorized")
    require("actions" not in reader.profile or "execute" in reader.profile["actions"], "not_authorized")
    require(mode in ("dry-run", "write"), "not_authorized")
    fields(data, {"action", "data", "guard"})
    if mode == "dry-run":
        require(intent is None and operation_id is None)
        operation_id = str(uuid4())
    require(uuid(operation_id))
    if not uuid(ref):
        reader.number(ref)
    payload = {**data, "request_id": operation_id}
    plan = {**context(reader), "operation": "execute", "ref": ref, "payload": payload}
    if mode == "dry-run":
        snapshot = read(reader, ref)
        require(data["guard"] == snapshot["guard"], "execution_conflict")
        require(data["action"] in snapshot["fields"])
        fields(data["data"], set(snapshot["fields"][data["action"]].split()))
        result.update(action="preview", operation_id=operation_id, intent=digest(plan), plan=plan)
        return
    require(intent == digest(plan), "intent_mismatch")
    authority(reader, "execute", intent, plan)
    reader.guard()
    result["operation_id"] = operation_id
    try:
        receipt = reader.wire.change("PATCH", reader.protected + ref + "/execution/", payload)
    except Problem as e:
        if e.code == "write_unconfirmed":
            result["write_effect"] = "unknown"
        raise
    result["write_effect"] = "unknown"
    after = read(reader, ref)
    require(
        receipt.get("request_id") == operation_id
        and receipt.get("item") == after["item"]["id"]
        and uuid(receipt.get("id"))
        and any(
            e.get("id") == receipt["id"]
            and e.get("request_id") == operation_id
            and e.get("by") == reader.binding.actor
            and e.get("action") == data["action"]
            and e.get("data") == data["data"]
            for e in after["history"]
        ),
        "write_unconfirmed",
    )
    result.update(write_effect="confirmed", receipt=receipt, overview=after, complete=after["complete"])
