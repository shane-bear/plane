# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Forward-only work item scans. A position is never a grant of access."""

import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID

from django.core import signing
from django.db.models import Q
from rest_framework import serializers
from rest_framework.exceptions import ValidationError


class StableWorkItemPageSerializer(serializers.Serializer):
    pagination = serializers.ChoiceField(choices=["stable"])
    # Both fields and expand are caller-defined. Even the id can be projected out.
    results = serializers.ListField(child=serializers.DictField())
    count = serializers.IntegerField(min_value=0)
    next_page_results = serializers.BooleanField()
    next_cursor = serializers.CharField(allow_null=True)


PREFIX = "sc1."
SALT = "plane.api.work-items.stable.v1"


def stable_requested(params):
    if "pagination" not in params:
        if any(value.startswith(PREFIX) for value in params.getlist("cursor")):
            raise ValidationError({"cursor": "Stable cursors require pagination=stable."})
        return False
    for key, values in params.lists():
        if len(values) != 1:
            raise ValidationError({key: "Specify this parameter only once."})
    if params["pagination"] != "stable":
        raise ValidationError({"pagination": "Use stable or omit pagination."})
    if "external_id" in params:
        raise ValidationError({"external_id": "Stable pagination is only available for lists."})
    if params.get("order_by", "-created_at") != "-created_at":
        raise ValidationError({"order_by": "Stable pagination requires -created_at."})
    return True


def _scope(slug, project_id, params, limit):
    # The two route aliases share a resource. Bind every filter/projection, including
    # future ones, without embedding their values or credentials in the bookmark.
    query = {k: v for k, v in params.items() if k not in ("cursor", "pagination", "order_by", "per_page")}
    scope = ["work-items", slug, str(project_id), "-created_at,-id", limit, query]
    return hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()


def _boundary(cursor, scope):
    try:
        if not cursor.startswith(PREFIX):
            raise ValueError
        data = signing.loads(cursor[len(PREFIX) :], salt=SALT)
        if not isinstance(data, dict) or data.get("scope") != scope:
            raise ValueError
        timestamp, pk = data["time"], data["id"]
        if not isinstance(timestamp, str) or not isinstance(pk, str):
            raise ValueError
        created = datetime.fromisoformat(timestamp)
        if created.tzinfo != UTC or created.isoformat(timespec="microseconds") != timestamp:
            raise ValueError
        return created, UUID(pk)
    except (signing.BadSignature, ValueError, KeyError, OverflowError):
        raise ValidationError({"cursor": ["Invalid cursor for this query."]}) from None


def stable_page(queryset, slug, project_id, params, limit, serialize):
    """Call only after applying visibility and list filters to the queryset."""
    scope = _scope(slug, project_id, params, limit)
    if "cursor" in params:
        created, pk = _boundary(params["cursor"], scope)
        queryset = queryset.filter(Q(created_at__lt=created) | Q(created_at=created, id__lt=pk))

    rows = list(queryset.order_by("-created_at", "-id")[: limit + 1])
    cursor = None
    if len(rows) > limit:
        rows.pop()  # The extra row belongs to the next page, not to the bookmark.
        last = rows[-1]
        cursor = PREFIX + signing.dumps(
            {
                "time": last.created_at.astimezone(UTC).isoformat(timespec="microseconds"),
                "id": str(last.pk),
                "scope": scope,
            },
            salt=SALT,
        )
    return {
        "pagination": "stable",
        "results": serialize(rows),
        "count": len(rows),
        "next_page_results": cursor is not None,
        "next_cursor": cursor,
    }
