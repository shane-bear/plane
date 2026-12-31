# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""A01. Use an empty *test-only* DB prepared through db.0128. Never reverse migrations."""

import json
import sys
import django
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


def snapshot(apps):
    return {
        m: list(apps.get_model("db", m)._base_manager.order_by("id").values(*fields))
        for m, fields in {
            "Issue": [
                "id",
                "project_id",
                "sequence_id",
                "state_id",
                "priority",
                "created_by",
                "deleted_at",
                "archived_at",
                "is_draft",
            ],
            "IssueActivity": ["id", "issue_id", "actor_id", "field", "new_value"],
            "ProjectMember": ["id", "member_id", "role", "is_active"],
        }.items()
    }


def run(step):
    assert connection.settings_dict["NAME"].startswith("atpp_control_")
    old = ("db", "0128_profile_comment_submit_shortcut")
    new = ("db", "0129_studio_atpp")
    executor = MigrationExecutor(connection)
    assert old in executor.loader.applied_migrations and new not in executor.loader.applied_migrations
    apps = executor.loader.project_state([old]).apps
    if step == "prepare":
        assert not apps.get_model("db", "Project").objects.exists()
        U = apps.get_model("db", "User")
        W = apps.get_model("db", "Workspace")
        P = apps.get_model("db", "Project")
        WorkItem = apps.get_model("db", "Issue")
        S = apps.get_model("db", "State")
        M = apps.get_model("db", "ProjectMember")
        A = apps.get_model("db", "IssueActivity")
        u = U.objects.create(email="migration@studio.invalid", username="migration-fixture")
        w = W.objects.create(owner=u, name="Pilot", slug="pilot-migration")
        p = P.objects.create(workspace=w, name="Control", identifier="CTRL")
        M.objects.create(member=u, project=p, workspace=w, role=20)
        state = S.objects.create(name="Intake", group="backlog", project=p, workspace=w, color="#acacac")
        for i, b in enumerate(("urgent", "high", "medium", "low", "none"), 1):
            item = WorkItem._base_manager.create(
                name=f"Control {i}", workspace=w, project=p, state=state, priority=b, sequence_id=i, created_by=u
            )
            A.objects.create(
                project=p, workspace=w, actor=u, issue=item, verb="created", field="priority", new_value=b, epoch=1
            )

        print("seeded", p.pk)
        return
    assert step == "advance"
    before = snapshot(apps)
    assert len(before["Issue"]) == len(before["IssueActivity"]) == 5
    executor.migrate([new])
    apps = executor.loader.project_state([new]).apps
    assert before == snapshot(apps)
    assert apps.get_model("db", "Project").objects.get(workspace__slug="pilot-migration").priority_mode == "standard"
    assert set(apps.get_model("db", "Issue")._base_manager.values_list("state_revision", flat=True)) == {1}
    print("pre/post identical", json.dumps(before, default=str))


if __name__ == "__main__":
    django.setup()
    run(sys.argv[1])
