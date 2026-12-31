# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""External and Web intake PATCH must persist and display one final issue state."""

import pytest

from plane.db.models import Intake, IntakeIssue, Issue, Project, ProjectMember, State
from plane.db.models.intake import IntakeIssueStatus

pytestmark = [pytest.mark.contract, pytest.mark.django_db, pytest.mark.usefixtures("mock_celery")]


@pytest.fixture(params=["api", "web"])
def intake(request, workspace, create_user):
    web = request.param == "web"
    client = request.getfixturevalue("session_client" if web else "api_key_client")

    def setup(mode="standard"):
        project = Project.objects.create(
            name="Transfer", identifier="TX", workspace=workspace, intake_view=True, priority_mode=mode
        )
        ProjectMember.objects.create(project=project, member=create_user, role=20)
        triage = State.objects.create(project=project, name="Triage", group="triage", is_triage=True)
        issue = Issue.objects.create(project=project, name="Incoming", state=triage)
        queue = Intake.objects.create(project=project, name="Queue", is_default=True)
        row = IntakeIssue.objects.create(project=project, issue=issue, intake=queue)
        prefix = "/api" if web else "/api/v1"
        url = f"{prefix}/workspaces/{workspace.slug}/projects/{project.id}/intake-issues/{issue.id}/"

        def patch(body, expected=200):
            response = client.patch(url, body, format="json")
            assert response.status_code == expected, response.data
            row.refresh_from_db()
            if expected != 200:
                return
            data = response.json()
            assert data["status"] == row.status
            detail = data["issue" if web else "issue_detail"]
            assert detail["name"] == row.issue.name
            assert detail["state_revision"] == row.issue.state_revision
            state_id = detail["state_id"] if web else detail["state"]["id"]
            assert state_id == str(row.issue.state_id)

        return row, patch, web

    return setup


@pytest.mark.parametrize("mode", ["standard", "atpp"])
def test_nested_rename_returns_the_saved_issue(intake, mode):
    row, patch, _ = intake(mode)
    patch({"issue": {"name": "Boarding"}})
    assert row.issue.name == "Boarding" and row.issue.state_revision == 1
    assert row.status == IntakeIssueStatus.PENDING


@pytest.mark.parametrize("nested", [False, True])
def test_standard_acceptance_preserves_nested_changes_and_advances_once(intake, nested):
    row, patch, _ = intake()
    default = State.objects.create(project=row.project, name="Backlog", group="backlog", default=True)
    body = {"status": IntakeIssueStatus.ACCEPTED}
    if nested:
        body["issue"] = {"name": "Boarding", "priority": "urgent"}
    patch(body)
    assert row.status == IntakeIssueStatus.ACCEPTED
    assert row.issue.state == default and row.issue.state_revision == 2
    if nested:
        assert row.issue.name == "Boarding" and row.issue.priority == "urgent"


def test_nested_state_and_acceptance_have_one_destination(intake):
    row, patch, web = intake()
    default = State.objects.create(project=row.project, name="Backlog", group="backlog", default=True)
    # Web accepts triage IDs on this route, external accepts regular IDs.
    target = State.objects.create(project=row.project, name="Review", group="triage" if web else "started")
    state_field = "state_id" if web else "state"
    patch({"status": IntakeIssueStatus.ACCEPTED, "issue": {state_field: str(target.id), "name": "Reviewed"}})
    assert row.status == IntakeIssueStatus.ACCEPTED and row.issue.name == "Reviewed"
    assert row.issue.state == (default if web else target)
    assert row.issue.state_revision == 2


def test_missing_default_rejects_the_entire_edit(intake):
    row, patch, _ = intake()
    patch({"status": IntakeIssueStatus.ACCEPTED, "issue": {"name": "Rejected"}}, 400)
    assert row.status == IntakeIssueStatus.PENDING and row.issue.name == "Incoming"
    assert row.issue.state_revision == 1


def test_atpp_neither_implicit_nor_nested_state_can_bypass_the_guards(intake):
    row, patch, web = intake("atpp")
    State.objects.create(project=row.project, name="Backlog", group="backlog", default=True)
    target = State.objects.create(project=row.project, name="Review", group="triage" if web else "started")
    state_field = "state_id" if web else "state"
    patch({"status": IntakeIssueStatus.ACCEPTED, "issue": {"name": "Rejected"}}, 409)
    patch({"issue": {state_field: str(target.id), "name": "Also rejected"}}, 409)
    assert row.status == IntakeIssueStatus.PENDING and row.issue.name == "Incoming"
    assert row.issue.state.name == "Triage" and row.issue.state_revision == 1
