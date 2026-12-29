"""Public sign-in, identity migration and session contracts."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from toxtempass import config
from toxtempass.models import Person
from toxtempass.tests.fixtures.factories import (
    AnswerFactory,
    PersonFactory,
    WorkspaceFactory,
)

pytestmark = pytest.mark.django_db
ORCID = "0000-0002-1825-0097"


def test_identity_preserves_email_evidence_not_staff_or_orcid():
    user = PersonFactory(orcid_id=ORCID)
    staff = PersonFactory(is_staff=True, email_confirmed_at=None)
    assert user.emailaddress_set.get(primary=True).verified
    assert not staff.emailaddress_set.get(primary=True).verified
    assert not user.socialaccount_set.exists()


@pytest.mark.parametrize("role", ["is_staff", "is_superuser"])
def test_staff_enrollment_and_verification(client, role):
    user = PersonFactory(**{role: True}, email_confirmed_at=None)
    client.force_login(user)
    assert client.get(reverse("admin:index")).url == reverse("mfa_index")
    assert client.get(reverse("mfa_index")).status_code == 200
    user.email_confirmed_at = timezone.now()
    user.save(update_fields=["email_confirmed_at"])
    assert client.get(reverse("admin:index")).url == reverse("mfa_activate_totp")


def test_researcher_does_not_require_enrollment(client):
    client.force_login(PersonFactory())
    assert client.get(reverse("usersessions_list")).status_code == 200


def test_researcher_can_reconnect_from_settings(client):
    user = PersonFactory(orcid_id=ORCID)
    client.force_login(user)
    assert b"Reconnect ORCID" in client.get(reverse("mfa_index")).content


def test_reconnection_guidance_changes_after_deadline(client, monkeypatch):
    from datetime import date

    user = PersonFactory(orcid_id=ORCID, legacy_orcid_pending=ORCID)
    monkeypatch.setattr(config, "_orcid_transition_enabled", True)
    monkeypatch.setattr(config, "_orcid_transition_end", date(2099, 4, 18))
    assert b"18 April 2099" in client.get(reverse("orcid_login")).content
    client.force_login(user)
    page = client.get(reverse("mfa_index")).content.decode()
    assert "18 April 2099" in page and "Account → Security → Reconnect ORCID" in page
    client.logout()
    monkeypatch.setattr(config, "_orcid_transition_end", date(2000, 4, 18))
    handoff = client.get(reverse("orcid_login")).content
    assert b"verified email address through" not in handoff
    assert b"sign in with your email and password" in handoff
    response = _orcid_callback(client)
    assert response.status_code == 403
    assert reverse("password_reset").encode() in response.content
    client.force_login(user)
    assert _orcid_callback(client).url == reverse("overview")
    assert b"Connected to" in client.get(reverse("mfa_index")).content
    client.logout()
    assert _orcid_callback(client).url == reverse("overview")


@pytest.mark.django_db(transaction=True)
def test_migration_preserves_existing_person_and_confirmation():
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    person = PersonFactory(orcid_id=ORCID, preferences={"beta_admitted": True})
    person.set_password("Synthetic passphrase 391!")
    person.save()
    staff = PersonFactory(is_staff=True, email_confirmed_at=None)
    workspace = WorkspaceFactory(owner=person)
    answer = AnswerFactory(assay__study__investigation__owner=person)
    investigation = answer.assay.study.investigation
    history = list(answer.history.values_list("history_id", "answer_text"))
    assert history
    original = (person.pk, person.password, person.email_confirmed_at, person.preferences)
    for user in (person, staff):
        user.emailaddress_set.all().delete()
    MigrationExecutor(connection).migrate([("toxtempass", "0056_mcp_sync_batches")])
    MigrationExecutor(connection).migrate([("toxtempass", "0057_account_emails")])
    person.refresh_from_db()
    workspace.refresh_from_db()
    answer.refresh_from_db()
    staff.refresh_from_db()
    investigation.refresh_from_db()
    assert (
        person.pk,
        person.password,
        person.email_confirmed_at,
        person.preferences,
    ) == original
    assert person.check_password("Synthetic passphrase 391!")
    assert not staff.emailaddress_set.get(primary=True).verified
    assert not staff.legacy_orcid_pending
    assert investigation.owner_id == person.pk
    assert person.has_perm("toxtempass.change_investigation", investigation)
    assert list(answer.history.values_list("history_id", "answer_text")) == history
    assert person.orcid_id == ORCID
    assert person.legacy_orcid_pending == ORCID
    assert person.emailaddress_set.get(primary=True).verified
    assert workspace.owner_id == person.pk
    assert not person.socialaccount_set.exists()


@pytest.mark.django_db(transaction=True)
def test_upgrade_stops_for_ambiguous_email_and_can_resume():
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    target = [("toxtempass", "0057_account_emails")]
    previous = [("toxtempass", "0056_mcp_sync_batches")]
    apps = MigrationExecutor(connection).migrate(previous).apps
    people = apps.get_model("toxtempass", "Person").objects
    first = people.create(email="Example@example.org", email_confirmed_at=timezone.now())
    second = people.create(email="example@example.org")
    try:
        with pytest.raises(ValueError, match="Resolve ambiguous email"):
            MigrationExecutor(connection).migrate(target)
        assert (
            not apps.get_model("account", "EmailAddress")
            .objects.filter(user_id__in=[first.pk, second.pk])
            .exists()
        )
    finally:
        people.filter(pk=second.pk).update(email="other@example.org")
        MigrationExecutor(connection).migrate(target)
    assert Person.objects.get(pk=first.pk).emailaddress_set.get().verified
    assert not Person.objects.get(pk=second.pk).emailaddress_set.get().verified


@pytest.mark.parametrize(
    "role,hours",
    [("researcher", 168), ("owner", 24), ("admin", 24), ("staff", 12), ("superuser", 8)],
)
def test_role_session_limit(client, role, hours):
    user = PersonFactory(
        is_staff=role in ("staff", "superuser"), is_superuser=role == "superuser"
    )
    if role == "owner":
        WorkspaceFactory(owner=user)
    if role == "admin":
        WorkspaceFactory().memberships.create(user=user, role="admin")
    client.force_login(user)
    assert 0 <= hours * 3600 - client.session.get_expiry_age() < 10


def test_password_signin_waits_for_mfa(client):
    from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret

    user = PersonFactory()
    user.set_password("Example password 207!")
    user.save()
    secret = generate_totp_secret()
    totp = TOTP.activate(user, secret)
    assert totp.instance.data["secret"] != secret
    result = client.post(
        reverse("login"), {"username": user.email, "password": "Example password 207!"}
    )
    assert result.json()["redirect_url"] == reverse("mfa_authenticate")
    assert "_auth_user_id" not in client.session
    challenge = client.get(reverse("mfa_authenticate"))
    assert challenge.status_code == 200
    assert b"unused recovery code" in challenge.content
    assert b'data-bs-length="6" data-bs-type="numeric"' in challenge.content
    assert b'data-recovery-length="8"' in challenge.content
    assert b'form="cancel-signin"' in challenge.content
    from allauth.mfa.totp.internal.auth import (
        format_hotp_value,
        hotp_value,
        yield_hotp_counters_from_time,
    )

    code = format_hotp_value(hotp_value(secret, next(yield_hotp_counters_from_time())))
    assert client.post(reverse("mfa_authenticate"), {"code": code}).status_code == 302
    reauth = client.get(reverse("mfa_reauthenticate"))
    assert b'data-recovery-length="8"' in reauth.content
    assert client.session["_auth_user_id"] == str(user.pk)


def _start_orcid(client):
    from urllib.parse import parse_qs, urlparse

    assert client.get(reverse("orcid_login")).status_code == 200
    start = client.post(reverse("orcid_login"))
    params = parse_qs(urlparse(start.url).query)
    assert urlparse(params["redirect_uri"][0]).path == reverse("orcid_callback")
    return params["state"][0]


def test_cancel_orcid_leaves_signup_untouched(client):
    count = Person.objects.count()
    response = client.get(
        reverse("orcid_callback"),
        {
            "state": _start_orcid(client),
            "error": "access_denied",
        },
    )
    assert response.url == reverse("socialaccount_login_cancelled")
    assert client.get(response.url).status_code == 200
    assert Person.objects.count() == count
    assert "_auth_user_id" not in client.session and "orcid_signup" not in client.session


def _orcid_callback(client):
    from unittest.mock import patch

    state = _start_orcid(client)
    with (
        patch(
            "allauth.account.adapter.DefaultAccountAdapter.generate_login_code",
            return_value="ABC123",
        ),
        patch(
            "allauth.socialaccount.providers.oauth2.client.OAuth2Client.get_access_token",
            return_value={"access_token": "mock", "orcid": ORCID},
        ),
        patch("requests.Session.get") as profile,
    ):
        profile.return_value.json.return_value = {"orcid-identifier": {"path": ORCID}}
        result = client.get(reverse("orcid_callback"), {"state": state, "code": "mock"})
    return result


def test_unconfirmed_legacy_researcher_gets_support_instructions(
    client, monkeypatch, mailoutbox
):
    monkeypatch.setattr(config, "_orcid_transition_enabled", True)
    monkeypatch.setattr(config, "_orcid_transition_end", timezone.now().date())
    person = PersonFactory(
        orcid_id=ORCID, legacy_orcid_pending=ORCID, email_confirmed_at=None
    )
    response = _orcid_callback(client)
    assert response.status_code == 403
    assert b"contact the ToxTempAssistant team" in response.content
    assert not mailoutbox and not person.socialaccount_set.exists()
    assert "_auth_user_id" not in client.session


def test_established_orcid_works_without_transition(client, monkeypatch):
    monkeypatch.setattr(config, "_orcid_transition_enabled", False)
    user = PersonFactory(orcid_id=ORCID)
    assert _orcid_callback(client).status_code == 403
    client.force_login(user)
    assert _orcid_callback(client).url == reverse("overview")
    client.logout()
    assert _orcid_callback(client).url == reverse("overview")
    assert client.session["_auth_user_id"] == str(user.pk)


def test_new_orcid_signup_uses_existing_registration_form(client):
    result = _orcid_callback(client)
    assert result.url == reverse("orcid_signup")
    assert ORCID.encode() in client.get(result.url).content
    assert "_auth_user_id" not in client.session
    data = dict(
        email="new@example.org",
        first_name="Test",
        last_name="Researcher",
        orcid_id=ORCID,
        organization="RIVM",
        password1="Synthetic password 391!",
        password2="Synthetic password 391!",
    )
    assert "has_accepted_tos" in client.post(result.url, data).json()["errors"]
    assert client.post(result.url, dict(data, has_accepted_tos="on")).json()["success"]
    person = Person.objects.get(orcid_id=ORCID)
    assert person.socialaccount_set.get(provider="orcid").uid == ORCID
    assert person.organization == "RIVM" and person.has_accepted_tos
    assert not person.email_confirmed_at and not person.legacy_orcid_pending
    assert not person.preferences["beta_admitted"]


def test_transition_completes_only_after_mfa(client, monkeypatch):
    from allauth.mfa.totp.internal.auth import (
        TOTP,
        format_hotp_value,
        generate_totp_secret,
        hotp_value,
        yield_hotp_counters_from_time,
    )

    user = PersonFactory(
        email="legacy@example.org", orcid_id=ORCID, legacy_orcid_pending=ORCID
    )
    monkeypatch.setattr(config, "_orcid_transition_enabled", True)
    monkeypatch.setattr(config, "_orcid_transition_end", timezone.now().date())
    secret = generate_totp_secret()
    TOTP.activate(user, secret)
    count = Person.objects.count()
    challenge = _orcid_callback(client)
    mfa = client.post(challenge.url, {"code": "ABC123"})
    assert mfa.url == reverse("mfa_authenticate")
    assert not user.socialaccount_set.exists() and "_auth_user_id" not in client.session
    code = format_hotp_value(hotp_value(secret, next(yield_hotp_counters_from_time())))
    client.post(mfa.url, {"code": code})
    user.refresh_from_db()
    assert not user.legacy_orcid_pending and user.orcid_id == ORCID
    assert user.socialaccount_set.get(provider="orcid").uid == ORCID
    assert client.session["_auth_user_id"] == str(user.pk)
    assert Person.objects.count() == count
    client.logout()
    monkeypatch.setattr(config, "_orcid_transition_enabled", False)
    assert _orcid_callback(client).url == reverse("mfa_authenticate")


@pytest.mark.parametrize(
    "template",
    [
        "mfa/email/totp_activated",
        "mfa/email/totp_deactivated",
        "mfa/email/recovery_codes_generated",
        "socialaccount/email/account_connected",
        "socialaccount/email/account_disconnected",
    ],
)
def test_security_notices_have_branded_html_and_text(template, settings):
    from allauth.account.adapter import get_adapter

    settings.SITE_URL = "https://example.org"
    notice = get_adapter().render_mail(
        template,
        "test@example.org",
        {"user_agent": "<browser>", "provider": "ORCID", "ip": "192.0.2.1"},
    )
    assert notice.subject.startswith("[ToxTempAssistant] ")
    assert notice.subject.count("[ToxTempAssistant]") == 1
    assert "192.0.2.1" in notice.body
    html = notice.alternatives[0].content
    assert "The ToxTempAssistant team" in html
    assert "192.0.2.1" in html and "&lt;browser&gt;" in html


def test_unverified_returning_login_requires_email_proof(client, mailoutbox, settings):
    from unittest.mock import patch

    settings.SITE_URL = "https://example.org"
    user = PersonFactory(email="waiting@example.org", email_confirmed_at=None)
    user.set_password("Example password 207!")
    user.save()
    with patch(
        "allauth.account.adapter.DefaultAccountAdapter.generate_login_code",
        return_value="ABC123",
    ):
        response = client.post(
            reverse("login"),
            {"username": user.email, "password": "Example password 207!"},
        )
    assert response.json()["redirect_url"] == reverse("account_confirm_login_code")
    assert "_auth_user_id" not in client.session
    assert mailoutbox[-1].to == [user.email]
    assert mailoutbox[-1].subject == "[ToxTempAssistant] Sign-In Code"
    assert "ABC123" in mailoutbox[-1].body
    assert "ABC123" in mailoutbox[-1].alternatives[0].content
    page = client.get(reverse("account_confirm_login_code"))
    assert b'data-bs-length="8" data-bs-type="alphanumeric"' in page.content
    assert b'inputmode="text"' in page.content
    client.post(reverse("account_confirm_login_code"), {"code": "ABC123"})
    user.refresh_from_db()
    assert user.email_confirmed_at and user.emailaddress_set.get(primary=True).verified
    assert client.session["_auth_user_id"] == str(user.pk)


@pytest.mark.parametrize("closed", [False, True])
def test_orcid_reconnection_requires_separate_email_proof(
    client, monkeypatch, mailoutbox, closed
):

    user = PersonFactory(
        email="verified@example.org", orcid_id=ORCID, legacy_orcid_pending=ORCID
    )
    monkeypatch.setattr(config, "_orcid_transition_enabled", True)
    monkeypatch.setattr(config, "_orcid_transition_end", timezone.now().date())
    result = _orcid_callback(client)
    assert result.url == reverse("account_confirm_login_code")
    assert not user.socialaccount_set.exists()
    assert "_auth_user_id" not in client.session
    assert mailoutbox[-1].to == [user.email]
    assert "ABC123" in mailoutbox[-1].body
    assert client.get(result.url).status_code == 200
    if closed:
        monkeypatch.setattr(
            config, "_orcid_transition_end", timezone.now().date() - timedelta(days=1)
        )
    client.post(result.url, {"code": "ABC123"})
    assert user.socialaccount_set.filter(uid=ORCID).exists() is not closed
    assert ("_auth_user_id" in client.session) is not closed


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mandatory", [False, True])
def test_security_settings_and_admin_login(client, monkeypatch, mandatory):
    monkeypatch.setattr(config, "_staff_mfa_required", mandatory)
    assert client.get(reverse("admin:login")).url.startswith("/login/")
    user = PersonFactory(email="reauth@example.org", is_staff=True)
    user.set_password("Example password 207!")
    user.save()
    client.force_login(user)
    if mandatory:
        assert client.get(reverse("admin:index")).url == reverse("mfa_activate_totp")
    else:
        assert client.get(reverse("admin:index")).status_code == 200
    for name in ("mfa_index", "account_reauthenticate"):
        assert client.get(reverse(name)).status_code == 200
    client.post(reverse("account_reauthenticate"), {"password": "Example password 207!"})
    setup = client.get(reverse("mfa_activate_totp"))
    assert setup.status_code == 200
    assert b"Enter the setup key manually" in setup.content
    assert b'for="id_code"' in setup.content
    assert b'data-bs-length="6" data-bs-type="numeric"' in setup.content
    assert b'data-recovery-length' not in setup.content
    from allauth.mfa.totp.internal.auth import (
        format_hotp_value,
        hotp_value,
        yield_hotp_counters_from_time,
    )

    secret = client.session["mfa.totp.secret"]
    code = format_hotp_value(hotp_value(secret, next(yield_hotp_counters_from_time())))
    result = client.post(reverse("mfa_activate_totp"), {"code": code})
    assert result.url == reverse("mfa_view_recovery_codes")
    first = client.get(result.url)
    assert first.status_code == 200
    assert b"Authenticator app activated" in first.content
    assert b"A new set of recovery codes" not in first.content
    assert first.content.count("You won’t see these codes again".encode()) == 1
    assert b'id="recovery_codes"' in first.content
    assert b'id="save-codes"' in first.content
    assert b'id="recovery_codes"' not in client.get(result.url).content
    assert user.authenticator_set.filter(type="recovery_codes").exists()
    assert client.get(reverse("admin:index")).status_code == 200
    assert client.get(reverse("usersessions_list")).status_code == 200


def test_stale_session_needs_reauthentication_for_unlink(client):
    user = PersonFactory(orcid_id=ORCID)
    client.force_login(user)
    session = client.session
    session["tta_login_at"] = "2020-01-01T00:00:00+00:00"
    session.save()
    assert client.post(reverse("account_unlink_orcid")).status_code == 302
    user.refresh_from_db()
    assert user.orcid_id == ORCID


def test_recent_authentication_required_before_sensitive_writes(client):

    from django.utils import timezone

    user = PersonFactory(orcid_id=ORCID)
    user.set_password("Example password 207!")
    user.save()
    user.socialaccount_set.create(provider="orcid", uid=ORCID)
    workspace = WorkspaceFactory(owner=user)
    client.force_login(user)
    session = client.session
    session["tta_login_at"] = (timezone.now() - timedelta(minutes=16)).isoformat()
    session.save()
    for url, payload in [
        (reverse("account_unlink_orcid"), {}),
        (reverse("mcp_account"), {"action": "issue"}),
        (reverse("workspace_token_create", args=[workspace.pk]), {"name": "Demo"}),
    ]:
        response = client.post(url, payload)
        assert response.status_code == 401
        assert response.json()["reauthenticate"]
    client.post(reverse("account_reauthenticate"), {"password": "Example password 207!"})
    assert client.post(reverse("account_unlink_orcid")).json()["success"]
    assert not user.socialaccount_set.exists()
