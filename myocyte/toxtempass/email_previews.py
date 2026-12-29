"""Read-only staff gallery with synthetic examples, never outbox rows."""

from datetime import UTC, datetime, timedelta

from allauth.account.adapter import get_adapter
from bs4 import BeautifulSoup
from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.views.decorators.http import require_safe

from . import config
from .transition_campaign import WAVES, campaign_copy


def examples() -> list[dict]:
    """Build both MIME alternatives with fixed sample values, independent of delivery."""
    site = "https://example.org"
    stamp = datetime(2027, 1, 18, 10, 30, tzinfo=UTC)
    sample = {
        "user": {
            "first_name": "Robin",
            "get_full_name": "Robin Lee",
            "email": "robin@example.org",
        },
        "site_url": site,
        "current_site": {"name": "ToxTempAssistant", "domain": "example.org"},
        "timestamp": stamp,
        "ip": "192.0.2.1",
        "user_agent": "Firefox on Linux",
        "provider": "ORCID",
        "code": "BCDF-GHJK",
        "protocol": "https",
        "domain": "example.org",
        "uid": "demo",
        "token": "sample",
    }
    items = []

    def add(group: str, label: str, template: str, subject: str, context: dict) -> None:
        document = BeautifulSoup(
            render_to_string(template + ".html", context), "html.parser"
        )
        for link in document.select("a[href]"):
            del link["href"]
            if "text-decoration" not in link.get("style", ""):
                link["style"] = link.get("style", "") + ";text-decoration:underline"
        items.append(
            dict(
                group=group,
                label=label,
                subject=subject,
                html=str(document),
                text=render_to_string(template + ".txt", context),
            )
        )

    # Temporary #381 campaign samples: no email-only wave at the ORCID cutoff.
    for wave in WAVES:
        day = config._orcid_transition_end - timedelta(days=90 - wave)
        name = {
            0: "Announcement",
            30: "First reminder",
            60: "Second reminder",
            83: "Final reminder",
        }[wave]
        for action, label in [
            ("both", "Email + ORCID"),
            ("email", "Email only"),
            ("orcid", "ORCID only"),
        ]:
            if wave == 83 and action == "email":
                continue
            heading, copy = campaign_copy(wave, action)
            add(
                f"{name} · {day:%d %b %Y}",
                label,
                "toxtempass/email/transition",
                settings.EMAIL_SUBJECT_PREFIX + heading,
                {
                    **sample,
                    **copy,
                    "signin_url": site + "/login/",
                    "confirm_url": site + "/confirm/" if action != "orcid" else "",
                },
            )

    for label, prefix in [
        ("Sign-in code", "account/email/login_code"),
        ("Authenticator activated", "mfa/email/totp_activated"),
        ("Authenticator deactivated", "mfa/email/totp_deactivated"),
        ("Recovery codes generated", "mfa/email/recovery_codes_generated"),
        ("ORCID connected", "socialaccount/email/account_connected"),
        ("ORCID disconnected", "socialaccount/email/account_disconnected"),
    ]:
        subject = render_to_string(prefix + "_subject.txt", sample).strip()
        add(
            "Account security",
            label,
            prefix + "_message",
            get_adapter().format_email_subject(subject),
            sample,
        )
    add(
        "Account security",
        "Reset password",
        "toxtempass/email/password_reset_email",
        render_to_string("toxtempass/email/password_reset_subject.txt").strip(),
        sample,
    )
    return items


@staff_member_required(login_url="/login/")
@require_safe
def index(request: HttpRequest) -> HttpResponse:
    """Display synthetic mail to authenticated staff."""
    return render(request, "admin/email_previews.html", {"examples": examples()})
