# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Publish display activities without making them the source of assessment history."""

from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from plane.db.models import Issue, IssueActivity, User


def publish(issue: Issue, actor: User, event_id: UUID, **fields: Any) -> None:
    # Freeze scalar values at the write, including for two writes in one outer
    # transaction. A replay must not look at a later issue or resurrect a deletion.
    values = {
        "issue_id": issue.pk,
        "workspace_id": issue.workspace_id,
        "project_id": issue.project_id,
        "actor_id": actor.pk,
        "epoch": timezone.now().timestamp(),
        **fields,
    }

    def record() -> None:
        IssueActivity.all_objects.using("default").get_or_create(pk=event_id, defaults=values)

    transaction.on_commit(record, using="default", robust=True)
