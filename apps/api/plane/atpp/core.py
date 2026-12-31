# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Common validation, authorization-independent invariants and lock order."""

from contextlib import contextmanager
from contextvars import ContextVar

from django.db import connection, models
from django.db.models.functions import Collate
from rest_framework.exceptions import APIException

from plane.utils.uuid import convert_uuid_to_integer

PRIMARY = "atpp-v1-primary"
NOTE_PREFIX = "atpp-note:v1:"
CAPABILITIES = ("read", "stable", "filter", "history", "create", "regrade", "state_cas", "transition_note")
POLICY_FIELDS = frozenset(("priority_mode", "development_phase", "phase_ref", "atpp_ideas"))
RULES = "ATPP-1.1"


def fail(code, status=400, **details):
    error = APIException(code)
    error.status_code = status
    # Don't coerce numeric revision guards to DRF ErrorDetail strings.
    error.detail = {"code": code, **details}
    raise error


def require_keys(data, allowed, required=()):
    if not isinstance(data, dict) or not data or data.keys() - set(allowed) or set(required) - data.keys():
        fail("invalid_input")


def check_revision(value, current, code):
    if type(value) is not int or value < 0:
        fail("invalid_revision")
    if value != current:
        fail(code, 409, expected_revision=value, current_revision=current)


def project_contract(project):
    enabled = project.priority_mode == "atpp" and project.rules_version == RULES and not project.archived_at
    features = list(CAPABILITIES) if enabled else []
    if enabled and project.atpp_ideas:
        features.append("idea")
    return {
        "priority_mode": project.priority_mode,
        "atpp_contract": {
            "schema": 1,
            "rules_version": project.rules_version,
            "development_phase": project.development_phase,
            "phase_ref": project.phase_ref,
            "policy_revision": project.policy_revision,
            "capabilities": features,
        },
    }


def require_capability(project, name):
    if name not in project_contract(project)["atpp_contract"]["capabilities"]:
        fail("unsupported_contract")


def lock_project(project_id, slug=None, *, cleanup=False):
    from plane.db.models import Project

    manager = Project.all_objects if cleanup else Project.objects
    projects = manager.using("default").select_for_update(no_key=True, of=("self",))
    if slug is not None:
        projects = projects.filter(workspace__slug=slug, archived_at__isnull=True)
    try:
        return projects.get(pk=project_id)
    except Project.DoesNotExist:
        fail("not_found", 404)


def lock_sequence(project_id):
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [convert_uuid_to_integer(project_id)])


def pair(source, external_id, *, required=False):
    if type(external_id) is int:
        external_id = str(external_id)

    def normalize(part):
        if part is not None and not isinstance(part, str):
            fail("invalid_external_key")
        part = part.strip() or None if part is not None else None
        if (required and not part) or (part and (len(part) > 255 or "\x00" in part)):
            fail("invalid_external_key")
        return part

    return normalize(source), normalize(external_id)


# btrim(text) alone removes only ASCII spaces. Supply Python str.strip's set so
# historic tabs and Unicode whitespace compare identically to incoming values.
_STRIP = (
    "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
    + "".join(map(chr, range(0x2000, 0x200B)))
    + "\u2028\u2029\u202f\u205f\u3000"
)


def normalized(field):
    return Collate(models.Func(field, models.Value(_STRIP), function="BTRIM", output_field=models.TextField()), "C")


def owners(project, source, external_id, exclude=None):
    from plane.db.models import Issue

    source, key = pair(source, external_id, required=True)
    rows = Issue.all_objects.using("default").filter(project_id=project.id, workspace_id=project.workspace_id)
    if exclude is not None:
        rows = rows.exclude(pk=exclude)
    rows = rows.alias(producer=normalized("external_source"), identity=normalized("external_id"))
    return list(rows.filter(producer=source, identity=key).order_by("pk")[:2])


# Only for the narrow save inside a validated, locked transaction. Never set
# this on an entire view: nested legacy writers must still receive the guards.
_is_protected = ContextVar("atpp_protected_save", default=False)


def is_protected():
    return _is_protected.get()


@contextmanager
def trusted_write():
    if not connection.in_atomic_block:
        raise RuntimeError("Protected writes require a primary transaction")
    token = _is_protected.set(True)
    try:
        yield
    finally:
        _is_protected.reset(token)
