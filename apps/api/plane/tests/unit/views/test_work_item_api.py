# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.core import signing
from django.db.models import Q
from drf_spectacular.utils import PolymorphicProxySerializer
from rest_framework.exceptions import ValidationError

from plane.api.serializers import IssueSerializer
from plane.api.views.issue import (
    IssueCommentListCreateAPIEndpoint,
    IssueListCreateAPIEndpoint,
    _filter_uuids,
    work_item_filters,
)
from plane.api.views.user import WorkspaceListEndpoint
from plane.api.work_item_cursor import PREFIX, SALT, StableWorkItemPageSerializer, _boundary
from plane.db.models import Issue, User, Workspace, WorkspaceMember

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("change", [{"id": 7}, {"id": "bad"}, {"time": None}, {"time": "2026-01-01T00:00:00"}])
def test_invalid_signed_position_is_a_field_error(change):
    payload = {"id": str(uuid4()), "time": "2026-01-01T00:00:00.123456+00:00", "scope": "test", **change}
    with pytest.raises(ValidationError) as exc:
        _boundary(PREFIX + signing.dumps(payload, salt=SALT), "test")
    assert "cursor" in exc.value.detail


def test_work_item_filters_intersect_csv_fields_and_source():
    states = [uuid4(), uuid4()]
    params = {"state": f"{states[0]}, {states[1]}", "state_group": "started, backlog", "external_source": "sync"}
    expected = Q(state_id__in=states) & Q(state__group__in=["started", "backlog"]) & Q(external_source="sync")
    assert work_item_filters(params) == expected


def test_priority_filter_accepts_all_model_choices():
    priorities = [value for value, _ in Issue.PRIORITY_CHOICES]
    assert work_item_filters({"priority": ", ".join(priorities)}) == Q(priority__in=priorities)


@pytest.mark.parametrize("key", ["assignee", "label", "priority"])
@pytest.mark.parametrize("invalid", ["", " ", "invalid", "{},", "{},invalid"])
def test_invalid_csv_filters_report_the_field(key, invalid):
    valid = "high" if key == "priority" else str(uuid4())
    with pytest.raises(ValidationError) as exc:
        work_item_filters({key: invalid.format(valid)})
    assert key in exc.value.detail


@pytest.mark.parametrize("key", ["assignee", "label"])
def test_uuid_filters_accept_standard_spellings_and_whitespace(key):
    first, second, third, fourth = uuid4(), uuid4(), uuid4(), uuid4()
    csv = f" {str(first).upper()}, {second.hex}, {third.urn}, {{{fourth}}} "
    assert _filter_uuids({key: csv}, key) == [first, second, third, fourth]


@pytest.mark.parametrize("key", ["assignee", "label"])
@pytest.mark.parametrize(
    "invalid",
    [
        "111111111111111_2222222222222222",
        "01111111-1111-1111-2222-222222222222-",
        "{01111111-1111-1111-2222-222222222222",
        "0111111111111111-2222222222222222",
    ],
)
def test_uuid_filters_reject_nonstandard_spellings(key, invalid):
    with pytest.raises(ValidationError) as exc:
        work_item_filters({key: f"{uuid4()}, {invalid}"})
    assert key in exc.value.detail


def test_work_item_schema_describes_page_and_exact_lookup():
    # Inspect the GET annotation even when the optional schema endpoint is disabled.
    view = IssueListCreateAPIEndpoint()
    view.request = SimpleNamespace()
    view.kwargs = {}
    schema = view.get.kwargs["schema"]()
    schema.view = view
    schema.method = "GET"
    response = schema.get_response_serializers()[200].response
    assert isinstance(response, PolymorphicProxySerializer)
    assert response.resource_type_field_name is None
    page, item, stable = response.serializers
    assert stable is StableWorkItemPageSerializer
    assert item is IssueSerializer
    assert isinstance(page.fields["results"].child, IssueSerializer)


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
