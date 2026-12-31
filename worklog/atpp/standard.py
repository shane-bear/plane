# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.


"""Check the specific control seeded by the synthetic migration exercise, inside a rolled-back transaction."""

import sys

import django
from django.db import transaction


def check():
    from plane.db.models import IssueActivity, Project, ProjectMember, WorkspaceMember
    from rest_framework.test import APIClient

    bands = ["urgent", "high", "medium", "low", "none"]
    with transaction.atomic():
        p = Project.objects.get(workspace__slug="pilot-migration", identifier="CTRL")
        assert sys.argv[1] in ("old", "new")
        assert getattr(p, "priority_mode", "legacy") == ("legacy" if sys.argv[1] == "old" else "standard")
        member = ProjectMember.objects.get(project=p)
        WorkspaceMember.objects.get_or_create(workspace=p.workspace, member=member.member, defaults={"role": 20})
        assert member.role == 20 and member.is_active
        api = APIClient()
        api.force_authenticate(user=member.member)
        for alias in ("issues", "work-items"):
            path = f"/api/v1/workspaces/{p.workspace.slug}/projects/{p.id}/{alias}/"
            for order, expected in [("priority", bands), ("-priority", bands[::-1])]:
                result = api.get(path, {"order_by": order})
                assert result.status_code == 200, result.status_code
                rows = result.json()["results"]
                assert [row["priority"] for row in rows] == expected and all("atpp" not in row for row in rows)
                assert set(
                    IssueActivity.objects.filter(project=p, field="priority").values_list("new_value", flat=True)
                ) == set(bands)
                print(alias, order, len(rows), expected, [row["id"] for row in rows])
        transaction.set_rollback(True)


if __name__ == "__main__":
    django.setup()
    check()
