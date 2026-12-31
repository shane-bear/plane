# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Third party imports
from rest_framework import status
from rest_framework.response import Response
from drf_spectacular.utils import extend_schema, OpenApiResponse

# Module imports
from plane.api.serializers import UserLiteSerializer, WorkspaceLiteSerializer
from plane.api.views.base import BaseAPIView
from plane.db.models import APIToken, User, Workspace, WorkspaceMember
from plane.utils.openapi.decorators import user_docs
from plane.utils.openapi import CURSOR_PARAMETER, PER_PAGE_PARAMETER, USER_EXAMPLE, create_paginated_response


class UserEndpoint(BaseAPIView):
    atpp_endpoint = True
    serializer_class = UserLiteSerializer
    model = User

    @user_docs(
        operation_id="get_current_user",
        summary="Get current user",
        description="Retrieve the authenticated user's profile information including basic details.",
        responses={
            200: OpenApiResponse(
                description="Current user profile",
                response=UserLiteSerializer,
                examples=[USER_EXAMPLE],
            ),
        },
    )
    def get(self, request):
        """Get current user

        Retrieve the authenticated user's profile information including basic details.
        Returns user data based on the current authentication context.
        """
        serializer = UserLiteSerializer(request.user, context={"request": request})
        return Response(serializer.data, status=status.HTTP_200_OK)


class WorkspaceListEndpoint(BaseAPIView):
    serializer_class = WorkspaceLiteSerializer
    model = Workspace

    @extend_schema(
        operation_id="list_my_workspaces",
        summary="List workspaces where the API key owner has an active membership",
        tags=["Workspaces"],
        parameters=[CURSOR_PARAMETER, PER_PAGE_PARAMETER],
        responses={200: create_paginated_response(WorkspaceLiteSerializer, "PaginatedWorkspaceList")},
    )
    def get(self, request):
        memberships = WorkspaceMember.objects.filter(member=request.user, is_active=True)
        scope = APIToken.objects.values_list("workspace_id", flat=True).get(token=request.auth, user=request.user)
        if scope is not None:
            memberships = memberships.filter(workspace_id=scope)
        workspaces = Workspace.objects.filter(pk__in=memberships.values("workspace_id")).order_by("slug", "id")
        return self.paginate(
            request=request,
            queryset=workspaces,
            on_results=lambda page: WorkspaceLiteSerializer(page, many=True).data,
        )
