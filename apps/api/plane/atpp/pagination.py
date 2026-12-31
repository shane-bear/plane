# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Signed primary-read keysets. Deliberately disjoint from legacy sc1 cursors."""

import hashlib
import json
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from django.core import signing
from django.db.models import Q, QuerySet
from rest_framework import serializers
from rest_framework.request import Request
from rest_framework.response import Response

from plane.api.work_item_cursor import StableWorkItemPageSerializer
from plane.db.models import Project

from .core import fail
from .projection import timestamp
from .read_selection import Selection

PREFIX = "ap1."
SALT = "plane.atpp.primary.v1"


class PrimaryPageSerializer(StableWorkItemPageSerializer):
    policy_revision = serializers.IntegerField(min_value=1)
    selection = serializers.DictField()
    applied_atpp_filters = serializers.DictField(child=serializers.ListField(child=serializers.CharField()))


class HistoryPageSerializer(PrimaryPageSerializer):
    head_revision = serializers.IntegerField(min_value=0)


def _scope(request: Request, project: Project, query: Selection, parent: UUID | None, head: int | None) -> str:
    context = [
        query.resource,
        str(project.workspace_id),
        project.workspace.slug,
        str(project.id),
        str(request.user.pk),
        str(parent) if parent else None,
        project.priority_mode,
        project.policy_revision,
        query.stable,
        query.values,
        query.filters,
        head,
    ]
    return hashlib.sha256(json.dumps(context, sort_keys=True).encode()).hexdigest()


def _position(query: Selection, scope: str) -> list:
    token = query.cursor
    try:
        if not token.startswith(PREFIX):
            raise ValueError
        payload = signing.loads(token[len(PREFIX) :], salt=SALT)
        if payload["scope"] != scope:
            raise ValueError
        return payload["position"]
    except (signing.BadSignature, ValueError, KeyError, TypeError):
        fail("invalid_cursor")


def _advance(queryset: QuerySet, order: str, position: list) -> QuerySet:
    if order == "id":
        return queryset.filter(id__gt=UUID(position[0]))
    if order == "-revision":
        return queryset.filter(revision__lt=position[0])
    value, identifier = position
    pk = UUID(identifier)
    if order == "atpp_code":
        return queryset.filter(Q(schedule_key__gt=value) | Q(schedule_key=value, id__gt=pk))
    created = datetime.fromisoformat(value)
    return queryset.filter(Q(created_at__lt=created) | Q(created_at=created, id__lt=pk))


def _bookmark(order: str, row: Any, scope: str) -> str:
    if order == "id":
        position = [str(row.id)]
    elif order == "-revision":
        position = [row.revision]
    elif order == "atpp_code":
        position = [row.schedule_key, str(row.id)]
    else:
        position = [timestamp(row.created_at), str(row.id)]
    return PREFIX + signing.dumps({"scope": scope, "position": position}, salt=SALT)


def page(
    request: Request,
    project: Project,
    query: Selection,
    queryset: QuerySet,
    serialize: Callable[[Any], dict[str, Any]],
    *,
    parent: UUID | None = None,
    head: int | None = None,
) -> Response:
    limit = query.values["per_page"]
    order = query.values["order_by"]
    scope = _scope(request, project, query, parent, head)
    extra = {} if query.stable else {"total_count": queryset.count()}
    expected = head
    if query.cursor:
        position = _position(query, scope)
        queryset = _advance(queryset, order, position)
        if head is not None:
            expected = position[0] - 1
    ordering = ("schedule_key", "id") if order == "atpp_code" else order.split(",")
    rows = list(queryset.order_by(*ordering)[: limit + 1])
    if head is not None:
        extra["head_revision"] = head
        if len(rows) != min(limit + 1, expected) or any(row.revision != expected - i for i, row in enumerate(rows)):
            fail("scan_incomplete", 409)
    cursor = None
    if len(rows) > limit:
        rows.pop()
        cursor = _bookmark(order, rows[-1], scope)
    results = [serialize(row) for row in rows]
    if fields := query.values["fields"]:
        results = [{key: row[key] for key in fields if key in row} for row in results]
    return Response(
        {
            "pagination": "stable" if query.stable else "keyset",
            "policy_revision": project.policy_revision,
            "selection": query.values,
            "applied_atpp_filters": query.filters,
            "results": results,
            "count": len(results),
            "next_cursor": cursor,
            "next_page_results": cursor is not None,
            **extra,
        }
    )
