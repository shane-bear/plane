# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Portable, dependency-free personal Plane client. Public entry points are run and portfolio."""

import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from .actions import Action
from .config import VERSION, Binding, Data, Problem, require, resolve
from .execution import execute, read
from .intent import MUTATIONS
from .reader import Reader, plain_text
from .wire import Transport, request

__version__ = VERSION
__all__ = ["Binding", "resolve", "run", "portfolio", "legacy_result"]
READS = {"overview", "doctor", "list", "show", "lookup", "search"}
WRITES = MUTATIONS | {"execute", "recover", "resume"}
COMMANDS = READS | WRITES | {"portfolio"}


def envelope(operation: str) -> Data:
    return {
        "schema": "agent-v1",
        "operation": operation if operation in COMMANDS else "unknown",
        "ok": True,
        "write_effect": "none",
        "warnings": [],
        "next_action": "report",
    }


def error(result: Data, problem: Problem) -> Data:
    code = problem.code
    if result.get("write_effect") == "partial":
        if code != "status_unconfirmed":
            result["cause"] = code
        code = "status_unconfirmed"
    elif result.get("write_effect") == "unknown":
        code = "write_unconfirmed"
    if code == "status_unconfirmed":
        next_action = "check_comment_and_state"
    elif code in ("scan_incomplete", "projection_incomplete"):
        next_action = "restart_scan"
    elif code.endswith("_conflict") or code in (
        "write_unconfirmed",
        "review_required",
        "intent_mismatch",
        "comparison_required",
    ):
        next_action = "reread_and_compare"
    else:
        next_action = "stop"
    result.update(ok=False, code=code, retryable=False, next_action=next_action, **problem.facts)
    return result


def _read(reader: Reader, operation: str, ref: str | None, options: Data) -> Data:
    result: Data = {}
    if operation == "list":
        require(ref is None and options.keys() <= {"managed", "all_states", "visible", "filters", "fields", "per_page"})
        rows, coverage = reader.listing(**options)
    elif operation == "search":
        require(options.keys() <= {"related", "wrapper", "discussions"})
        rows, coverage = reader.search(ref, **options)
    else:
        require(operation in ("show", "lookup") and options.keys() <= {"comments", "activities", "history", "visible"})
        visible = operation == "lookup" or options.get("visible", False)
        if operation == "lookup":
            row = reader.lookup(ref)
        else:
            # Keep presentation-only content out of mutation plans and history guards.
            row = reader.show(ref, visible=visible, include_description=True)
            result["description"] = row.pop("description")
        result["item"] = reader.present(row)
        for name in ("comments", "activities", "history"):
            if options.get(name):
                require(reader.policy and not reader.legacy, "unsupported_contract")
                stream = reader.stream(row, name, visible=visible)
                result[name] = {"complete": True, "snapshot": False, "rows": stream}
        if any(name in result for name in ("comments", "activities", "history")):
            reader.guard()
        return result
    result.update(
        items=[reader.present(r) for r in rows],
        complete=not options.get("wrapper", False),
        snapshot=False,
        coverage=coverage,
    )
    if not result["complete"]:
        error(result, Problem("scan_incomplete"))
    return result


def run(
    binding: Binding,
    operation: str,
    *,
    ref: str | None = None,
    data: Data | None = None,
    mode: str | None = None,
    operation_id: str | None = None,
    intent: str | None = None,
    legacy: bool = False,
    transport: Transport = request,
    **options: Any,
) -> Data:
    """One invocation, exactly one actor and target. Return an agent-v1 result even on protocol failure."""
    result = envelope(operation)
    reader = None
    action = None
    scanning = operation in ("list", "search") or any(options.get(k) for k in ("history", "activities", "comments"))
    try:
        require(operation in READS | WRITES)
        require(
            not legacy
            or operation in ("show", "lookup", "doctor")
            or (operation == "search" and options.get("wrapper"))
        )
        if operation in READS:
            require(mode is None and data is None and operation_id is None and intent is None)
        else:
            require(not options)
        # A broken continuation invalidates the entire candidate set. Never
        # splice pages, restart an in-flight mutation or multiply GET retries.
        for attempt in range(2):
            reader = Reader(binding, transport, legacy=legacy)
            if legacy:
                reader.warnings.add("legacy_read_only")
            if attempt:
                reader.warnings.add("scan_restarted")
            try:
                report = reader.discover()
                if operation == "doctor":
                    require(ref is None and not options)
                    result.update(report)
                elif operation == "overview":
                    require(ref and not options)
                    snapshot = read(reader, ref)
                    result.update(overview=snapshot, complete=snapshot["complete"])
                elif operation == "execute":
                    require(ref and data)
                    execute(reader, ref, data, mode, operation_id, intent, result)
                elif operation in WRITES:
                    action = Action(reader)
                    result.update(
                        action.run(operation, mode=mode, ref=ref, data=data, operation_id=operation_id, intent=intent)
                    )
                else:
                    result.update(_read(reader, operation, ref, options))
                break
            except Problem as failure:
                if (
                    attempt
                    or not scanning
                    or failure.code not in ("scan_incomplete", "invalid_cursor", "policy_conflict")
                ):
                    raise
    except (
        Problem,
        OSError,
        sqlite3.Error,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as exc:
        problem = exc if isinstance(exc, Problem) else Problem("invalid_input" if reader is None else "protocol_error")
        if action and action.effects:
            result.update(action.outcome())
        if scanning or (operation in ("add", "close") and action and not action.effects):
            result["complete"] = False
            if problem.code in (
                "policy_conflict",
                "invalid_cursor",
                "read_unavailable",
                "not_found",
                "http_error",
                "protocol_error",
            ):
                problem = Problem("scan_incomplete", cause=problem.code)
        error(result, problem)
    if reader:
        result["warnings"] = sorted(reader.warnings)
        if reader.target:
            result["target"] = reader.target
        if reader.policy:
            result.update(
                policy_revision=reader.policy,
                phase=reader.phase,
                priority_mode=reader.mode,
                rules_version=reader.contract.get("rules_version"),
            )
    return result


def legacy_result(result: Data) -> Data | list[Data]:
    """Explicit adapter for consumers expecting flat records with string-valued atpp."""

    def flat(row: Data) -> Data:
        grade = row["assessment"]
        code = grade.get("code")
        value = code.removeprefix("ATPP-") if code else "pending" if grade.get("status") == "pending" else None
        return {
            "item": row["identifier"],
            "title": row["name"],
            "state": row.get("state_name") or row.get("state"),
            "group": row.get("state_group"),
            "atpp": value,
            "kind": grade.get("subtype") or grade.get("kind"),
            "external_source": row.get("external_source"),
            "external_id": row.get("external_id"),
        }

    if not result["ok"]:
        # An incomplete search or discussion must never look like an empty set.
        return result
    if result["operation"] == "doctor" and "state_catalog" in result:
        return {
            "project": result["target"]["identifier"],
            "uuid": result["target"]["project_id"],
            "states": {k: v for k, v in result["states"].items() if v},
            "unmapped": sorted(k for k, v in result["states"].items() if not v),
            "available": result["state_catalog"],
        }
    if "items" in result:
        return [flat(row) for row in result["items"]]
    if "item" in result:
        item = flat(result["item"])
        if result["operation"] == "show" and "comments" in result:
            item["description"] = result["description"]
            item["comments"] = [
                {"id": c["id"], "created_at": c["created_at"], "text": plain_text(c["comment_html"])}
                for c in result["comments"]["rows"]
            ]
        return item
    return result


def portfolio(bindings: Iterable[Binding | Problem], *, transport: Transport = request) -> Data:
    """A collection of independent read windows, never a global score or a global count."""
    result = envelope("portfolio")
    projects = []
    for binding in bindings:
        started = datetime.now(UTC).isoformat()
        if isinstance(binding, Problem):
            project = error(envelope("list"), binding)
            project["complete"] = False
        else:
            project = run(binding, "list", all_states=True, visible=True, transport=transport)
        project["window"] = {"start": started, "end": datetime.now(UTC).isoformat()}
        project["outcome"] = "complete" if project["ok"] else "unknown"
        if project["ok"]:
            groups: Data = {}
            for item in project.pop("items"):
                assessment = item["assessment"]
                group = assessment.get("rules_version", assessment.get("status", assessment["source"]))
                groups.setdefault(group, []).append(item)
            project["groups"] = groups
        projects.append(project)
    result.update(projects=projects, snapshot=False, complete=bool(projects) and all(p["ok"] for p in projects))
    if not result["complete"]:
        error(result, Problem("scan_incomplete"))
    return result
