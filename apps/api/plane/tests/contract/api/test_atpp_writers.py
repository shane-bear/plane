# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Cross-check guards used outside the native API, including old writers."""

import pytest
from django.utils import timezone
from rest_framework.exceptions import APIException

from plane.atpp.core import PRIMARY, trusted_write
from plane.bgtasks.deletion_task import hard_delete, soft_delete_related_objects
from plane.db.models import (
    AssessmentEvent,
    BandEvent,
    DraftIssue,
    Issue,
    IssueAssessment,
    IssueComment,
    IssueSequence,
    PolicyEvent,
    Project,
    ProjectMember,
    State,
    WorkspaceMember,
)

pytestmark = [pytest.mark.contract, pytest.mark.django_db, pytest.mark.usefixtures("mock_celery", "mock_redis")]


@pytest.fixture
def native(workspace, create_user):
    project = Project.objects.create(workspace=workspace, name="Writes", identifier="WR", priority_mode="atpp")
    ProjectMember.objects.create(project=project, member=create_user, role=20)
    State.objects.create(project=project, name="Initial", default=True)
    project.refresh_from_db()
    return project


def test_bulk_import_reserves_numbers_before_the_next_ordinary_create(native):
    first = Issue.objects.create(project=native, name="First")
    rows = [Issue(project=native, name=str(i), sequence_id=1, external_source=" feed ", external_id=i) for i in (0, 1)]
    created = Issue.objects.bulk_create(rows, batch_size=1)
    last = Issue.objects.create(project=native, name="Last", parent=first)
    assert [row.sequence_id for row in (first, *created, last)] == [1, 2, 3, 4]
    assert list(
        IssueSequence.objects.filter(project=native).order_by("sequence").values_list("sequence", flat=True)
    ) == [1, 2, 3, 4]
    assert [(r.external_source, r.external_id) for r in created] == [("feed", "0"), ("feed", "1")]
    assert all(r.state_id == first.state_id and r.workspace_id == native.workspace_id for r in created)
    assert not IssueAssessment.objects.exists()
    with pytest.raises(APIException) as refused:
        Issue.objects.bulk_create(
            [Issue(project=native, name="Not written", external_source="feed", external_id=k) for k in ("9", " 9 ")]
        )
    assert refused.value.status_code == 409
    assert Issue.objects.count() == IssueSequence.objects.count() == 4
    assert not Issue.objects.exclude(state_revision=1).exists()


def test_legacy_draft_and_lifecycle_guards(native, create_user, session_client):
    base = f"/api/workspaces/{native.workspace.slug}/"
    path = base + f"projects/{native.id}/issues/"
    draft = DraftIssue(project=native, workspace=native.workspace, name="Author draft")
    draft.save(created_by_id=create_user.pk)
    publish = base + f"draft-to-issue/{draft.id}/"
    bad = session_client.post(publish, {"name": "Draft", "atpp": {"code": "ATPP-01"}}, format="json")
    assert bad.status_code == 400 and DraftIssue.objects.filter(pk=draft.pk).exists()
    response = session_client.post(publish, {"name": "Published"}, format="json")
    assert response.status_code == 201, response.content
    parent = Issue.objects.get(project=native)
    assert parent.state_revision == 1 and not parent.is_draft and not hasattr(parent, "assessment")
    # Older issue-based drafts have an existing revision and must not be promoted by a bulk job.
    existing = Issue.objects.create(name="Existing draft", project=native, is_draft=True)
    for change in ({"is_draft": False}, {"deleted_at": timezone.now()}):
        with pytest.raises(APIException) as rejected:
            Issue.objects.filter(pk=existing.pk).update(**change)
        assert rejected.value.status_code == 409
    existing.refresh_from_db()
    assert existing.is_draft and existing.deleted_at is None and existing.state_revision == 1
    data = {"name": "Child", "parent_id": str(parent.id)}
    bad = session_client.post(path, {**data, "state_revision": 99}, format="json")
    assert bad.status_code == 400
    child = session_client.post(path, data, format="json")
    assert child.status_code == 201, child.content
    assert Issue.objects.get(parent=parent).state_revision == 1 and not IssueAssessment.objects.exists()
    note = {"comment_html": "<p>Receipt</p>", "external_id": " atpp-note:v1:reserved ", "external_source": "producer"}
    result = session_client.post(path + f"{parent.pk}/comments/", note, format="json")
    assert result.status_code in (400, 409) and not IssueComment.objects.exists()


def test_state_checks_and_effective_revision(workspace, create_user, session_client):
    project = Project.objects.create(workspace=workspace, name="Standard", identifier="STD")
    WorkspaceMember.objects.filter(member=create_user, workspace=workspace).update(role=20)
    ProjectMember.objects.create(project=project, member=create_user, role=5)
    initial = State.objects.create(project=project, name="Queue", default=True)
    destination = State.objects.create(project=project, name="Ship", group="completed")
    issue = Issue.objects.create(project=project, name="Retained")
    issue.state = None
    issue.save(update_fields=iter(["state"]))
    issue.refresh_from_db()
    assert issue.state == initial and issue.state_revision == 1
    issue.state = destination
    issue.save(update_fields=iter(["state"]))
    issue.refresh_from_db()
    assert issue.state == destination and issue.state_revision == 2 and issue.completed_at
    for state in [initial, destination]:
        with pytest.raises(APIException) as result:
            state.delete()
        assert result.value.status_code == 409
    # Preserve the workspace administrator override on the existing Standard route.
    url = f"/api/workspaces/{workspace.slug}/projects/{project.pk}/issues/{issue.pk}/archive/"
    assert session_client.post(url, {}, format="json").status_code == 200
    assert session_client.delete(url, {}, format="json").status_code == 204
    issue.refresh_from_db()
    assert issue.state_revision == 4 and issue.archived_at is None


def test_project_cleanup_is_not_an_ordinary_transition(native, create_user):
    issue = Issue.objects.create(project=native, name="Before project retirement")
    comment = IssueComment.objects.create(project=native, issue=issue, actor=create_user, comment_html="<p>test</p>")
    native.delete()
    soft_delete_related_objects("db", "project", native.id)
    issue.refresh_from_db()
    comment.refresh_from_db()
    assert issue.deleted_at and issue.state_revision == 2 and comment.deleted_at
    assert not State.objects.filter(project=native).exists()
    with pytest.raises(APIException):
        Issue.objects.create(project=native, name="Stale producer")


@pytest.mark.parametrize("reason", ["key", "assessment", "policy", "note"])
@pytest.mark.parametrize("retire_workspace", [False, True])
def test_purge_preserves_retired_project_evidence(native, create_user, settings, reason, retire_workspace):
    workspace = native.workspace
    ordinary = Project.objects.create(workspace=workspace, name="Disposable", identifier="TMP")
    ordinary.delete()
    if reason == "policy":
        receipt = PolicyEvent.objects.create(project=native, revision=1, before={}, after={}, decision_ref="owner:1")
    else:
        key = {"external_source": "feed", "external_id": "retired"} if reason == "key" else {}
        issue = Issue.objects.create(project=native, name="Retained", **key)
        if reason == "key":
            receipt = issue
        elif reason == "assessment":
            receipt = IssueAssessment.objects.create(issue=issue, inputs={}, kind="bug", status="rated", code="ATPP-04")
            AssessmentEvent.objects.create(issue=issue, revision=1, after={}, previous_priority="none", policy={})
            BandEvent.objects.create(issue=issue, revision=1, before="high", after="low")
        else:
            with trusted_write():
                receipt = IssueComment.objects.create(
                    project=native,
                    issue=issue,
                    actor=create_user,
                    comment_html="<p>Receipt</p>",
                    external_source="feed",
                    external_id="atpp-note:v1:reserved",
                    atpp_binding={"if_state_revision": 1},
                )

    native.delete()
    soft_delete_related_objects("db", "project", native.id)
    if retire_workspace:
        workspace.delete()
    # Make both parents and their already soft-deleted children eligible in one sweep.
    settings.HARD_DELETE_AFTER_DAYS = 0
    hard_delete()
    assert not Project.all_objects.filter(pk=ordinary.pk).exists()
    assert Project.all_objects.filter(pk=native.pk, deleted_at__isnull=False).exists()
    receipt.refresh_from_db()
    if reason == "assessment":
        assert AssessmentEvent.objects.filter(issue=issue).exists() and BandEvent.objects.filter(issue=issue).exists()
    elif reason == "key":
        assert receipt.deleted_at and (receipt.external_source, receipt.external_id) == ("feed", "retired")
    elif reason == "note":
        assert receipt.deleted_at and receipt.atpp_binding == {"if_state_revision": 1}


def test_flagged_triage_is_not_regular(native, api_key_client):
    hidden = State.objects.create(project=native, name="Intake", group="backlog", is_triage=True)
    issue = Issue.objects.create(project=native, name="Intake only", state=hidden)
    url = f"/api/v1/workspaces/{native.workspace.slug}/projects/{native.pk}/issues/"
    for population in ("regular", "visible"):
        rows = api_key_client.get(url, {"population": population}, HTTP_PLANE_READ=PRIMARY)
        assert rows.status_code == 200 and rows.json()["results"] == []
    assert api_key_client.get(url + f"{issue.id}/", HTTP_PLANE_READ=PRIMARY).status_code == 404
