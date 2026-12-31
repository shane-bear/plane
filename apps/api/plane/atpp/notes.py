# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Reserved transition notes. Call the database helpers under the parent issue lock."""

from hashlib import sha256
from typing import Any
from uuid import UUID

from django.db import IntegrityError
from rest_framework.request import Request
from rest_framework.response import Response

from plane.db.models import Issue, IssueComment
from plane.utils.content_validator import validate_html_content
from plane.utils.html_processor import strip_tags

from .core import NOTE_PREFIX, fail, normalized, pair, trusted_write
from .events import publish
from .reads import can_read_internal

GUARDS = {"if_policy_revision", "if_state_revision", "if_state", "state"}
IDENTITY = {"external_source", "external_id"}


def identity(data: dict) -> tuple[str, str]:
    source, key = pair(data.get("external_source"), data.get("external_id"), required=True)
    try:
        operation = UUID(key.removeprefix(NOTE_PREFIX))
    except ValueError:
        fail("invalid_input", field="external_id")
    if key != NOTE_PREFIX + str(operation):
        fail("invalid_input", field="external_id")
    return source, key


def sanitize(data: dict) -> str:
    if data["access"] not in ("INTERNAL", "EXTERNAL"):
        fail("invalid_input", field="access")
    html = data["comment_html"]
    if not isinstance(html, str) or not html.strip() or "\x00" in html:
        fail("invalid_input", field="comment_html")
    valid, _, saved = validate_html_content(html)
    if not valid or not saved or not strip_tags(saved).strip():
        fail("invalid_input", field="comment_html")
    return saved


def _matches(issue: Issue, source: str, key: str) -> list[IssueComment]:
    # Include deleted and unnormalized legacy claims before checking visibility.
    return list(
        IssueComment.all_objects.using("default")
        .select_for_update()
        .filter(issue=issue)
        .alias(source=normalized("external_source"), key=normalized("external_id"))
        .filter(source=source, key=key)
        .order_by("id")[:2]
    )


def _binding(note: IssueComment, guards: dict) -> dict[str, Any]:
    # Do not duplicate the HTML in a second history store; a later edit cannot
    # authorize a transition, even if the original guards are still current.
    return {
        **guards,
        "actor": str(note.actor_id),
        "issue": str(note.issue_id),
        "project": str(note.project_id),
        "workspace": str(note.workspace_id),
        "external_source": note.external_source,
        "external_id": note.external_id,
        "access": note.access,
        "html_sha256": sha256(note.comment_html.encode()).hexdigest(),
    }


def _visible(request: Request, issue: Issue, note: IssueComment) -> bool:
    return (
        note.deleted_at is None
        and note.project_id == issue.project_id
        and note.workspace_id == issue.workspace_id
        and (note.access == "EXTERNAL" or (note.access == "INTERNAL" and can_read_internal(request, issue.project)))
    )


def _response(note: IssueComment, guards: dict, status: int) -> Response:
    return Response(
        {
            "id": str(note.pk),
            "issue": str(note.issue_id),
            "actor": str(note.actor_id),
            "external_source": note.external_source,
            "external_id": note.external_id,
            "comment_html": note.comment_html,
            "access": note.access,
            "binding": guards,
        },
        status=status,
    )


def read_note(request: Request, issue: Issue, source: str, key: str) -> Response:
    matches = _matches(issue, source, key)
    if len(matches) > 1:
        fail("key_conflict", 409)
    if not matches or not _visible(request, issue, matches[0]):
        fail("not_found", 404)
    note = matches[0]
    if not isinstance(note.atpp_binding, dict) or not GUARDS.issubset(note.atpp_binding):
        fail("not_found", 404)
    guards = {field: note.atpp_binding[field] for field in GUARDS}
    if note.edited_at or note.atpp_binding != _binding(note, guards):
        fail("state_conflict", 409)
    return _response(note, guards, 200)


def new_note(request: Request, issue: Issue, source: str, key: str, guards: dict, html: str) -> Response:
    if request.data["access"] == "INTERNAL" and not can_read_internal(request, issue.project):
        fail("not_authorized", 403)
    if _matches(issue, source, key):
        fail("key_conflict", 409)
    note = IssueComment(
        issue=issue,
        workspace_id=issue.workspace_id,
        project=issue.project,
        actor=request.user,
        created_by=request.user,
        external_source=source,
        external_id=key,
        comment_html=html,
        access=request.data["access"],
    )
    note.atpp_binding = _binding(note, guards)
    try:
        with trusted_write():
            note.save(using="default", disable_auto_set_user=True)
    except IntegrityError as error:
        if getattr(getattr(error.__cause__, "diag", None), "constraint_name", None) == "atpp_note_key_unique":
            fail("key_conflict", 409)
        raise
    publish(
        issue,
        request.user,
        note.pk,
        verb="created",
        field="comment",
        comment="created a comment",
        new_value=note.comment_html,
        new_identifier=note.pk,
        issue_comment_id=note.pk,
    )
    return _response(note, guards, 201)


def verify_note(request: Request, issue: Issue, note_id: UUID, guards: dict) -> None:
    # Resolve the key under the parent lock first; lock all candidate comments
    # together in UUID order, including pre-existing ambiguous claims.
    key = (
        IssueComment.all_objects.using("default")
        .filter(issue=issue, pk=note_id, external_id__startswith=NOTE_PREFIX)
        .values_list("external_source", "external_id")
        .first()
    )
    if not key or not key[0]:
        fail("state_conflict", 409)
    matches = _matches(issue, *key)
    if len(matches) > 1:
        fail("key_conflict", 409)
    if not matches or matches[0].pk != note_id:
        fail("state_conflict", 409)
    note = matches[0]
    if (
        note.actor_id != request.user.pk
        or not _visible(request, issue, note)
        or note.edited_at
        or note.atpp_binding != _binding(note, guards)
    ):
        fail("state_conflict", 409)
