# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""
Unit tests for APITokenLogMiddleware.

Covers the credential-hygiene guarantees of the external API request logger:
- the raw API key is never persisted (a non-reversible hash is stored instead)
- sensitive request headers are redacted before being logged
"""

import hashlib
import hmac
from unittest.mock import Mock, patch

import pytest
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.http import HttpResponse
from django.test import RequestFactory
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response

from plane.middleware.logger import APITokenLogMiddleware, logged_path


@pytest.fixture
def request_factory():
    return RequestFactory()


@pytest.fixture
def middleware():
    return APITokenLogMiddleware(Mock(return_value=HttpResponse(b"{}")))


@pytest.mark.unit
class TestAPITokenLogMiddleware:
    API_KEY = "plane_api_supersecretvalue"
    AUTHORIZATION = "Bearer secret-bearer-token"
    COOKIE = "sessionid=secret-session-value"

    def _captured_log_data(self, middleware, request_factory):
        request = request_factory.get(
            "/api/v1/workspaces/",
            HTTP_X_API_KEY=self.API_KEY,
            HTTP_AUTHORIZATION=self.AUTHORIZATION,
            HTTP_COOKIE=self.COOKIE,
        )
        request.user = AnonymousUser()
        request.api_key_authenticated = True
        response = HttpResponse(b"{}")
        with patch("plane.middleware.logger.process_logs") as process_logs:
            middleware.process_request(request, response, request_body=b"")
            assert process_logs.delay.called
            return process_logs.delay.call_args.kwargs["log_data"]

    def test_token_identifier_is_hashed_not_plaintext(self, middleware, request_factory):
        log_data = self._captured_log_data(middleware, request_factory)

        expected_hash = hmac.new(
            settings.SECRET_KEY.encode(), self.API_KEY.encode(), hashlib.sha256
        ).hexdigest()
        assert log_data["token_identifier"] == expected_hash
        assert self.API_KEY not in log_data["token_identifier"]

    def test_sensitive_headers_are_redacted(self, middleware, request_factory):
        log_data = self._captured_log_data(middleware, request_factory)

        # None of the sensitive header values may appear in the logged headers.
        assert self.API_KEY not in log_data["headers"]
        assert self.AUTHORIZATION not in log_data["headers"]
        assert self.COOKIE not in log_data["headers"]
        assert "[REDACTED]" in log_data["headers"]

    @pytest.mark.parametrize(
        "query",
        [
            "pagination=stable",
            "pagination=stable&cursor=sc1.in",
            "pagination=stable&cursor=%20sc1.in",
            "cursor=sc1.in",
            "cursor=%20sc1.in&cursor=2:1:0",
        ],
    )
    def test_stable_bookmarks_not_logged(self, middleware, request_factory, query):
        request = request_factory.get("/api/v1/issues/?" + query, HTTP_X_API_KEY=self.API_KEY)
        request.api_key_authenticated = True
        response = Response({"pagination": "stable", "next_cursor": "sc1.out"} if "stable" in query else {})
        response.accepted_renderer = JSONRenderer()
        response.accepted_media_type = "application/json"
        response.renderer_context = {}
        response.render()
        with patch("plane.middleware.logger.process_logs") as logs:
            middleware.process_request(request, response, request_body=b"")
            assert "sc1." not in str(logs.delay.call_args.kwargs["log_data"])
        assert "sc1." not in logged_path(request)
        assert "cursor=2:1:0" in logged_path(request_factory.get("/api/v1/issues/?cursor=2:1:0"))

    @pytest.mark.parametrize("method", ["get", "post"])
    def test_query_flag_alone_does_not_suppress_activity(self, middleware, request_factory, method):
        request = getattr(request_factory, method)("/api/v1/projects/?pagination=stable", HTTP_X_API_KEY=self.API_KEY)
        request.api_key_authenticated = True
        with patch("plane.middleware.logger.process_logs") as logs:
            middleware.process_request(request, HttpResponse(b'{"id":1}'), request_body=b"")
            assert logs.delay.call_args.kwargs["log_data"]["response_body"] == '{"id":1}'

    def test_no_log_without_api_key(self, middleware, request_factory):
        request = request_factory.get("/api/v1/workspaces/")
        request.user = AnonymousUser()
        with patch("plane.middleware.logger.process_logs") as process_logs:
            middleware.process_request(request, HttpResponse(b"{}"), request_body=b"")
            assert not process_logs.delay.called
