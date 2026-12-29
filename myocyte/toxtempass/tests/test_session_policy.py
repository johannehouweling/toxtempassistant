"""Browser session and sensitive-action acceptance checks (#396)."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from toxtempass.models import PersonalMcpGrant, WorkspaceApiToken
from toxtempass.tests.fixtures.factories import PersonFactory, WorkspaceFactory

pytestmark = pytest.mark.django_db
PASSWORD = "Synthetic account passphrase 396!"


def test_shortest_role_wins_and_demotion_does_not_extend_login(client):
    user = PersonFactory()
    client.force_login(user)
    started = datetime.fromisoformat(client.session["tta_login_at"])
    page = reverse("mfa_index")
    WorkspaceFactory().memberships.create(user=user, role="member")
    WorkspaceFactory().memberships.create(user=user, role="admin")
    for staff, superuser, hours in [
        (False, False, 24),
        (True, False, 12),
        (True, True, 8),
        (False, False, 8),
    ]:
        user.is_staff, user.is_superuser = staff, superuser
        user.save(update_fields=["is_staff", "is_superuser"])
        assert client.get(page).status_code == 200
        assert client.session.get_expiry_date() == started + timedelta(hours=hours)
    with patch.object(timezone, "now", return_value=started + timedelta(hours=8)):
        assert client.get(page).status_code == 302


def test_pre_upgrade_session_requires_new_login(client):
    client.force_login(PersonFactory())
    session = client.session
    del session["tta_login_at"]
    session.save()
    assert client.get(reverse("mfa_index")).url.startswith(reverse("login"))
    assert "_auth_user_id" not in client.session


def test_sign_out_other_browser_keeps_current_session(client):
    user = PersonFactory(email="sessions@example.org")
    user.set_password(PASSWORD)
    user.save()
    other = Client()
    for browser in (client, other):
        assert browser.post(
            reverse("login"), {"username": user.email, "password": PASSWORD}
        ).json()["success"]
    url = reverse("usersessions_list")
    assert client.get(url).context["session_count"] == 2
    client.post(url)
    assert client.get(url).context["session_count"] == 1
    assert other.get(url).status_code == 302


def test_sensitive_action_boundary_revocation_and_explicit_retry(client):
    user = PersonFactory()
    user.set_password(PASSWORD)
    user.save()
    workspace = WorkspaceFactory(owner=user)
    client.force_login(user)
    started = datetime.fromisoformat(client.session["tta_login_at"])
    mcp = reverse("mcp_account") + "?storage=session"
    create = reverse("workspace_token_create", args=[workspace.pk])
    with patch.object(timezone, "now", return_value=started + timedelta(seconds=899)):
        assert client.get(reverse("orcid_login")).status_code == 200
        assert client.post(mcp, {"action": "issue"}).status_code == 200
        assert client.post(create, {"name": "Example"}).json()["success"]
    token = WorkspaceApiToken.objects.get(workspace=workspace)
    with patch.object(timezone, "now", return_value=started + timedelta(seconds=900)):
        assert client.get(reverse("orcid_login")).url.startswith(
            reverse("account_reauthenticate")
        )
        assert client.post(mcp, {"action": "issue"}).status_code == 401
        assert client.post(create, {"name": "Second"}).status_code == 401
        assert client.post(mcp, {"action": "revoke"}).status_code == 200
        assert (
            client.post(
                reverse("workspace_token_revoke", args=[workspace.pk, token.pk])
            ).status_code
            == 200
        )
        client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
        assert not PersonalMcpGrant.objects.filter(user=user).exists()
        assert not WorkspaceApiToken.objects.filter(name="Second").exists()
        assert client.post(mcp, {"action": "issue", "hours": 24}).status_code == 400
        assert client.post(mcp, {"action": "issue", "hours": 12}).status_code == 200
