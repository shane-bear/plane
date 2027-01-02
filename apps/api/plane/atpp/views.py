# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""One set of handlers, with distinct session and API-key entry points."""

from django.urls import path
from rest_framework.response import Response

from plane.api.views.base import BaseAPIView
from plane.authentication.session import BaseSessionAuthentication

from .access import discovery, scoped, update_policy
from .core import fail, require_capability
from .execution import execution


class ContractView(BaseAPIView):
    atpp_endpoint = True
    use_read_replica = False
    resource = None
    web = False

    def get(self, request, slug, project_id, pk=None):
        from . import changes, reads

        operation = "history" if self.resource == "history" else "read"
        project = scoped(request, slug, project_id, operation)
        if self.resource == "policy":
            return Response(discovery(request, project))
        if self.resource == "execution":
            return execution(request, project, pk)
        if self.resource == "states":
            return reads.states(request, project)
        if self.resource == "comments":
            return changes.notes(request, project, pk)
        require_capability(project, operation)
        if self.resource == "history":
            return reads.stream(request, project, pk, "history")
        if pk:
            return reads.detail(request, project, pk)
        return reads.items(request, project)

    def post(self, request, slug, project_id, pk=None):
        from . import changes

        if request.query_params:
            fail("invalid_input")
        note = self.resource == "comments"
        project = scoped(request, slug, project_id, "transition_note" if note else "create")
        if note:
            return changes.notes(request, project, pk)
        return changes.create(request, project, web=self.web)

    def patch(self, request, slug, project_id, pk=None):
        from . import changes

        if request.query_params or not isinstance(request.data, dict):
            fail("invalid_input")
        if self.resource == "policy":
            return update_policy(request, scoped(request, slug, project_id, "policy"))
        if self.resource == "execution":
            return execution(request, scoped(request, slug, project_id, "history"), pk)
        operation = "regrade" if "atpp" in request.data else "state_cas"
        return changes.update(request, scoped(request, slug, project_id, operation), pk)


class WebContractView(ContractView):
    authentication_classes = [BaseSessionAuthentication]
    web = True

    def get_throttles(self):
        # Never use an API-key throttle for a session-authenticated request.
        return []


def routes(view):
    root = "workspaces/<str:slug>/projects/<uuid:project_id>/atpp/v1/"

    def route(part, resource, *methods):
        return path(root + part, view.as_view(resource=resource, http_method_names=[*methods, "options"]))

    patterns = [route("policy/", "policy", "get", "patch"), route("states/", "states", "get")]
    for alias in ("issues", "work-items"):
        item = alias + "/<uuid:pk>/"
        patterns.extend(
            [
                route(alias + "/", "items", "get", "post"),
                route(item, "item", "get", "patch"),
                route(item + "comments/", "comments", "get", "post"),
                route(alias + "/<str:pk>/execution/", "execution", "get", "patch"),
                route(item + "history/", "history", "get"),
            ]
        )
    return patterns
