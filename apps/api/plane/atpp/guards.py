# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Invariants for ordinary writers, including imports, workers and bulk jobs.

Model saves call these inside atomic(). They cannot grant a guarded mutation;
only the transaction services may establish a trusted_write scope. The default
manager also catches ORM writes which do not call save().
"""

from crum import get_current_user
from django.db import models, transaction
from django.db.models import F

from plane.db.mixins import SoftDeletionQuerySet
from plane.utils.uuid import convert_uuid_to_integer

from .core import NOTE_PREFIX, POLICY_FIELDS, fail, is_protected, lock_project, lock_sequence, owners, pair

LIFECYCLE = {"state_id", "archived_at", "is_draft", "deleted_at"}
MAPPING = {"name", "group", "is_triage", "deleted_at"}
POLICY = POLICY_FIELDS | {"rules_version", "policy_revision"}
IDENTITY = {"identifier", "archived_at", "deleted_at"}
KEY = {"external_source", "external_id"}
GUARDED = {
    "issue": LIFECYCLE | KEY | {"priority", "state_revision", "completed_at", "project_id", "workspace_id"},
    "project": POLICY | IDENTITY | {"workspace_id"},
    "state": MAPPING | {"project_id", "workspace_id"},
    "issuecomment": KEY
    | {
        "atpp_binding",
        "issue_id",
        "project_id",
        "workspace_id",
        "actor_id",
        "access",
        "comment_html",
        "comment_json",
        "deleted_at",
    },
}


def _fields(model, names):
    return {model._meta.get_field(field).attname for field in names}


def _changed(obj, old, fields, kwargs):
    # A full save from a stale model is not an instruction to replace a newer
    # grade/state. Refresh only untouched columns. An explicit update_fields
    # always means intent, including a stale echo.
    requested = kwargs.get("update_fields")
    if requested is not None:
        # The caller may supply a one-shot iterable. Django must see it too.
        kwargs["update_fields"] = tuple(requested)
        requested = _fields(obj, kwargs["update_fields"])
    changed = set()
    for field in fields:
        stored = getattr(old, field)
        if requested is not None and field not in requested:
            setattr(obj, field, stored)
        elif requested is None and field in getattr(obj, "old_values", {}) and not obj.has_changed(field):
            setattr(obj, field, stored)
        elif getattr(obj, field) != stored:
            changed.add(field)
    return changed


def _include(kwargs, *fields):
    if kwargs.get("update_fields") is not None:
        kwargs["update_fields"] = set(kwargs["update_fields"]) | set(fields)


def _load(obj):
    return type(obj).all_objects.using("default").select_for_update(of=("self",)).get(pk=obj.pk)


def bump(project_id):
    from plane.db.models import Project

    Project.objects.filter(pk=project_id).write_policy(policy_revision=F("policy_revision") + 1)


def protect_project(project, kwargs):
    if project._state.adding:
        return
    previous = type(project).all_objects.select_for_update(no_key=True, of=("self",)).get(pk=project.pk)
    if project.workspace_id != previous.workspace_id:
        fail("target_mismatch")
    for field in POLICY:
        setattr(project, field, getattr(previous, field))
    if _changed(project, previous, IDENTITY, kwargs):
        project.policy_revision += 1
        _include(kwargs, "policy_revision")


def _parent(obj, kwargs):
    # The existing soft-delete worker cleans up children after the parent is
    # gone. Only that single-column cleanup may lock a deleted parent.
    cleanup = not obj._state.adding and obj.deleted_at is not None and kwargs.get("update_fields") == ["deleted_at"]
    return lock_project(obj.project_id, cleanup=cleanup)


def protect_state(state, kwargs):
    from plane.db.models import Issue

    project = _parent(state, kwargs)
    if state._state.adding:
        if not state.is_triage and state.group != "triage":
            bump(project.id)
        return
    old = _load(state)
    if old.project_id != project.id:
        fail("target_mismatch")
    changed = _changed(state, old, MAPPING, kwargs)
    if project.deleted_at:
        return
    if "deleted_at" in changed and state.deleted_at:
        # The view's early check may precede an in-flight create or default
        # change. Recheck the locked state after acquiring the project lock.
        if old.default or Issue.objects.filter(state_id=old.pk).exists():
            fail("state_in_use", 409)
    if changed:
        bump(project.id)


def _guard_band(issue, old, project):
    from plane.db.models import BandEvent, IssueAssessment

    assessment = IssueAssessment.objects.select_for_update().filter(issue=issue).first()
    if assessment is None or is_protected():
        return
    if project.priority_mode == "atpp":
        fail("assessment_required", 409)
    actor = get_current_user()
    BandEvent.objects.create(
        issue=issue,
        before=old.priority,
        after=issue.priority,
        revision=assessment.revision,
        actor_id=getattr(actor, "pk", None),
    )
    assessment.review_required = True
    assessment.save(update_fields=["review_required"])


def protect_issue(issue, kwargs):
    from plane.db.models import State

    project = _parent(issue, kwargs)
    if issue._state.adding:
        lock_sequence(project.id)
        issue._ensure_default_state()
        issue.state_revision = 1
        changed = KEY | {"state_id"}
        old = None
    else:
        old = _load(issue)
        if old.project_id != project.id:
            fail("target_mismatch")
        changed = _changed(issue, old, LIFECYCLE | KEY | {"priority", "completed_at"}, kwargs)
        if "state_id" in changed:
            issue._ensure_default_state()
            issue._original_values["state_id"] = old.state_id
            if issue.state_id == old.state_id:
                changed.remove("state_id")
        issue.state_revision = old.state_revision
        if changed & LIFECYCLE:
            if project.priority_mode == "atpp" and not project.deleted_at and not is_protected():
                fail("state_conflict", 409, current_revision=old.state_revision)
            issue.state_revision += 1
            _include(kwargs, "state_revision")
        if "state_id" not in changed:
            issue.completed_at = old.completed_at
            issue._original_values["state_id"] = old.state_id
        if "priority" in changed:
            _guard_band(issue, old, project)
    if changed & LIFECYCLE and not project.deleted_at:
        from .execution_policy import guard

        guard(issue, project)
    if "state_id" in changed and issue.state_id is not None:
        if not State.all_state_objects.filter(pk=issue.state_id, project=project, deleted_at__isnull=True).exists():
            fail("unmapped_state")
    restore = old is not None and old.deleted_at is not None and issue.deleted_at is None
    if changed & KEY or restore:
        identity = pair(issue.external_source, issue.external_id)
        previous = pair(old.external_source, old.external_id) if old else None
        if all(identity) and (restore or identity != previous) and owners(project, *identity, exclude=issue.pk):
            fail("key_conflict", 409)
        issue.external_source, issue.external_id = identity
        if changed & KEY:
            _include(kwargs, *KEY)


def protect_comment(comment, kwargs):
    from plane.db.models import Issue

    project = _parent(comment, kwargs)
    parent = Issue.all_objects.select_for_update().filter(pk=comment.issue_id, project=project).first()
    if not parent:
        fail("target_mismatch")
    source, key = pair(comment.external_source, comment.external_id)
    if not comment._state.adding:
        old = _load(comment)
        if old.issue_id != parent.pk or old.project_id != project.pk:
            fail("target_mismatch")
        if old.atpp_binding or (old.external_id or "").strip().startswith(NOTE_PREFIX):
            # A soft-deleted note still reserves the operation. Do not allow
            # edits to mutate the verified content or revive a stale receipt.
            if comment.deleted_at is None or old.deleted_at is not None:
                fail("reserved_note", 409)
            for field in GUARDED["issuecomment"] - {"deleted_at"}:
                if getattr(old, field) != getattr(comment, field):
                    fail("reserved_note", 409)
            return
    reserved = (key or "").startswith(NOTE_PREFIX)
    if reserved or comment.atpp_binding is not None:
        if not (is_protected() and comment._state.adding and source and reserved and comment.atpp_binding):
            fail("reserved_note", 409)
    comment.external_source, comment.external_id = source, key


def _lock_projects(project_ids, *, creating=False):
    for project_id in sorted(project_ids, key=str):
        lock_project(project_id)
    if creating:
        for project_id in sorted(project_ids, key=convert_uuid_to_integer):
            lock_sequence(project_id)


class GuardedWrites:
    def write_policy(self, **changes):
        if self.model._meta.model_name != "project" or not changes.keys() <= POLICY:
            fail("invalid_input")
        return super().update(**changes)

    def _guarded(self, fields):
        return _fields(self.model, fields) & GUARDED[self.model._meta.model_name]

    @transaction.atomic(using="default")
    def update(self, **changes):
        guarded = self._guarded(changes)
        if not guarded:
            return super().update(**changes)
        if guarded & (POLICY | {"state_revision", "atpp_binding", "project_id", "workspace_id", "issue_id"}):
            fail("protected_field")
        if any(hasattr(value, "resolve_expression") for value in changes.values()):
            fail("unsupported_contract")
        is_project = self.model._meta.model_name == "project"
        ids = dict(self.order_by().values_list("pk", "pk" if is_project else "project_id"))
        _lock_projects(set(ids.values()))
        count = 0
        for obj in self.filter(pk__in=ids).order_by("pk"):
            for field, value in changes.items():
                setattr(obj, field, value)
            obj.save(update_fields=changes.keys())
            count += 1
        return count

    @transaction.atomic(using="default")
    def bulk_update(self, objs, fields, batch_size=None):
        if not self._guarded(fields):
            return super().bulk_update(objs, fields, batch_size=batch_size)
        objects = {obj.pk: obj for obj in objs}
        is_project = self.model._meta.model_name == "project"
        _lock_projects({o.pk if is_project else o.project_id for o in objects.values()})
        keys = list(self.filter(pk__in=objects).order_by("pk").values_list("pk", flat=True))
        for key in keys:
            objects[key].save(update_fields=fields)
        return len(keys)

    @transaction.atomic(using="default")
    def bulk_create(self, objs, *args, **kwargs):
        objs = list(objs)
        name = self.model._meta.model_name
        if not objs or name == "project":
            return super().bulk_create(objs, *args, **kwargs)
        if kwargs.get("update_conflicts"):
            fail("unsupported_contract")
        projects = {obj.project_id for obj in objs}
        _lock_projects(projects, creating=name == "issue")
        if name == "issue":
            from plane.db.models import IssueSequence

            # The sequence reservation must be made here, not by an importer
            # before it takes the locks or in a second transaction afterwards.
            # A skipped insert would leave an ambiguous sequence reservation.
            if kwargs.get("ignore_conflicts") or args:
                fail("unsupported_contract")
            last = dict(
                IssueSequence.objects.filter(project_id__in=projects)
                .order_by()
                .values("project_id")
                .annotate(last=models.Max("sequence"))
                .values_list("project_id", "last")
            )
            seen = set()
            for obj in objs:
                protect_issue(obj, {})
                if obj.workspace_id is not None and obj.workspace_id != obj.project.workspace_id:
                    fail("target_mismatch")
                obj.workspace_id = obj.project.workspace_id
                obj._sync_completed_at({})
                obj.sequence_id = last[obj.project_id] = last.get(obj.project_id, 0) + 1
                identity = (obj.project_id, obj.external_source, obj.external_id)
                if all(identity) and identity in seen:
                    fail("key_conflict", 409)
                seen.add(identity)
            created = super().bulk_create(objs, **kwargs)
            IssueSequence.objects.bulk_create(
                [
                    IssueSequence(
                        issue_id=obj.pk,
                        project_id=obj.project_id,
                        workspace_id=obj.workspace_id,
                        sequence=obj.sequence_id,
                    )
                    for obj in created
                ]
            )
            return created
        elif name == "issuecomment":
            for obj in sorted(objs, key=lambda row: str(row.issue_id)):
                protect_comment(obj, {})
        elif name == "state":
            for project_id in projects:
                bump(project_id)
        return super().bulk_create(objs, *args, **kwargs)


class LiveRows(GuardedWrites, SoftDeletionQuerySet):
    pass


class AllRows(GuardedWrites, models.QuerySet):
    pass


class LiveManager(models.Manager.from_queryset(LiveRows)):
    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


class AllManager(models.Manager.from_queryset(AllRows)):
    pass
