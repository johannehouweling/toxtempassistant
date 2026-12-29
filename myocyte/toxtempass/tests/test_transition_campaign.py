"""#381: synthetic recipients and in-memory mail only."""

from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.utils import timezone

from toxtempass import config, notifications
from toxtempass.models import EmailLog
from toxtempass.tests.fixtures.factories import PersonFactory
from toxtempass.transition_campaign import KIND, schedule, wave_on

pytestmark = pytest.mark.django_db
ORCID = "0000-0002-1825-0097"


@pytest.fixture
def campaign(settings, monkeypatch):
    monkeypatch.setattr(config, "_orcid_transition_enabled", True)
    monkeypatch.setattr(
        config, "_orcid_transition_end", timezone.now().date() + timedelta(days=90)
    )
    monkeypatch.setattr(config, "_orcid_campaign_enabled", True)
    settings.SITE_URL = "https://example.org"
    return PersonFactory(
        email_confirmed_at=None,
        delete_if_unconfirmed=False,
        legacy_orcid_pending=ORCID,
        orcid_id=ORCID,
    )


def test_preview_and_launch(campaign, mailoutbox):
    PersonFactory()
    PersonFactory(is_staff=True, email_confirmed_at=None, delete_if_unconfirmed=False)
    PersonFactory(email_confirmed_at=None, delete_if_unconfirmed=True)
    output = StringIO()
    call_command("transition_campaign", "--dry-run", stdout=output)
    assert "both=1" in output.getvalue() and campaign.email not in output.getvalue()
    assert not EmailLog.objects.exists()
    for _ in range(2):
        notifications.run_email_jobs()
    assert [mail.to for mail in mailoutbox] == [[campaign.email]]
    assert (
        mailoutbox[0].subject
        == "[ToxTempAssistant] Please confirm your email and reconnect ORCID"
    )
    html = mailoutbox[0].alternatives[0].content
    assert html.count("background:#0d6efd") == 2
    assert f'mailto:{config.maintainer_email}' in html
    assert config.maintainer_email in mailoutbox[0].body
    assert "<strong>Confirm your email address first</strong>" in html
    for body in (mailoutbox[0].body, mailoutbox[0].alternatives[0].content):
        assert "The security of your scientific work is important to us." in body
        assert "Confirm your email" in body and "Reconnect ORCID" in body
        assert "multi-factor authentication" in body


@pytest.mark.parametrize(
    "offset,wave",
    [(-1, None), (0, 0), (29, 0), (30, 30), (60, 60), (83, 83), (90, 83), (91, None)],
)
def test_calendar(campaign, offset, wave):
    assert wave_on(timezone.now().date() + timedelta(days=offset)) == wave


@pytest.mark.parametrize("remaining", ["email", "orcid", "neither"])
def test_refresh_recipient_at_delivery(campaign, mailoutbox, remaining):
    schedule(timezone.now())
    row = EmailLog.objects.get(kind=KIND)
    if remaining != "email":
        campaign.email_confirmed_at = timezone.now()
    if remaining != "orcid":
        campaign.legacy_orcid_pending = ""
        campaign.socialaccount_set.create(provider="orcid", uid=ORCID)
    campaign.save()
    notifications.deliver([row.pk])
    if remaining == "neither":
        assert not mailoutbox
        row.refresh_from_db()
        assert row.status == EmailLog.Status.SKIPPED
        assert not schedule(timezone.now() + timedelta(days=30))
    else:
        assert ("ORCID" in mailoutbox[0].subject) == (remaining == "orcid")
        for text in (mailoutbox[0].body, mailoutbox[0].alternatives[0].content):
            assert ("Confirm your email" in text) == (remaining == "email")
            assert ("Reconnect ORCID" in text) == (remaining == "orcid")


def test_completion_during_retry(campaign, mailoutbox):
    schedule(timezone.now())
    row = EmailLog.objects.get(kind=KIND)
    with patch(
        "django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("offline")
    ):
        notifications.deliver([row.pk])
    row.refresh_from_db()
    assert row.attempts == 1 and row.status == EmailLog.Status.PENDING
    campaign.email_confirmed_at = timezone.now()
    campaign.legacy_orcid_pending = ""
    campaign.save()
    notifications.run_email_jobs(row.send_after + timedelta(seconds=1))
    row.refresh_from_db()
    assert row.status == EmailLog.Status.SKIPPED and not mailoutbox


def test_pause_resume_and_final_wave(campaign, monkeypatch, mailoutbox):
    PersonFactory(email_confirmed_at=None, delete_if_unconfirmed=False)
    monkeypatch.setattr(
        config, "_orcid_transition_end", timezone.now().date() + timedelta(days=7)
    )
    assert schedule(timezone.now()) == {"both": 1}
    monkeypatch.setattr(config, "_orcid_campaign_enabled", False)
    assert not notifications.deliver([EmailLog.objects.get(kind=KIND).pk])
    notifications.run_email_jobs()
    assert (
        not mailoutbox
        and EmailLog.objects.get(kind=KIND).status == EmailLog.Status.PENDING
    )
    monkeypatch.setattr(config, "_orcid_campaign_enabled", True)
    notifications.run_email_jobs()
    assert len(mailoutbox) == 1 and mailoutbox[0].to == [campaign.email]
    assert "multi-factor authentication" not in mailoutbox[0].body


def test_shutdown_and_scoped_cleanup(campaign, monkeypatch, mailoutbox):
    schedule(timezone.now())
    ordinary = notifications.queue_email(
        notifications.PASSWORD_CHANGED, user=campaign, send_after=timezone.now()
    )
    monkeypatch.setattr(config, "_orcid_campaign_enabled", False)
    for expected in (1, 0):
        output = StringIO()
        call_command("transition_campaign", "--cancel-pending", stdout=output)
        assert output.getvalue().strip() == f"Cancelled: {expected}"
    ordinary.refresh_from_db()
    assert ordinary.status == EmailLog.Status.PENDING and not mailoutbox


def test_no_delivery_after_deadline(campaign, monkeypatch, mailoutbox):
    schedule(timezone.now())
    monkeypatch.setattr(
        config, "_orcid_transition_end", timezone.now().date() - timedelta(days=1)
    )
    notifications.run_email_jobs()
    assert (
        not mailoutbox
        and EmailLog.objects.get(kind=KIND).status == EmailLog.Status.SKIPPED
    )


def test_do_not_duplicate_standalone_confirmation(campaign, mailoutbox):
    schedule(timezone.now())
    notifications.queue_email(
        notifications.EMAIL_CONFIRMATION, user=campaign, send_after=timezone.now()
    )
    notifications.run_email_jobs()
    assert len(mailoutbox) == 1
    assert EmailLog.objects.get(kind=KIND).status == EmailLog.Status.SKIPPED


def test_batch_progress_and_default_off(campaign, monkeypatch, mailoutbox):
    PersonFactory(delete_if_unconfirmed=False, email_confirmed_at=None)
    monkeypatch.setattr(config, "_orcid_campaign_enabled", False)
    notifications.run_email_jobs()
    assert not EmailLog.objects.filter(kind=KIND).exists()
    monkeypatch.setattr(config, "_orcid_campaign_enabled", True)
    for expected in (1, 1, 0):
        assert schedule(timezone.now(), limit=1).total() == expected
    output = StringIO()
    call_command("transition_campaign", "--status", stdout=output)
    assert "Wave 0 pending: 2" in output.getvalue()
    assert not mailoutbox
