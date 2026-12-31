# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The unversioned API must neither bypass contract guards nor disclose a hidden key owner."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

import pytest
from django.db import connections
from django.utils import timezone
from rest_framework.test import APIClient

from plane.db.models import (
    APIToken,
    Issue,
    IssueActivity,
    IssueAssessment,
    IssueComment,
    Project,
    ProjectMember,
    State,
    WorkspaceMember,
)
from plane.tests.factories import UserFactory

pytestmark = [pytest.mark.contract, pytest.mark.django_db, pytest.mark.usefixtures("mock_celery", "mock_redis")]
PRIMARY = {"HTTP_PLANE_READ": "atpp-v1-primary"}
KEY = {"external_source": " tracker ", "external_id": 0}


@pytest.fixture
def project(workspace, create_user):
    project = Project.objects.create(workspace=workspace, name="Compatibility", identifier="LEG", priority_mode="atpp")
    ProjectMember.objects.create(project=project, member=create_user, role=15)
    State.objects.create(project=project, name="Queue", group="backlog", default=True)
    return project


@pytest.fixture
def url(project):
    return f"/api/v1/workspaces/{project.workspace.slug}/projects/{project.pk}/work-items/"


def _conflict(response):
    assert response.status_code == 409, response.data
    assert response.json() == {"code": "key_conflict"}


def test_unmarked_filters_cannot_return_an_unfiltered_page(api_key_client, project, url):
    issue = Issue.objects.create(project=project, name="Legacy item")
    for params in (
        {"atpp_code": "ATPP-01"},
        {"atpp_status": "rated"},
        {"population": "visible"},
        {"lifecycle": "active"},
        {"order_by": "atpp_code"},
        {**KEY, "external_id": ["0", "0"]},
        {**KEY, "cursor": "ignored"},
    ):
        assert api_key_client.get(url, params).status_code == 400
    plain = api_key_client.get(url, {"pagination": "stable", "fields": "id"})
    assert "Plane-Read" not in plain
    assert plain.json() == {
        "pagination": "stable",
        "count": 1,
        "results": [{"id": str(issue.pk)}],
        "next_cursor": None,
        "next_page_results": False,
    }


@pytest.mark.parametrize("hidden", ["draft", "deleted", "duplicate"])
def test_legacy_visibility_and_reservations(api_key_client, project, url, hidden):
    owner = Issue(project=project, name="Reserved", is_draft=hidden == "draft")
    owner.save(created_by_id=UserFactory().pk)
    other = Issue.objects.create(project=project, name="Other", external_source="tracker", external_id="1")
    historic = {"external_source": "\ttracker\u2003", "external_id": "0 "}
    Issue._base_manager.filter(pk=owner.pk).update(**historic)
    if hidden == "deleted":
        Issue._base_manager.filter(pk=owner.pk).update(deleted_at=timezone.now())
    elif hidden == "duplicate":
        copy = Issue.objects.create(project=project, name="Copy")
        Issue._base_manager.filter(pk=copy.pk).update(external_source="tracker", external_id="0")
        # An echo by UUID is not a new claim, even before the old duplicate is resolved.
        echo = api_key_client.patch(f"{url}{copy.pk}/", {**KEY, "name": "Renamed"}, format="json")
        assert echo.status_code == 200, echo.data
        assert echo.json()["name"] == "Renamed"
    lookup = api_key_client.get(url, KEY)
    if hidden == "duplicate":
        _conflict(lookup)
    else:
        assert lookup.status_code == 404
        assert lookup.json() == api_key_client.get(url, {**KEY, "external_id": "unknown"}).json()
    _conflict(api_key_client.post(url, {**KEY, "name": "Not created"}, format="json"))
    _conflict(api_key_client.patch(f"{url}{other.pk}/", {"external_id": 0}, format="json"))
    other.refresh_from_db()
    assert other.external_id == "1"
    assert not Issue.objects.filter(project=project, name="Not created").exists()


def test_legacy_edits_keep_the_grade_and_rollback_conflicting_changes(api_key_client, project, url):
    body = {**KEY, "name": "Original", "priority": "high"}
    created = api_key_client.post(url, body, format="json")
    assert created.status_code == 201, created.data
    issue = Issue.objects.get(project=project)
    path = f"{url}{issue.pk}/"
    assert api_key_client.get(path, **PRIMARY).json()["atpp"] is None
    assert api_key_client.get(url, KEY).json()["id"] == str(issue.pk)
    duplicate = api_key_client.post(url, body, format="json")
    assert duplicate.status_code == 409 and duplicate.json()["id"] == str(issue.pk)
    grade = IssueAssessment.objects.create(
        issue=issue, inputs={"severity": "S1", "probability": "P2"}, code="ATPP-04", kind="bug", status="rated"
    )
    echo = {"name": "New title", "priority": "high", "state": str(issue.state_id)}
    assert api_key_client.patch(path, echo, format="json").status_code == 200
    other = State.objects.create(project=project, name="Later", group="started")
    for change, expected in (
        ({"priority": "low"}, 409),
        ({"state": str(other.pk)}, 409),
        ({"if_state_revision": 1}, 400),
        ({"atpp": {"revision": 1}}, 400),
    ):
        rejected = api_key_client.patch(path, {**change, "name": "Rejected"}, format="json")
        assert rejected.status_code == expected, rejected.data
    issue.refresh_from_db()
    grade.refresh_from_db()
    assert (issue.name, issue.priority, issue.state_revision) == ("New title", "high", 1)
    assert (grade.code, grade.revision, grade.review_required) == ("ATPP-04", 1, False)


def test_unguarded_delete_does_not_detach_another_authors_child(api_key_client, create_user, project, url):
    parent = Issue(project=project, name="Parent")
    parent.save(created_by_id=create_user.pk)
    child = Issue(project=project, name="Child", parent=parent)
    child.save(created_by_id=UserFactory().pk)
    with patch("plane.api.views.issue.issue_activity.delay") as activity:
        response = api_key_client.delete(f"{url}{parent.pk}/")
    assert response.status_code == 409, response.data
    activity.assert_not_called()
    assert Issue.objects.filter(pk=parent.pk).exists()
    child.refresh_from_db()
    assert child.parent_id == parent.pk


def test_comment_normalization_reservations_and_prefix(api_key_client, project, url):
    issue = Issue.objects.create(project=project, name="Parent")
    comments = f"{url}{issue.pk}/comments/"
    body = {**KEY, "comment_html": "<p>Evidence</p>"}
    first = api_key_client.post(comments, body, format="json")
    assert first.status_code == 201, first.data
    owner = first.json()["id"]
    second = api_key_client.post(comments, {**body, "external_id": "other"}, format="json")
    detail = f"{comments}{second.json()['id']}/"
    IssueComment._base_manager.filter(pk=owner).update(external_source="tracker\n", external_id="\t0")
    for attempt in (
        api_key_client.post(comments, body, format="json"),
        api_key_client.patch(detail, {"external_id": 0}, format="json"),
    ):
        assert attempt.status_code == 409 and attempt.json()["id"] == owner
    reserved = {**body, "external_id": "  atpp-note:v1:00000000-0000-4000-8000-000000000001 "}
    assert api_key_client.post(comments, reserved, format="json").status_code == 409
    assert api_key_client.patch(detail, reserved, format="json").status_code == 409
    IssueComment._base_manager.filter(pk=owner).update(deleted_at=timezone.now())
    _conflict(api_key_client.post(comments, body, format="json"))
    _conflict(api_key_client.patch(detail, {"external_id": 0}, format="json"))
    assert IssueComment.objects.get(issue=issue).external_id == "other"


def test_guest_cannot_recover_internal_comment_by_id_or_conflict(api_key_client, create_user, project, url):
    guest = UserFactory()
    WorkspaceMember.objects.create(workspace=project.workspace, member=guest, role=5)
    ProjectMember.objects.create(project=project, member=guest, role=5)
    token = APIToken.objects.create(user=guest, label="Guest")
    issue = Issue(project=project, name="Guest report")
    issue.save(created_by_id=guest.pk)
    row = IssueComment.objects.create(project=project, issue=issue, actor=create_user, access="INTERNAL", **KEY)
    activity = IssueActivity.objects.create(project=project, issue=issue, actor=create_user, field="state")
    path = f"{url}{issue.pk}/"
    for resource, child in (("comments", row), ("activities", activity)):
        stream = f"{path}{resource}/"
        response = api_key_client.get(f"{stream}{child.pk}/", **PRIMARY)
        assert response["Plane-Read"] == "atpp-v1-primary"
        assert response.json() == api_key_client.get(stream, **PRIMARY).json()["results"][0]
    api_key_client.credentials(HTTP_X_API_KEY=token.token)
    assert api_key_client.get(f"{path}comments/{row.pk}/", **PRIMARY).status_code == 404
    _conflict(api_key_client.post(f"{path}comments/", {**KEY, "comment_html": "<p>New</p>"}, format="json"))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("resource", ["issues", "comments"])
def test_concurrent_legacy_post_and_rekey_have_one_owner(project, api_token, url, resource):
    model = Issue
    binding = {"project": project}
    content = {"name": "New"}
    if resource == "comments":
        issue = Issue.objects.create(project=project, name="Parent")
        model = IssueComment
        binding.update(issue=issue, actor=api_token.user)
        content = {"comment_html": "<p>New</p>"}
        url += f"{issue.pk}/comments/"
    target = model.objects.create(**binding, **content, external_id="0", external_source="before")
    barrier = Barrier(2, timeout=10)

    def send(method):
        try:
            client = APIClient()
            client.credentials(HTTP_X_API_KEY=api_token.token)
            barrier.wait()
            if method == "post":
                return client.post(url, {**content, **KEY}, format="json").status_code
            path = url.replace("/work-items/", "/issues/") + f"{target.pk}/"
            return client.patch(path, {"external_source": "tracker"}, format="json").status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(send, ("post", "patch")))
    assert results in ([201, 409], [409, 200])
    assert model.objects.filter(project=project, external_source="tracker", external_id="0").count() == 1
