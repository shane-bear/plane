# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Exercise the actual URL resolver, middleware, permissions and legacy writers."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import close_old_connections, connections
from django.utils import timezone
from rest_framework.exceptions import APIException
from rest_framework.test import APIClient

from plane.atpp.core import PRIMARY
from plane.bgtasks.issue_automation_task import close_old_issues
from plane.db.models import (
    AssessmentEvent,
    BandEvent,
    Issue,
    IssueAssessment,
    PolicyEvent,
    Project,
    ProjectMember,
    State,
    WorkspaceMember,
)

pytestmark = [pytest.mark.contract, pytest.mark.django_db]
HEADER = {"HTTP_PLANE_READ": PRIMARY}


@pytest.fixture
def project(workspace, create_user):
    row = Project.objects.create(workspace=workspace, name="Pilot", identifier="PIL")
    ProjectMember.objects.create(project=row, member=create_user, role=20)
    State.objects.create(project=row, name="Intake", group="backlog", default=True)
    State.objects.create(project=row, name="Release", group="completed")
    row.refresh_from_db()
    return row


def root(row, *, web=False):
    prefix = "/api" if web else "/api/v1"
    return f"{prefix}/workspaces/{row.workspace.slug}/projects/{row.pk}/"


def policy(row, **extra):
    return {
        "if_policy_revision": row.policy_revision,
        "priority_mode": "atpp",
        "development_phase": "Explore",
        "phase_ref": "policy:07",
        "decision_ref": "owner:1",
        **extra,
    }


def activate(client, row, **extra):
    result = client.patch(root(row) + "atpp/v1/policy/", policy(row, **extra), format="json", **HEADER)
    assert result.status_code == 200, result.data
    row.refresh_from_db()
    return result.json()


def test_primary_discovery_and_admin_scope(api_key_client, session_client, project, create_user):
    base = root(project)
    url = base + "atpp/v1/policy/"
    for path in ("/api/v1/users/me/", base, base + "states/?pagination=stable", url):
        r = api_key_client.get(path, **HEADER)
        assert r.status_code == 200, r.content
        assert r["Plane-Read"] == PRIMARY and r["Cache-Control"] == "no-store"
    assert not api_key_client.get(base).has_header("Plane-Read")
    assert not api_key_client.get(base + "missing/", **HEADER).has_header("Plane-Read")
    standard = api_key_client.get(base, **HEADER).json()
    assert standard["priority_mode"] == "standard" and standard["atpp_contract"]["capabilities"] == []
    assert standard["workspace_slug"] == project.workspace.slug and "policy" in standard["allowed_actions"]
    for client, path in ((api_key_client, base), (session_client, root(project, web=True))):
        assert client.patch(path, {"priority_mode": "atpp"}, format="json").status_code == 400
    wrong = url.replace(project.workspace.slug, "other")
    assert api_key_client.patch(wrong, policy(project), format="json", **HEADER).status_code == 404
    WorkspaceMember.objects.filter(member=create_user).update(role=15)
    ProjectMember.objects.filter(project=project).update(role=15)
    assert api_key_client.patch(url, policy(project), format="json").status_code == 403
    assert not PolicyEvent.objects.exists()
    ProjectMember.objects.filter(project=project).update(role=20)
    assert api_key_client.patch(url, policy(project, development_phase="Unknown"), format="json").status_code == 400
    original = policy(project)
    reply = session_client.patch(root(project, web=True) + "atpp/v1/policy/", original, format="json", **HEADER)
    assert reply.status_code == 200, reply.content
    project.refresh_from_db()
    event = PolicyEvent.objects.get(project=project)
    assert event.actor == create_user and event.before["priority_mode"] == "standard"
    assert event.after["atpp_contract"]["phase_ref"] == "policy:07" and event.revision == project.policy_revision
    assert api_key_client.patch(url, original, format="json", **HEADER).status_code == 409
    assert not PolicyEvent.objects.exclude(pk=event.pk).exists()
    changed = activate(api_key_client, project, phase_ref="policy:7", development_phase=None)
    assert changed["atpp_contract"]["development_phase"] is None and project.policy_revision == event.revision + 1
    assert changed["atpp_contract"]["phase_ref"] == "policy:7"


def test_catalog_invalidation_and_stale_settings(api_key_client, project):
    stale = Project.objects.get(pk=project.pk)
    activate(api_key_client, project)
    old = project.policy_revision
    stale.name = "Renamed"
    stale.save()
    stale.refresh_from_db()
    assert stale.priority_mode == "atpp" and stale.policy_revision == old
    state = State.objects.get(project=project, default=True)
    for name in ("Initial", "Intake"):
        state.name = name
        state.save(update_fields=["name"])
    Project.objects.filter(pk=project.pk).update(identifier="PIL2")
    Project.objects.filter(pk=project.pk).update(identifier="PIL")
    assert api_key_client.patch(root(project) + "atpp/v1/policy/", policy(project), format="json").status_code == 409
    project.refresh_from_db()
    assert project.policy_revision == old + 4


def test_phase_is_dynamic_not_a_regrade(api_key_client, project):
    activate(api_key_client, project)
    root_url = root(project) + "atpp/v1/work-items/"
    payload = {
        "if_policy_revision": project.policy_revision,
        "name": "Platform stops",
        "state": str(State.objects.get(project=project, default=True).pk),
        "external_source": "import",
        "external_id": "collision:one",
        "atpp": {"kind": "bug", "severity": "S1", "probability": "P2", "evidence": "run:A", "tr": {"untested": True}},
    }
    row = api_key_client.post(root_url, payload, format="json", **HEADER)
    assert row.status_code == 201, row.content
    for phase, expected in (
        ("Explore", "OutOfPhase"),
        ("Build", "InPhase"),
        ("Polish", "InPhase"),
        ("Finalize", "InPhase"),
        (None, "Unfiltered"),
    ):
        activate(api_key_client, project, development_phase=phase, phase_ref=f"owner:{phase}")
        current = api_key_client.get(root_url + row.json()["id"] + "/", **HEADER).json()
        assert current["atpp"]["code"] == "ATPP-04" and current["atpp"]["scope"] == expected
        assert current["atpp"]["revision"] == current["state_revision"] == 1
    assert AssessmentEvent.objects.get().after["scope"] == "OutOfPhase"


@pytest.mark.parametrize("ambient_request", [True, False])
def test_standard_band_event_uses_api_key_actor(
    api_key_client, project, create_user, create_bot_user, mock_celery, settings, ambient_request
):
    if not ambient_request:
        # The API-key actor must not depend on an ambient request or the last editor.
        settings.MIDDLEWARE = [name for name in settings.MIDDLEWARE if name != "crum.CurrentRequestUserMiddleware"]
    item = Issue.objects.create(project=project, name="Retained grade", priority="high")
    Issue.objects.filter(pk=item.pk).update(updated_by=create_bot_user)
    IssueAssessment.objects.create(issue=item, inputs={}, kind="bug", status="rated", code="ATPP-04")
    response = api_key_client.patch(root(project) + f"issues/{item.pk}/", {"priority": "low"}, format="json")
    assert response.status_code == 200, response.content
    event = BandEvent.objects.get(issue=item)
    assert (event.before, event.after, event.actor_id) == ("high", "low", create_user.pk)
    assert IssueAssessment.objects.get(issue=item).review_required


def test_legacy_guards_and_bulk_rollback(api_key_client, project):
    stale = Issue.objects.create(project=project, name="Legacy", priority="high")
    item = Issue.objects.get(pk=stale.pk)
    IssueAssessment.objects.create(issue=item, inputs={}, kind="bug", status="rated", code="ATPP-04")
    other = Issue.objects.create(project=project, name="Ordinary")
    activate(api_key_client, project)
    with pytest.raises(APIException):
        Issue.objects.filter(pk__in=[other.pk, item.pk]).update(priority="urgent")
    assert Issue.objects.get(pk=other.pk).priority == "none"
    with pytest.raises(APIException):
        Issue.objects.filter(pk=item.pk).update(is_draft=True)
    assert not BandEvent.objects.exists()
    activate(api_key_client, project, priority_mode="standard")
    item.priority = "low"
    item.save(update_fields=["priority"])
    stale.name = "After stale edit"
    stale.save()
    stale.refresh_from_db()
    assert stale.priority == "low" and stale.assessment.review_required and stale.state_revision == 1
    assert list(BandEvent.objects.values_list("before", "after")) == [("high", "low")]
    for deleted in (timezone.now(), None):
        Issue.all_objects.filter(pk=item.pk).update(deleted_at=deleted)
    stale.refresh_from_db()
    assert stale.state_revision == 3


def test_archive_guards_before_side_effects(api_key_client, session_client, project, mock_celery):
    row = Issue.objects.create(
        project=project, name="Finished", state=State.objects.get(project=project, group="completed")
    )
    activate(api_key_client, project)
    path = root(project, web=True) + f"issues/{row.pk}/archive/"
    g = {"if_policy_revision": project.policy_revision, "if_state_revision": 1, "if_state": str(row.state_id)}
    assert session_client.post(path, {}, format="json").status_code in (400, 409)
    assert session_client.post(path, g, format="json").status_code == 200
    row.refresh_from_db()
    assert row.state_revision == 2 and row.archived_at
    assert session_client.delete(path, g, format="json").status_code == 409
    assert session_client.delete(path, {**g, "if_state_revision": 2}, format="json").status_code == 204
    row.refresh_from_db()
    assert row.state_revision == 3 and row.archived_at is None
    assert session_client.post(path, g, format="json").status_code == 409


def test_automation_uses_only_local_target(project, workspace, mock_celery):
    other = Project.objects.create(name="Control", identifier="CTRL", workspace=workspace)
    State.objects.create(project=other, group="cancelled", name="Not local", sequence=-1)
    cancelled = State.objects.create(project=project, group="cancelled", name="Local")
    project.close_in = 1
    project.save()
    row = Issue.objects.create(project=project, name="Auto")
    Issue.objects.filter(pk=row.pk).update(updated_at=timezone.now() - timedelta(days=70))
    close_old_issues()
    row.refresh_from_db()
    assert row.state == cancelled and row.state_revision == 2


@pytest.mark.django_db(transaction=True)
def test_racing_policy_updates_commit_one(project, api_token):
    wait = Barrier(2, timeout=10)
    url = root(project) + "atpp/v1/policy/"
    payload = policy(project)

    def change():
        close_old_connections()
        try:
            client = APIClient()
            client.credentials(HTTP_X_API_KEY=api_token.token)
            wait.wait()
            return client.patch(url, {**payload, "phase_ref": str(uuid4())}, format="json", **HEADER).status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(change) for _ in range(2)]
        assert sorted(f.result(timeout=18) for f in futures) == [200, 409]
    assert PolicyEvent.objects.count() == 1
