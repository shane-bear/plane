# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""
Contract tests for external API key authentication.

End-to-end proof that an API key cannot be used to access the API once the
owning user account has been deactivated.
"""

import pytest
from rest_framework import status

from plane.db.models import Workspace, WorkspaceMember


@pytest.mark.contract
class TestAPIKeyAuthenticationContract:
    """Test API key authentication behaviour against a live endpoint."""

    USERS_ME_URL = "/api/v1/users/me/"

    @pytest.mark.django_db
    def test_workspace_discovery(self, api_key_client, api_token, create_user, workspace):
        url = "/api/v1/workspaces/"
        other = Workspace.objects.create(name="Other", slug="other", owner=create_user)
        membership = WorkspaceMember.objects.create(workspace=other, member=create_user, role=15, is_active=False)
        page = api_key_client.get(url).json()
        assert page["results"] == [{"name": workspace.name, "slug": workspace.slug, "id": str(workspace.pk)}]
        membership.is_active = True
        membership.save()
        assert api_key_client.get(url, {"per_page": 1}).json()["total_count"] == 2
        api_token.workspace = other
        api_token.save()
        scoped = api_key_client.get(url).json()
        assert [row["slug"] for row in scoped["results"]] == [other.slug]
        assert api_key_client.post(url, {}, format="json").status_code == 405

    def test_unauthenticated_workspace_list(self, api_client):
        assert api_client.get("/api/v1/workspaces/").status_code in (401, 403)

    @pytest.mark.django_db
    def test_active_user_can_access_with_api_key(self, api_key_client):
        response = api_key_client.get(self.USERS_ME_URL)

        assert response.status_code == status.HTTP_200_OK

    @pytest.mark.django_db
    def test_deactivated_user_cannot_access_with_api_key(
        self, api_key_client, create_user
    ):
        # The account is disabled after the API key was generated.
        create_user.is_active = False
        create_user.save()

        response = api_key_client.get(self.USERS_ME_URL)

        # Access is denied once the account is deactivated. APIKeyAuthentication
        # does not set a WWW-Authenticate header, so DRF surfaces the
        # AuthenticationFailed as 403 Forbidden rather than 401.
        assert response.status_code in (
            status.HTTP_401_UNAUTHORIZED,
            status.HTTP_403_FORBIDDEN,
        )
