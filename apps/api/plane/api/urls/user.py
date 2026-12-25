# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.urls import path

from plane.api.views.user import UserEndpoint, WorkspaceListEndpoint

urlpatterns = [
    path("workspaces/", WorkspaceListEndpoint.as_view(http_method_names=["get"]), name="my-workspaces"),
    path(
        "users/me/",
        UserEndpoint.as_view(http_method_names=["get"]),
        name="users",
    ),
]
