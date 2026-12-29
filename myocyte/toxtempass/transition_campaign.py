"""Temporary #381 account mail. One shared calendar, no per-user clocks."""

from collections import Counter
from datetime import date, datetime, timedelta

from django.db.models import F, Q, QuerySet
from django.urls import reverse
from django.utils import timezone

from . import config, notifications, utilities
from .models import EmailLog, Person

KIND = notifications.TRANSITION
WAVES = (0, 30, 60, 83)


def wave_on(day: date) -> int | None:
    """Select the latest due wave; never send missed waves in a burst."""
    age = 90 - (config._orcid_transition_end - day).days
    if not 0 <= age <= 90:
        return None
    return max(wave for wave in WAVES if wave <= age)


def actions(person: Person | None, wave: int) -> str:
    """Use the historical cohort, not the presence of a scientific identifier."""
    if (
        not person
        or not person.is_active
        or person.is_staff
        or person.is_superuser
        or not person.email
    ):
        return ""
    pending = bool(
        person.legacy_orcid_pending
        and person.legacy_orcid_pending == person.orcid_id
        and not person.orcid_connected
    )
    if wave == 83 and not pending:
        return ""
    if not person.email_confirmed_at:
        if person.delete_if_unconfirmed and not pending:
            return ""
        return "both" if pending else "email"
    return "orcid" if pending else ""


def _overlap() -> QuerySet[EmailLog]:
    return EmailLog.objects.filter(
        kind__in=[KIND, notifications.EMAIL_CONFIRMATION]
    ).filter(
        Q(status=EmailLog.Status.SENDING)
        | Q(sent_at__gte=timezone.now() - timedelta(days=1))
        | Q(kind=notifications.EMAIL_CONFIRMATION, status=EmailLog.Status.PENDING)
    )


def audience(wave: int) -> QuerySet[Person]:
    """Skip completed recipients, prior attempts and overlapping mail."""
    legacy = Q(legacy_orcid_pending=F("orcid_id")) & ~Q(legacy_orcid_pending="")
    if wave != 83:
        legacy |= Q(email_confirmed_at__isnull=True, delete_if_unconfirmed=False)
    sent = EmailLog.objects.filter(kind=KIND, dedup_key__startswith=f"{KIND}:{wave}:")
    return (
        Person.objects.filter(legacy, is_active=True, is_staff=False, is_superuser=False)
        .exclude(email="")
        .exclude(email_logs__in=sent)
        .exclude(email_logs__in=_overlap())
        .order_by("pk")
    )


def schedule(
    now: datetime,
    *,
    limit: int = 50,
    dry_run: bool = False,
    preview_wave: int | None = None,
) -> Counter:
    """Queue a bounded batch or return aggregate-only preview counts."""
    counts = Counter()
    wave = preview_wave if dry_run and preview_wave is not None else wave_on(now.date())
    if wave is None or (
        not dry_run
        and not (config._orcid_transition_enabled and config._orcid_campaign_enabled)
    ):
        return counts
    remaining = limit
    for person in audience(wave).iterator(chunk_size=50):
        if remaining <= 0:
            break
        action = actions(person, wave)
        if not action:
            continue
        remaining -= 1
        if not dry_run:
            row = notifications.queue_email(
                KIND,
                user=person,
                payload={"wave": wave},
                dedup_key=f"{KIND}:{wave}:{person.pk}",
                send_after=now,
            )
            if not row or row.status != EmailLog.Status.PENDING:
                continue
        counts[action] += 1
    return counts


def build(log: EmailLog) -> notifications._Built | str:
    """Recompute both sections for every send, including SMTP retries."""
    wave = log.payload.get("wave")
    if (
        not config._orcid_transition_enabled
        or not config._orcid_campaign_enabled
        or wave not in WAVES
        or wave_on(timezone.now().date()) != wave
    ):
        return "Transition inactive or wave expired"
    user = log.user
    action = actions(user, wave)
    if not user or not action or log.recipient != user.email:
        return "No outstanding campaign actions for this address"
    if _overlap().filter(user=user).exclude(pk=log.pk).exists():
        return "Another account reminder or confirmation takes priority"
    delivery = {}
    if action in {"email", "both"}:
        token = utilities.generate_email_confirmation_token(user)
        delivery["confirm_url"] = utilities.absolute_url(
            reverse("confirm_email", args=[token])
        )
    heading, context = campaign_copy(wave, action)
    context.update(
        signin_url=utilities.absolute_url(reverse("login")),
        mfa=user.authenticator_set.filter(type="totp").exists(),
        **delivery,
    )
    return notifications._Built(subject=heading, context=context)


def campaign_copy(wave: int, action: str) -> tuple[str, dict]:
    """Share wording and dates with the preview, without generating any links."""
    task = {
        "both": "confirm your email and reconnect ORCID",
        "email": "confirm your email address",
        "orcid": "reconnect ORCID for sign-in",
    }[action]
    heading = {
        0: f"Please {task}",
        30: f"A friendly reminder to {task}",
        60: f"Please {task} before the ORCID deadline"
        if action != "email"
        else "Reminder: please confirm your email address",
        83: f"Final reminder: {task}",
    }[wave]
    context = {
        "heading": heading,
        "maintainer_email": config.maintainer_email,
        "wave": wave,
        "launch": wave == 0,
        "needs_orcid": action in {"both", "orcid"},
        "last_day": config._orcid_transition_end,
        "valid_days": config._email_confirmation_valid_days,
    }
    return heading, context
