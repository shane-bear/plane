# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Primary-only HTTP. No redirects, cookies, environment proxies or write retries."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import urlencode, urlsplit

from .config import Binding, Data, Problem, canonical, decode, require, text

MARKER = "atpp-v1-primary"
ERRORS = {
    "revision_conflict",
    "policy_conflict",
    "state_conflict",
    "review_required",
    "key_conflict",
    "not_authorized",
    "unsupported_contract",
    "invalid_input",
    "validation_error",
    "unmapped_state",
    "projection_incomplete",
    "invalid_cursor",
    "invalid_filter",
    "target_mismatch",
    "not_found",
    "scan_incomplete",
    "invalid_query",
    "invalid_revision",
    "invalid_external_key",
    "invalid_assessment",
    "phase_mismatch",
}
INPUTS = {
    "name",
    "state",
    "atpp",
    "kind",
    "severity",
    "probability",
    "task_anchor",
    "evidence",
    "tr",
    "setup",
    "successes",
    "attempts",
    "revision",
    "environment",
    "change_reason",
    "needed_evidence",
    "decision_ref",
    "requirement_ref",
    "direct_requirement",
    "subtype",
    "rationale",
    "smoke_block",
    "smoke_ref",
    "confirm_review",
    "if_policy_revision",
    "if_state_revision",
    "if_state",
    "if_note_id",
    "external_source",
    "external_id",
    "access",
    "comment_html",
}


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict[str, str]
    data: Data | None


Transport = Callable[[str, str, dict[str, str], Data | None, float], Response]


def request(method: str, url: str, headers: dict[str, str], body: Data | None, timeout: float) -> Response:
    parts = urlsplit(url)
    connection = (HTTPSConnection if parts.scheme == "https" else HTTPConnection)(parts.netloc, timeout=timeout)
    try:
        path = parts.path + ("?" + parts.query if parts.query else "")
        connection.request(method, path, canonical(body).encode() if body is not None else None, headers)
        response = connection.getresponse()
        try:
            obj = decode(response.read())
        except Problem:
            obj = None
        return Response(response.status, dict(response.getheaders()), obj)
    finally:
        connection.close()


def rejection(response: Response) -> Problem:
    status = response.status
    data = response.data or {}
    code = data.get("code")
    if not isinstance(code, str) or code not in ERRORS:
        code = {
            400: "invalid_input",
            401: "not_authorized",
            403: "not_authorized",
            404: "not_found",
            405: "unsupported_contract",
            409: "conflict",
            429: "rate_limited",
        }.get(status, "http_error")
    details: Data = {"http_status": status}
    if code in ("revision_conflict", "policy_conflict", "state_conflict"):
        for name in ("expected_revision", "current_revision"):
            value = data.get(name)
            if type(value) is int and value >= 0:
                details[name] = value
    if status == 400:
        field = data.get("field")
        if text(field) and all(f in INPUTS for f in field.split(".")):
            details["field"] = field
    return Problem(code, **details)


def retry_after(value: str) -> float:
    if value.isdecimal():
        return float(value)
    try:
        return parsedate_to_datetime(value).timestamp() - time.time()
    except (ValueError, TypeError, OverflowError):
        return 0


class Wire:
    def __init__(self, binding: Binding, transport: Transport):
        binding.validate()
        self.origin = binding.origin
        self._token = binding.credential()
        require(text(self._token) and self._token.isascii() and self._token.isprintable(), "identity_mismatch")
        self.transport = transport

    def get(
        self,
        path: str,
        query: Data | None = None,
        *,
        behind: Callable[[Data], bool] | None = None,
        allow_legacy: bool = False,
    ) -> Data:
        return self._send("GET", path + ("?" + urlencode(query) if query else ""), None, behind, allow_legacy)

    def change(self, method: str, path: str, data: Data) -> Data:
        return self._send(method, path, data, None, False)

    def _send(
        self, method: str, path: str, data: Data | None, behind: Callable[[Data], bool] | None, allow_legacy: bool
    ) -> Data:
        deadline = time.monotonic() + 10
        reading = method == "GET"
        headers = {
            "Plane-Read": MARKER,
            "X-API-Key": self._token,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Cache-Control": "no-cache, no-store",
        }
        for pause in (0.25, 1.0, None):
            delay = 0.0
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                response = self.transport(method, f"{self.origin}/api/v1/{path}", headers.copy(), data, remaining)
            except (OSError, HTTPException):
                response = None
            if time.monotonic() >= deadline:
                raise Problem("read_unavailable" if reading else "write_unconfirmed")
            if response is not None:
                meta = {k.lower(): v for k, v in response.headers.items()}
                marked = meta.get("plane-read") == MARKER
                status = response.status
                if status not in (408, 425, 429, 500, 502, 503, 504):
                    if not marked and not (reading and allow_legacy and status == 200):
                        raise Problem("unsupported_contract" if reading else "write_unconfirmed")
                    if status == (201 if method == "POST" else 200):
                        require(
                            isinstance(response.data, dict), "projection_incomplete" if reading else "write_unconfirmed"
                        )
                        if not behind or not behind(response.data):
                            return response.data
                    elif reading or (marked and status in (400, 401, 403, 404, 405, 409, 422)):
                        raise rejection(response)
                delay = retry_after(meta.get("retry-after", ""))
            if not reading:
                raise Problem("write_unconfirmed")
            if pause is None or max(pause, delay) >= deadline - time.monotonic():
                break
            time.sleep(max(pause, delay))
        raise Problem("read_unavailable")
