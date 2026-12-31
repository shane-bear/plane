# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Conditional archive/unarchive on the existing session endpoints."""

from django.db import transaction
from django.utils import timezone

from plane.db.models import Issue

from .access import authorize
from .core import check_revision, fail, lock_project, require_keys, trusted_write

GUARDS = {"if_policy_revision", "if_state_revision", "if_state"}


@transaction.atomic(using="default")
def archive_items(request, slug, project_id, ids, *, archive, bulk=False):
    project = lock_project(project_id, slug)
    native = project.priority_mode == "atpp"
    authorize(request, project, "state_cas" if native else "archive")
    if native and bulk:
        fail("state_conflict", 409)
    if native:
        require_keys(request.data, GUARDS, GUARDS)
        check_revision(request.data["if_policy_revision"], project.policy_revision, "policy_conflict")
    elif GUARDS.intersection(request.data):
        fail("policy_conflict", 409)
    manager = Issue.issue_objects if archive else Issue.objects
    rows = (
        manager.select_related("state")
        .filter(project=project, workspace_id=project.workspace_id, pk__in=ids, archived_at__isnull=archive)
        .order_by("id")
        .select_for_update(of=("self",))
    )
    items = list(rows)
    if len(items) != len(set(ids)):
        fail("not_found", 404)
    if native:
        item = items[0]
        check_revision(request.data["if_state_revision"], item.state_revision, "state_conflict")
        if (
            not item.state
            or request.data["if_state"] != str(item.state_id)
            or item.is_draft
            or item.state.is_triage
            or item.state.group == "triage"
        ):
            fail("state_conflict", 409)
    if archive and any(not item.state or item.state.group not in ("completed", "cancelled") for item in items):
        fail("invalid_archive_state")
    changes = [(item, item.archived_at) for item in items]
    for item in items:
        item.archived_at = timezone.now().date() if archive else None
        with trusted_write():
            item.save(update_fields=["archived_at", "updated_at", "updated_by"])
    return changes
