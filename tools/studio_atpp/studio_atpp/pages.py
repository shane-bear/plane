# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Forward-only traversals. Never expose a prefix of a failed traversal as a complete result."""

from collections.abc import Callable
from datetime import datetime
from typing import Any

from .config import Data, Problem, canonical, positive, require, text, uuid
from .grade import FILTERS
from .wire import Wire

ITEM = {
    "id",
    "project",
    "sequence_id",
    "name",
    "created_at",
    "state",
    "state_group",
    "state_revision",
    "is_draft",
    "archived_at",
    "external_source",
    "external_id",
    "priority",
    "policy_revision",
}
TERMINAL = ("completed", "cancelled")


def csv(value: str) -> list[str]:
    require(text(value))
    parts = sorted({token.strip() for token in value.split(",")})
    require(parts[0] != "")
    return parts


def parse_filters(filters: Data) -> Data:
    require(isinstance(filters, dict) and filters.keys() <= FILTERS.keys(), "invalid_filter")
    parsed = {name: csv(value) for name, value in filters.items()}
    for name, tokens in parsed.items():
        require(set(tokens) <= FILTERS[name], "invalid_filter", field=name)
    return parsed


def timestamp(value: Any) -> datetime:
    require(text(value), "projection_incomplete")
    try:
        result = datetime.fromisoformat(value)
    except ValueError:
        raise Problem("projection_incomplete") from None
    require(result.tzinfo is not None, "projection_incomplete")
    return result


def scan(
    wire: Wire,
    path: str,
    policy: int,
    check: Callable[[Data], None],
    *,
    order: str = "-created_at,-id",
    population: str = "regular",
    lifecycle: str = "all",
    source: str | None = None,
    filters: Data | None = None,
    fields: list[str] | None = None,
    per_page: int = 100,
    head: int | None = None,
    recheck: bool = False,
) -> list[Data]:
    require(positive(per_page) and per_page <= 100)
    filters = filters or {}
    query: Data = {"pagination": "stable", "per_page": per_page}
    selection = {
        "population": population,
        "lifecycle": lifecycle,
        "external_source": source,
        "fields": fields or [],
        "expand": [],
        "order_by": order,
        "per_page": per_page,
    }
    if population != "regular" or lifecycle != "all":
        query.update(population=population, lifecycle=lifecycle)
    if source:
        query["external_source"] = source
    if fields:
        query["fields"] = ",".join(fields)
    query.update({k: ",".join(v) for k, v in filters.items()})
    result: list[Data] = []
    ids: set[str] = set()
    cursors: set[str] = set()
    last = None
    first = None
    while True:
        page = wire.get(path, query)
        rows = page.get("results")
        require(
            page.get("pagination") == "stable"
            and isinstance(rows, list)
            and type(page.get("count")) is int
            and page["count"] == len(rows) <= per_page
            and positive(page.get("policy_revision"))
            and page["policy_revision"] == policy
            and page.get("applied_atpp_filters") == filters
            and canonical(page.get("selection")) == canonical(selection),
            "scan_incomplete",
        )
        if first is None and recheck:
            first = rows
        if fields:
            require(all(isinstance(row, dict) and set(fields) <= row.keys() for row in rows), "projection_incomplete")
        if head is not None:
            require(type(page.get("head_revision")) is int and page["head_revision"] == head, "scan_incomplete")
        for row in rows:
            require(isinstance(row, dict) and uuid(row.get("id")) and row["id"] not in ids, "scan_incomplete")
            ids.add(row["id"])
            check(row)
            if order == "id":
                current = row["id"]
                require(last is None or current > last, "scan_incomplete")
            elif head is not None:
                current = row.get("revision")
                require(positive(current) and current == head - len(result), "scan_incomplete")
            else:
                current = (timestamp(row.get("created_at")), row["id"])
                require(last is None or current < last, "scan_incomplete")
            last = current
            result.append(row)
        require("next_cursor" in page and type(page.get("next_page_results")) is bool, "scan_incomplete")
        cursor = page["next_cursor"]
        if not page["next_page_results"]:
            require(cursor is None, "scan_incomplete")
            break
        require(len(rows) == per_page and text(cursor) and cursor not in cursors, "scan_incomplete")
        cursors.add(cursor)
        query["cursor"] = cursor
    if head is not None:
        require(len(result) == head, "scan_incomplete")
    if recheck:
        query.pop("cursor", None)
        again = wire.get(path, query)
        require(
            again.get("results") == first
            and positive(again.get("policy_revision"))
            and again["policy_revision"] == policy
            and again.get("applied_atpp_filters") == filters
            and canonical(again.get("selection")) == canonical(selection)
            and again.get("pagination") == "stable"
            and type(again.get("count")) is int
            and again["count"] == len(first)
            and again.get("next_page_results") is bool(cursors)
            and "next_cursor" in again
            and (text(again["next_cursor"]) if cursors else again["next_cursor"] is None),
            "scan_incomplete",
        )
    return result
