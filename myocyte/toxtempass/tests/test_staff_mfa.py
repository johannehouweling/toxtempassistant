"""Privileged enrollment and factor continuity (#395)."""

import pytest
from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes
from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret
from django.urls import reverse

from toxtempass import config
from toxtempass.tests.fixtures.factories import AdminFactory, PersonFactory

pytestmark = pytest.mark.django_db
PASSWORD = "Staff enrollment example 395!"


def test_user_admin_shows_roles_and_actual_signin_connections(client):
    from bs4 import BeautifulSoup

    admin = AdminFactory(orcid_id="0000-0002-1825-0097")
    admin.socialaccount_set.create(provider="orcid", uid=admin.orcid_id)
    researcher = PersonFactory(orcid_id="0000-0001-5109-3700")
    client.force_login(admin)
    response = client.get(reverse("admin:toxtempass_person_changelist"))
    assert response.status_code == 200
    page = BeautifulSoup(response.content, "html.parser")
    rows = {
        row.select_one(".field-email").text: row
        for row in page.select("#result_list tbody tr")
    }
    for column in ("is_staff", "is_superuser", "orcid_signin", "mfa_enrolled"):
        assert rows[admin.email].select_one(f".field-{column} img")["alt"] == "True"
        assert rows[researcher.email].select_one(f".field-{column} img")["alt"] == "False"


@pytest.fixture
def staff(monkeypatch):
    monkeypatch.setattr(config, "_staff_mfa_required", True)
    user = PersonFactory(is_staff=True, email="staff@example.org")
    user.set_password(PASSWORD)
    user.save()
    TOTP.activate(user, generate_totp_secret())
    return user


def challenge(client, user, password=PASSWORD):
    result = client.post(reverse("login"), {"username": user.email, "password": password})
    assert result.json()["redirect_url"] == reverse("mfa_authenticate")
    assert "_auth_user_id" not in client.session
    return reverse("mfa_authenticate")


def test_staff_recovery_code_is_single_use_and_replacement_retires_old_set(client, staff):
    codes = RecoveryCodes.activate(staff).get_unused_codes()
    client.post(challenge(client, staff), {"code": codes[0]})
    assert client.get(reverse("admin:index")).status_code == 200
    client.logout()
    url = challenge(client, staff)
    client.post(url, {"code": codes[0]})
    assert "_auth_user_id" not in client.session
    client.post(url, {"code": codes[1]})
    client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
    client.post(reverse("mfa_deactivate_totp"))
    assert staff.authenticator_set.filter(type="totp").exists()
    result = client.post(reverse("mfa_generate_recovery_codes"))
    assert result.url == reverse("mfa_view_recovery_codes")
    replacement = client.get(result.url).context["unused_codes"]
    client.logout()
    url = challenge(client, staff)
    client.post(url, {"code": codes[2]})
    assert "_auth_user_id" not in client.session
    client.post(url, {"code": replacement[0]})
    assert client.get(reverse("admin:index")).status_code == 200


def test_password_reset_keeps_staff_mfa(client, staff, mailoutbox):
    client.post(reverse("password_reset"), {"email": staff.email})
    link = next(
        line.strip()
        for line in mailoutbox[0].body.splitlines()
        if "/password-reset/confirm/" in line
    )
    target = client.get(link, follow=True).redirect_chain[-1][0]
    password = "New synthetic passphrase 395!"
    client.post(target, {"new_password1": password, "new_password2": password})
    challenge(client, staff, password)
