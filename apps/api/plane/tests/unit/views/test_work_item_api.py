# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.db.models import Q
from rest_framework.exceptions import ValidationError

from plane.api.views.issue import IssueCommentListCreateAPIEndpoint, work_item_filters
from plane.api.views.user import WorkspaceListEndpoint
from plane.db.models import Issue, User, Workspace, WorkspaceMember

pytestmark = pytest.mark.unit


def test_work_item_filters_intersect_csv_fields_and_source():
    states = [uuid4(), uuid4()]
    params = {"state": f"{states[0]}, {states[1]}", "state_group": "started, backlog", "external_source": "sync"}
    expected = Q(state_id__in=states) & Q(state__group__in=["started", "backlog"]) & Q(external_source="sync")
    assert work_item_filters(params) == expected


@pytest.mark.parametrize(
    "timestamp", ["2026-01-01T12:00:00.123Z", "2026-01-01T17:30:00.123+05:30", "2026-01-01T08:00:00.123-04:00"]
)
def test_updated_after_is_exclusive_and_offset_aware(timestamp):
    expected = datetime(2026, 1, 1, 12, 0, 0, 123000, tzinfo=UTC)
    assert work_item_filters({"updated_after": timestamp}) == Q(updated_at__gt=expected)


@pytest.mark.parametrize(
    "timestamp",
    [
        "2026-01-01T12:00:00+01:99",
        "2026-01-01T12:00:00-00:60",
        "2026-01-01X12:00:00Z",
        "2026-01-01T12:00:00+24:00",
        "2026-02-30T12:00:00Z",
        "2026-01-01T12:00:00",
    ],
)
def test_updated_after_rejects_invalid_boundaries(timestamp):
    with pytest.raises(ValidationError) as exc:
        work_item_filters({"updated_after": timestamp})
    assert "updated_after" in exc.value.detail


@pytest.mark.django_db
def test_scoped_workspace_discovery_requires_active_membership(api_token, workspace, create_user):
    other = Workspace.objects.create(name="Other", slug="other", owner=create_user)
    WorkspaceMember.objects.create(workspace=other, member=create_user, role=15)
    api_token.workspace = workspace
    api_token.save()
    request = SimpleNamespace(user=create_user, auth=api_token.token)
    view = WorkspaceListEndpoint()
    with patch.object(view, "paginate", side_effect=lambda **kwargs: list(kwargs["queryset"])):
        assert view.get(request) == [workspace]
        WorkspaceMember.objects.filter(workspace=workspace, member=create_user).update(is_active=False)
        assert view.get(request) == []


@pytest.mark.parametrize(
    "order, expected",
    [
        ("created_at", ("created_at", "id")),
        ("-updated_at", ("-updated_at", "-id")),
        ("unknown", ("-created_at", "-id")),
    ],
)
def test_comment_order_has_directional_tiebreaker(order, expected):
    view = IssueCommentListCreateAPIEndpoint()
    user = User(id=uuid4())
    view.request = SimpleNamespace(user=user, query_params={"order_by": order})
    view.kwargs = {"slug": "test", "project_id": uuid4(), "issue_id": uuid4()}
    with patch.object(Issue.objects, "get", return_value=Issue(created_by=user)):
        assert view.get_queryset().query.order_by == expected
