# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Parse once: query construction, page echoes and cursor scope use the same values."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from django.http import QueryDict

from plane.db.models import Issue, Project, StateGroup

from .core import fail, pair, require_capability
from .projection import HISTORY_FIELDS, ITEM_FIELDS, STATE_FIELDS, STREAM_FIELDS, timestamp


CODES = tuple(f"ATPP-{n:02d}" for n in range(1, 12))
NATIVE = {
    "atpp_code": CODES,
    "atpp_kind": ("bug", "task", "idea"),
    "atpp_status": ("rated", "needs_evidence", "pending", "unclassified", "review_required"),
    "atpp_scope": ("InPhase", "OutOfPhase", "Unfiltered", "Direct", "Task", "Undecidable"),
}
CHOICES = {"state_group": StateGroup.values, "priority": dict(Issue.PRIORITY_CHOICES)}
UUID_FILTERS = {"state", "label", "assignee"}
RELATIONS = {"assignees", "labels"}
PAGE_PARAMS = {"pagination", "cursor", "per_page", "order_by", "fields", "expand"}
ITEM_PARAMS = UUID_FILTERS | CHOICES.keys() | NATIVE.keys() | {"external_source", "updated_after", "lifecycle"}
CHRONOLOGICAL = "-created_at,-id"
OFFSET_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:[.,][0-9]{1,6})?)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9])?)"
)


@dataclass(frozen=True, slots=True)
class Selection:
    resource: str
    values: dict[str, Any]
    filters: dict[str, list[str]]
    stable: bool
    cursor: str | None


def validate_params(params: QueryDict, allowed: set[str]) -> None:
    for key, values in params.lists():
        if key not in allowed or len(values) != 1 or not values[0].strip():
            fail("invalid_query")


def _tokens(params: QueryDict, key: str) -> list[str]:
    tokens = {token.strip() for token in params[key].split(",")}
    if "" in tokens:
        fail("invalid_query", field=key)
    if key in UUID_FILTERS:
        try:
            ids = set()
            for token in tokens:
                value = UUID(token)
                if token.lower() not in {str(value), value.hex, value.urn, f"{{{value}}}"}:
                    raise ValueError
                ids.add(str(value))
            return sorted(ids)
        except ValueError:
            fail("invalid_query", field=key)
    allowed = NATIVE.get(key) or CHOICES.get(key)
    if allowed and not tokens.issubset(allowed):
        fail("invalid_query", field=key)
    return sorted(tokens)


def _timestamp(value: str) -> str:
    try:
        if not OFFSET_TIMESTAMP.fullmatch(value):
            raise ValueError
        return timestamp(datetime.fromisoformat(value).astimezone(UTC))
    except (ValueError, OverflowError):
        fail("invalid_query", field="updated_after")


def _projection(params: QueryDict, project: Project, resource: str, *, detail: bool) -> tuple[list, list]:
    expandable = set()
    if resource == "work-items":
        required = ITEM_FIELDS | ({"atpp"} if project.priority_mode == "atpp" else set())
        expandable = RELATIONS
        optional = {"created_by", "updated_at"} | expandable
        if detail:
            optional.add("description_html")
    elif resource == "states":
        required, optional = STATE_FIELDS, set()
    elif resource == "history":
        required, optional = HISTORY_FIELDS, set()
    elif resource == "comments":
        required = STREAM_FIELDS | {"comment_html", "access"}
        optional = {"binding", "external_source", "external_id"}
    else:
        required, optional = STREAM_FIELDS | {"verb", "field"}, {"old_value", "new_value"}
    fields = _tokens(params, "fields") if "fields" in params else []
    expand = _tokens(params, "expand") if "expand" in params else []
    if fields and (not required.issubset(fields) or set(fields) - required - optional):
        fail("projection_incomplete", field="fields")
    if set(expand) - expandable or (fields and set(expand) - set(fields)):
        fail("invalid_query", field="expand")
    return fields, expand


def parse(params: QueryDict, project: Project, resource: str, *, detail: bool = False) -> Selection:
    allowed = {"fields", "expand"} if detail else PAGE_PARAMS.copy()
    if resource != "states":
        allowed.add("population")
    if resource in {"comments", "activities", "history"}:
        allowed.add("lifecycle")
    if resource == "work-items" and not detail:
        allowed.update(ITEM_PARAMS)
    validate_params(params, allowed)
    fields, expand = _projection(params, project, resource, detail=detail)
    population = params.get("population", "regular")
    lifecycle = params.get("lifecycle", "all")
    if population not in ("regular", "visible") or lifecycle not in ("active", "all"):
        fail("invalid_query")
    if resource != "work-items" and lifecycle != "all":
        fail("invalid_query", field="lifecycle")
    if "pagination" in params and params["pagination"] != "stable":
        fail("invalid_query", field="pagination")
    stable = "pagination" in params or resource != "work-items"
    size = params.get("per_page", "100")
    if not re.fullmatch(r"[0-9]{1,4}", size) or not 1 <= int(size) <= 1000:
        fail("invalid_query", field="per_page")
    default_order = {"history": "-revision", "states": "id"}.get(resource, CHRONOLOGICAL)
    order = params.get("order_by", default_order)
    if default_order == CHRONOLOGICAL and order == "-created_at":
        order = CHRONOLOGICAL
    if order != default_order and not (not stable and order == "atpp_code"):
        fail("invalid_query", field="order_by")
    values = {
        "population": population,
        "lifecycle": lifecycle,
        "external_source": None,
        "fields": fields,
        "expand": expand,
        "order_by": order,
        "per_page": int(size),
    }
    if "external_source" in params:
        values["external_source"], _ = pair(params["external_source"], None)
    if "updated_after" in params:
        values["updated_after"] = _timestamp(params["updated_after"])
    for key in (UUID_FILTERS | CHOICES.keys()).intersection(params):
        values[key] = _tokens(params, key)
    filters = {key: _tokens(params, key) for key in NATIVE if key in params}
    if filters or order == "atpp_code":
        require_capability(project, "filter")
    return Selection(resource, values, filters, stable, params.get("cursor"))
