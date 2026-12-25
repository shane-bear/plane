# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from rest_framework import status

from plane.bgtasks.issue_activities_task import update_issue_activity
from plane.bgtasks.webhook_task import model_activity
from plane.db.models import (
    Issue,
    IssueAssignee,
    IssueComment,
    IssueLabel,
    Label,
    Module,
    ModuleIssue,
    Project,
    ProjectMember,
    State,
)


@pytest.fixture
def project(db, workspace, create_user):
    """Create a test project with the requesting user as an active member."""
    project = Project.objects.create(
        name="Test Project",
        identifier="TP",
        workspace=workspace,
        created_by=create_user,
    )
    ProjectMember.objects.create(
        project=project,
        member=create_user,
        role=20,  # Admin
        is_active=True,
    )
    return project


@pytest.fixture
def state(db, workspace, project):
    return State.objects.create(
        name="Todo",
        project=project,
        workspace=workspace,
        group="backlog",
        default=True,
    )


@pytest.fixture
def issue(db, workspace, project, state, create_user):
    return Issue.objects.create(
        name="Test Issue",
        workspace=workspace,
        project=project,
        state=state,
        created_by=create_user,
    )


@pytest.mark.contract
class TestIssueListOrderByInjection:
    """Regression tests for GHSA-p885-6jpg-cr2p on the work-item list
    endpoint: GET /api/v1/workspaces/{slug}/projects/{project_id}/issues/.

    The raw ``order_by`` query parameter fell through the endpoint's hardcoded
    branch logic to ``issue_queryset.order_by(order_by_param)``, letting an
    attacker order by sensitive related columns (blind oracle) or crash the
    endpoint with an unknown field (HTTP 500). The fix sanitizes the parameter
    against ISSUE_ORDER_BY_ALLOWLIST before the branch logic runs.
    """

    def get_url(self, workspace_slug, project_id):
        return f"/api/v1/workspaces/{workspace_slug}/projects/{project_id}/issues/"

    @pytest.mark.django_db
    def test_invalid_order_by_does_not_500(self, api_key_client, workspace, project, issue):
        """Unknown field used to raise FieldError → HTTP 500; now sanitized to
        the safe default and returns 200 (DoS half of the advisory)."""
        url = self.get_url(workspace.slug, project.id)
        response = api_key_client.get(url, {"order_by": "not_a_field"})

        assert response.status_code == status.HTTP_200_OK, f"Got {response.status_code}: {response.data!r}"

    @pytest.mark.django_db
    def test_relational_order_by_injection_does_not_500(self, api_key_client, workspace, project, issue):
        """Ordering by a related-table column (``created_by__password``) used to
        reach ``.order_by()`` raw, forming a blind ordering oracle. It is now
        neutralized to the safe default. (Deterministic neutralization is
        asserted in tests/unit/utils/test_order_by_sanitize.py.)"""
        url = self.get_url(workspace.slug, project.id)
        response = api_key_client.get(url, {"order_by": "created_by__password"})

        assert response.status_code == status.HTTP_200_OK, f"Got {response.status_code}: {response.data!r}"

    @pytest.mark.django_db
    def test_legitimate_order_by_still_works(self, api_key_client, workspace, project, issue):
        """A valid, allowlisted ordering value continues to return 200 —
        the sanitizer must not break legitimate ordering."""
        url = self.get_url(workspace.slug, project.id)

        for value in ["-created_at", "priority", "state__group", "sequence_id"]:
            response = api_key_client.get(url, {"order_by": value})
            assert response.status_code == status.HTTP_200_OK, (
                f"order_by={value!r} got {response.status_code}: {response.data!r}"
            )


@pytest.mark.contract
class TestIssueByIdentifier:
    """GET /api/v1/workspaces/{slug}/issues/{project_identifier}-{issue_identifier}/

    A non-numeric ``issue_identifier`` (e.g. the tail of a UUID) used to reach
    ``sequence_id=<str>`` and raise ValueError (HTTP 500).
    """

    @pytest.mark.django_db
    def test_non_numeric_identifier_returns_404(self, api_key_client, workspace, project, issue):
        response = api_key_client.get(f"/api/v1/workspaces/{workspace.slug}/issues/{project.identifier}-5263003e54ee/")

        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.django_db
    def test_non_decimal_digit_returns_404(self, api_key_client, workspace, project):
        # "²".isdigit() is True but int("²") raises ValueError
        response = api_key_client.get(f"/api/v1/workspaces/{workspace.slug}/issues/{project.identifier}-²/")

        assert response.status_code == status.HTTP_404_NOT_FOUND

    @pytest.mark.django_db
    def test_identifier_still_resolves(self, api_key_client, workspace, project, issue):
        response = api_key_client.get(
            f"/api/v1/workspaces/{workspace.slug}/issues/{project.identifier}-{issue.sequence_id}/"
        )

        assert response.status_code == status.HTTP_200_OK
        assert str(response.data["id"]) == str(issue.id)


@pytest.fixture
def work_items_url(workspace, project):
    return f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/work-items/"


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize("route", ["issues", "work-items"])
class TestStableScan:
    @pytest.fixture
    def url(self, workspace, project, route):
        return f"/api/v1/workspaces/{workspace.slug}/projects/{project.pk}/{route}/"

    params = {"pagination": "stable", "per_page": 2, "fields": "id", "state_group": "backlog"}

    @pytest.mark.parametrize("size", range(6))
    def test_page_boundaries(self, api_key_client, url, project, state, size):
        items = [Issue.objects.create(project=project, state=state, name=str(i)) for i in range(size)]
        stamp = datetime(2026, 1, 1, 1, 2, 3, 456789, tzinfo=UTC)
        Issue.objects.filter(project=project).update(created_at=stamp)
        if size == 5:
            Issue.objects.filter(pk=items[0].pk).update(created_at=stamp + timedelta(microseconds=1))
        expected = list(
            Issue.objects.filter(project=project).order_by("-created_at", "-id").values_list("id", flat=True)
        )
        params = self.params.copy()
        for start in range(0, max(1, size), 2):
            data = api_key_client.get(url, params).json()
            assert set(data) == {"results", "count", "pagination", "next_page_results", "next_cursor"}
            assert data["pagination"] == "stable"
            assert data["results"] == [{"id": str(pk)} for pk in expected[start : start + 2]]
            assert data["count"] == len(data["results"])
            assert data["next_page_results"] is (start + 2 < size)
            if data["next_page_results"]:
                assert data["next_cursor"].startswith("sc1.")
                params["cursor"] = data["next_cursor"]
            else:
                assert data["next_cursor"] is None

    @pytest.mark.parametrize("change", ["close", "delete_boundary", "insert", "edit", "remove_unread"])
    def test_writes_between_pages(self, api_key_client, url, project, state, change):
        d, c, b, a = [Issue.objects.create(project=project, state=state, name=k) for k in "DCBA"]
        for i, row in enumerate([d, c, b, a]):
            Issue.objects.filter(pk=row.pk).update(created_at=datetime(2020, 1, 1, 0, 0, i, tzinfo=UTC))
        first = api_key_client.get(url, self.params).json()
        assert first["results"] == [{"id": str(a.pk)}, {"id": str(b.pk)}]
        expected = [c, d]
        if change == "close":
            done = State.objects.create(name="Done", group="completed", project=project, workspace=project.workspace)
            Issue.objects.filter(pk=a.pk).update(state=done)
        elif change == "delete_boundary":
            Issue.objects.filter(pk=b.pk).delete()
        elif change == "insert":
            Issue.objects.create(project=project, state=state, name="Newer")
        elif change == "edit":
            a.name = "Changed"
            a.save()
        else:
            Issue.objects.filter(pk=c.pk).delete()
            expected = [d]
        last = api_key_client.get(url, {**self.params, "cursor": first["next_cursor"]}).json()
        assert last["results"] == [{"id": str(item.pk)} for item in expected]
        assert last["next_cursor"] is None

    def test_interleaved_readers_and_scope(self, api_key_client, url, project, state, route):
        for i in range(5):
            Issue.objects.create(project=project, state=state, name=str(i))
        other = url.removesuffix(f"{route}/") + ("issues/" if route == "work-items" else "work-items/")
        get = api_key_client.get
        first = get(url, self.params).json()
        different = get(other, {**self.params, "priority": "none"}).json()
        a = {**self.params, "cursor": first["next_cursor"]}
        b = {**self.params, "priority": "none", "cursor": different["next_cursor"]}
        second = get(url, a).json()
        assert get(url, self.params).json()["results"] == first["results"]
        assert get(other, dict(reversed(list(a.items())))).json()["results"] == second["results"]
        assert get(url, b).json()["results"] == second["results"]
        assert get(url, {**a, "cursor": second["next_cursor"]}).json()["count"] == 1
        assert get(other, b).json()["results"] == second["results"]
        for change in (
            {"priority": "none"},
            {"per_page": 3},
            {"fields": "name"},
            {"expand": "state"},
            {"state_group": "started"},
            {"cursor": a["cursor"] + "x"},
        ):
            response = get(url, {**a, **change})
            assert response.status_code == 400
            assert response.json() == {"cursor": ["Invalid cursor for this query."]}
        assert get(url, {"cursor": a["cursor"]}).status_code == 400

    def test_scope_and_projected_rows(self, api_key_client, url, project, state, create_user):
        for i in range(3):
            Issue.objects.create(project=project, state=state, name=str(i))
        params = {**self.params, "fields": "name"}
        first = api_key_client.get(url, params).json()
        assert all(set(item) == {"name"} for item in first["results"])
        params.update(cursor=first["next_cursor"], order_by="-created_at")
        assert api_key_client.get(url, params).json()["count"] == 1
        other = Project.objects.create(name="Other", identifier="OT", workspace=project.workspace)
        ProjectMember.objects.create(project=other, member=create_user, role=20, is_active=True)
        response = api_key_client.get(url.replace(str(project.pk), str(other.pk)), params)
        assert response.status_code == 400 and "cursor" in response.json()

    @pytest.mark.parametrize(
        "key,value",
        [
            ("pagination", ""),
            ("pagination", "other"),
            ("pagination", ["stable", "stable"]),
            ("external_id", "42"),
            ("order_by", "updated_at"),
            ("per_page", 0),
            ("per_page", 1001),
            ("per_page", "invalid"),
            ("cursor", "2:1:0"),
            ("cursor", ""),
            ("cursor", "sc1.bad"),
            ("state_group", ["started", "backlog"]),
            ("priority", "low,invalid"),
            ("cursor", "sc2.bad"),
        ],
    )
    def test_reject_invalid(self, api_key_client, url, key, value):
        response = api_key_client.get(url, {**self.params, key: value, "external_source": "test"})
        assert response.status_code == 400 and key in response.json()


@pytest.mark.contract
@pytest.mark.django_db
class TestWorkItemFilters:
    @pytest.mark.parametrize("route", ["issues", "work-items"])
    def test_filter_count_and_pages(self, api_key_client, project, workspace, issue, state, route):
        url = f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/{route}/"
        done = State.objects.create(name="Done", group="completed", project=project, workspace=workspace)
        second = Issue.objects.create(name="Second", project=project, state=state)
        Issue.objects.create(name="Third", project=project, state=done)
        Issue.objects.filter(pk=second.pk).update(updated_at=issue.updated_at)
        params = {
            "state": f"{state.pk},{done.pk}",
            "state_group": "started,backlog",
            "per_page": 1,
            "order_by": "updated_at",
        }
        first = api_key_client.get(url, params).json()
        assert first["total_count"] == first["total_pages"] == 2
        assert first["next_page_results"]
        last = api_key_client.get(url, {**params, "cursor": first["next_cursor"]}).json()
        assert not last["next_page_results"]
        assert [p["results"][0]["id"] for p in (first, last)] == sorted([str(issue.pk), str(second.pk)])
        empty = api_key_client.get(url, {"state": str(state.pk), "state_group": "completed"}).json()
        assert empty["total_count"] == 0 and empty["results"] == []

    @pytest.mark.parametrize("route", ["issues", "work-items"])
    @pytest.mark.parametrize("order", ["priority", "labels__name", "-assignees__first_name", "stable"])
    def test_multivalue_filters_count_distinct_items(
        self, api_key_client, workspace, project, state, create_user, create_bot_user, route, order
    ):
        url = f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/{route}/"
        users = [create_user, create_bot_user]
        labels = [Label.objects.create(project=project, workspace=workspace, name=name) for name in ("A", "B")]

        def add(name, priority, assignees, tags):
            item = Issue.objects.create(
                name=name, project=project, state=state, priority=priority, external_source="sync"
            )
            for user in assignees:
                IssueAssignee.objects.create(project=project, issue=item, assignee=user)
            for label in tags:
                IssueLabel.objects.create(project=project, issue=item, label=label)
            return str(item.pk)

        both = add("Multiple matches", "high", users, labels)
        single = add("One match", "none", users[1:], labels[1:])
        add("Wrong priority", "low", users, labels)
        add("No assignee", "high", [], labels)
        add("No label", "high", users, [])
        params = {
            "assignee": f"{users[0].pk}, {users[1].pk}",
            "label": f"{labels[0].pk}, {labels[1].pk}",
            "priority": "high, none",
            "state_group": "backlog",
            "external_source": "sync",
            "order_by": order,
            "per_page": 1,
        }
        if order == "stable":
            params.pop("order_by")
            params["pagination"] = "stable"
        first = api_key_client.get(url, params).json()
        assert first["next_page_results"]
        last = api_key_client.get(url, {**params, "cursor": first["next_cursor"]}).json()
        assert not last["next_page_results"]
        if order != "stable":
            assert first["total_count"] == first["total_pages"] == last["total_count"] == 2
        assert {page["results"][0]["id"] for page in (first, last)} == {both, single}
        for key, value in (("assignee", users[0].pk), ("label", labels[0].pk), ("priority", "high")):
            page = api_key_client.get(url, {**params, key: str(value)}).json()
            assert not page["next_page_results"] and page["results"][0]["id"] == both
            if order != "stable":
                assert page["total_count"] == 1

    def test_deleted_links_and_labels_do_not_match(
        self, api_key_client, work_items_url, project, workspace, issue, create_user
    ):
        label = Label.objects.create(project=project, workspace=workspace, name="Removed")
        IssueAssignee.objects.create(project=project, issue=issue, assignee=create_user)
        IssueLabel.objects.create(project=project, issue=issue, label=label)
        IssueAssignee.objects.filter(issue=issue).delete()
        IssueLabel.objects.filter(issue=issue).delete()
        for params in ({"assignee": str(create_user.pk)}, {"label": str(label.pk)}):
            page = api_key_client.get(work_items_url, params).json()
            assert page["total_count"] == 0 and page["results"] == []
        IssueLabel.objects.create(project=project, issue=issue, label=label)
        Label.objects.filter(pk=label.pk).delete()
        assert api_key_client.get(work_items_url, {"label": str(label.pk)}).json()["total_count"] == 0

    @pytest.mark.parametrize("route", ["issues", "work-items"])
    @pytest.mark.parametrize("key", ["assignee", "label"])
    @pytest.mark.parametrize("value", ["111111111111111_2222222222222222", "{0}, {0}-"])
    def test_malformed_uuid_filter_returns_field_error(self, api_key_client, workspace, project, route, key, value):
        url = f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/{route}/"
        response = api_key_client.get(url, {key: value.format(project.pk)})
        assert response.status_code == 400
        assert key in response.json()

    @pytest.mark.parametrize("key", ["assignee", "label", "priority"])
    def test_exact_lookup_rejects_list_filters(self, api_key_client, work_items_url, issue, key):
        params = {"external_id": "42", "external_source": "sync", key: "high" if key == "priority" else str(issue.pk)}
        response = api_key_client.get(work_items_url, params)
        assert response.status_code == 400 and "external_id" in response.json()

    @pytest.mark.parametrize("route", ["issues", "work-items"])
    @pytest.mark.parametrize("prefix", ["", "-"])
    def test_module_order_has_one_row_per_item(self, api_key_client, workspace, project, state, issue, route, prefix):
        url = f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/{route}/"
        params = {"external_source": "sync", "per_page": 1, "order_by": f"{prefix}issue_module__module__name"}
        Issue.objects.filter(pk=issue.pk).update(external_source="sync")
        Issue.objects.create(name="Excluded", project=project, state=state, external_source="other")
        for name in ("Alpha", "Zulu"):
            module = Module.objects.create(project=project, name=name)
            ModuleIssue.objects.create(project=project, module=module, issue=issue)
        only = api_key_client.get(url, params).json()
        assert only["total_count"] == only["total_pages"] == 1
        assert not only["next_page_results"]

        second = Issue.objects.create(name="Second", project=project, state=state, external_source="sync")
        middle = Module.objects.create(project=project, name="Middle")
        ModuleIssue.objects.create(project=project, module=middle, issue=second)
        first = api_key_client.get(url, params).json()
        assert first["total_count"] == first["total_pages"] == 2
        assert first["next_page_results"]
        last = api_key_client.get(url, {**params, "cursor": first["next_cursor"]}).json()
        assert not last["next_page_results"]
        expected = [str(issue.pk), str(second.pk)]
        assert [p["results"][0]["id"] for p in (first, last)] == (expected[::-1] if prefix else expected)

    @pytest.mark.parametrize("route", ["issues", "work-items"])
    @pytest.mark.parametrize(
        "timestamp", ["2026-01-01T12:00:00+01:99", "2026-01-01T12:00:00-00:60", "2026-01-01X12:00:00Z"]
    )
    def test_malformed_timestamp(self, api_key_client, workspace, project, route, timestamp):
        url = f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/{route}/"
        response = api_key_client.get(url, {"updated_after": timestamp})
        assert response.status_code == 400
        assert "updated_after" in response.json()

    def test_incremental_cutoff_and_source(self, api_key_client, work_items_url, project, issue, state):
        changed = Issue.objects.create(name="Changed", project=project, state=state, external_source="sync")
        Issue.objects.create(name="Other", project=project, state=state, external_source="other")
        Issue.objects.filter(pk=issue.pk).update(external_source="sync")
        params = {"updated_after": issue.updated_at.isoformat(), "external_source": "sync"}
        page = api_key_client.get(work_items_url, params).json()
        assert page["total_count"] == 1
        assert page["results"][0]["id"] == str(changed.pk)

    @pytest.mark.parametrize(
        "params",
        [
            {"state": "invalid"},
            {"state_group": "started,"},
            {"label": "not-a-uuid"},
            {"assignee": ""},
            {"priority": "urgent,unknown"},
            {"updated_after": "invalid"},
            {"updated_after": "2026-01-01T12:00:00"},
            {"external_id": "only"},
            {"external_id": "", "external_source": "sync"},
            {"external_source": " "},
            {"external_id": "42", "external_source": "sync", "state_group": "started"},
        ],
    )
    def test_invalid_filter_is_not_a_full_scan(self, api_key_client, work_items_url, params):
        assert api_key_client.get(work_items_url, params).status_code == 400

    def test_exact_lookup_and_duplicate(self, api_key_client, work_items_url, issue):
        pair = {"external_id": "42", "external_source": "sync"}
        Issue.objects.filter(pk=issue.pk).update(**pair)
        assert api_key_client.get(work_items_url, pair).json()["id"] == str(issue.pk)
        duplicate = api_key_client.post(work_items_url, {**pair, "name": "Duplicate"}, format="json")
        assert duplicate.status_code == 409 and duplicate.json()["id"] == str(issue.pk)

    def test_empty_html_create_clear_and_omit(self, api_key_client, work_items_url, mock_celery):
        result = api_key_client.post(work_items_url, {"name": "Clear", "description_html": ""}, format="json")
        assert result.status_code == 201, result.data
        assert result.json()["description_html"] == "<p></p>"
        url = f"{work_items_url}{result.json()['id']}/"
        api_key_client.patch(url, {"description_html": "<p>keep</p>"}, format="json")
        unchanged = api_key_client.patch(url, {"name": "Renamed"}, format="json")
        assert unchanged.json()["description_html"] == "<p>keep</p>"
        cleared = api_key_client.patch(url, {"description_html": ""}, format="json")
        assert cleared.json()["description_html"] == "<p></p>"

    def test_description_change_events_use_saved_html(
        self, api_key_client, work_items_url, workspace, issue, mock_celery
    ):
        url = f"{work_items_url}{issue.pk}/"
        Issue.objects.filter(pk=issue.pk).update(description_html="<p>keep</p>")
        for payload, expected in [
            ({"name": "Renamed"}, []),
            ({"description_html": ""}, [("<p>keep</p>", "<p></p>")]),
            ({"description_html": ""}, []),
        ]:
            with (
                patch("plane.api.views.issue.issue_activity.delay") as activity,
                patch.object(model_activity, "delay") as webhook,
            ):
                response = api_key_client.patch(url, payload, format="json")
            assert response.status_code == 200
            # Run both diff paths on the captured task inputs, without sending webhooks.
            events = []
            args = activity.call_args.kwargs
            update_issue_activity(
                args["requested_data"],
                args["current_instance"],
                args["issue_id"],
                args["project_id"],
                workspace.pk,
                args["actor_id"],
                events,
                args["epoch"],
            )
            assert [(ev.old_value, ev.new_value) for ev in events if ev.field == "description"] == expected
            with patch("plane.bgtasks.webhook_task.webhook_activity.delay") as dispatch:
                model_activity.run(**webhook.call_args.kwargs)
            changes = [call.kwargs for call in dispatch.call_args_list if call.kwargs["field"] == "description_html"]
            assert [(ev["old_value"], ev["new_value"]) for ev in changes] == expected

    def test_comments_cross_page(self, api_key_client, work_items_url, project, workspace, issue, create_user):
        url = f"{work_items_url}{issue.pk}/comments/"
        rows = IssueComment.objects.bulk_create(
            [
                IssueComment(
                    project=project, workspace=workspace, issue=issue, actor=create_user, comment_html=f"<p>{i}</p>"
                )
                for i in range(201)
            ]
        )
        # Put the lowest UUID last by time; the rest tie across the 200-row boundary.
        ids = sorted(str(row.pk) for row in rows)
        IssueComment.objects.filter(issue=issue).exclude(pk=ids[0]).update(created_at=issue.created_at)
        ids.append(ids.pop(0))
        for ordering in ("created_at", "-created_at", "unknown"):
            params = {"order_by": ordering, "per_page": 200}
            page = api_key_client.get(url, params).json()
            end = api_key_client.get(url, {**params, "cursor": page["next_cursor"]}).json()
            actual = [row["id"] for row in page["results"] + end["results"]]
            assert actual == (ids if ordering == "created_at" else ids[::-1])

    @pytest.mark.parametrize("group", ["completed", "cancelled"])
    def test_terminal_comment(self, api_key_client, work_items_url, state, issue, group, mock_celery):
        State.objects.filter(pk=state.pk).update(group=group)
        url = f"{work_items_url}{issue.pk}/comments/"
        result = api_key_client.post(url, {"comment_html": "<p>Verified</p>"}, format="json")
        assert result.status_code == 201, result.data

    def test_role_change_same_token(self, api_key_client, work_items_url, project, issue, mock_celery):
        url = f"{work_items_url}{issue.pk}/"
        membership = ProjectMember.objects.filter(project=project)
        for role, expected in [(5, 403), (15, 200), (5, 403)]:
            membership.update(role=role)
            assert api_key_client.patch(url, {"name": "Edit"}, format="json").status_code == expected
