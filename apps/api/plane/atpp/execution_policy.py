# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Project-owner supplied grants. No implicit activation on existing tickets."""

from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from django.db import transaction
from django.db.models import F

from plane.db.models import ExecutionPolicy, Issue, Project, ProjectMember, State, WorkspaceMember
from plane.db.models.project import ROLE

from .core import check_revision, fail, lock_project, require_capability, require_keys

STATES = {
    "Backlog": "backlog",
    "Submitted": "backlog",
    "Open": "unstarted",
    "Reopen": "unstarted",
    "In Progress": "started",
    "In Review": "started",
    "In Playtest": "started",
    "Done": "completed",
    "Closed": "cancelled",
}
_writing = ContextVar("execution_write", default=None)


@contextmanager
def transition(issue):
    token = _writing.set(issue)
    try:
        yield
    finally:
        _writing.reset(token)


def guard(issue, project):
    if _writing.get() is not issue and ExecutionPolicy.objects.using("default").filter(project=project).exists():
        fail("execution_required", 409)


def catalog(project):
    rows = list(
        State.objects.using("default").filter(project=project, workspace_id=project.workspace_id, is_triage=False)
    )
    if len(rows) != len(STATES) or {s.name: s.group for s in rows} != STATES:
        fail("unmapped_state", 409)
    return {s.name: str(s.pk) for s in rows}


def members(project, ids):
    workspace = (
        WorkspaceMember.objects.using("default")
        .filter(workspace_id=project.workspace_id, is_active=True)
        .values("member_id")
    )
    return set(
        map(
            str,
            ProjectMember.objects.using("default")
            .filter(
                project=project,
                workspace_id=project.workspace_id,
                is_active=True,
                member__is_active=True,
                role__gte=ROLE.MEMBER.value,
                member_id__in=workspace,
            )
            .filter(member_id__in=ids)
            .values_list("member_id", flat=True),
        )
    )


def validate(roster, project):
    fields = {"owner", "producer", "pm", "people", "workers", "signers", "max_rounds", "human_only"}
    require_keys(roster, fields, fields)
    for key in ("people", "workers", "signers"):
        if not isinstance(roster[key], list) or not all(isinstance(x, str) for x in roster[key]):
            fail("invalid_input")
    owner, producer, pm = (roster[k] for k in ("owner", "producer", "pm"))
    if not all(isinstance(x, str) for x in (owner, producer, pm)) or owner not in roster["people"] or producer == pm:
        fail("invalid_input")
    if not set(roster["signers"]) <= set(roster["people"]) or pm in roster["signers"]:
        fail("invalid_input")
    if type(roster["max_rounds"]) is not int or roster["max_rounds"] < 1 or type(roster["human_only"]) is not bool:
        fail("invalid_input")
    ids = {owner, producer, pm, *roster["people"], *roster["workers"]}
    try:
        if any(str(UUID(x)) != x for x in ids) or members(project, ids) != ids:
            fail("invalid_member")
    except ValueError:
        fail("invalid_member")


@transaction.atomic(using="default")
def configure(project_id, revision, roster, decision_ref):
    project = lock_project(project_id)
    require_capability(project, "create")
    check_revision(revision, project.policy_revision, "policy_conflict")
    if not decision_ref.strip() or project.archived_at:
        fail("invalid_input")
    validate(roster, project)
    states = catalog(project)
    if (
        not ExecutionPolicy.objects.filter(project=project).exists()
        and Issue.all_objects.filter(project=project).exists()
    ):
        fail("empty_project_required", 409)
    ExecutionPolicy.objects.update_or_create(
        project=project, defaults={"roster": roster, "states": states, "decision_ref": decision_ref}
    )
    Project.objects.filter(pk=project.pk).write_policy(policy_revision=F("policy_revision") + 1)


def authorize_create(project, actor, state):
    policy = ExecutionPolicy.objects.filter(project=project).first()
    if not policy:
        return
    if catalog(project) != policy.states:
        fail("unmapped_state", 409)
    r = policy.roster
    if not (
        state.name == "Submitted"
        and actor in {*r["people"], *r["workers"], r["producer"], r["pm"]}
        or state.name == "Backlog"
        and actor in r["people"]
    ):
        fail("not_authorized", 403)
