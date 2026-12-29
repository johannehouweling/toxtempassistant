"""Offline configuration preflight for the initial allauth cutover only."""

from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse
from django.utils import timezone

from toxtempass import config


class Command(BaseCommand):
    help = "Check initial production sign-in configuration without contacting services."

    def handle(self, *args, **options) -> None:
        """Report only setting names on failure, never their contents."""
        errors = []
        if settings.DEBUG or settings.TESTING or not settings.USE_POSTGRES:
            errors.append("Require DEBUG and TESTING off, USE_POSTGRES on")
        try:
            site = urlsplit(settings.SITE_URL)
            valid = (
                site.scheme == "https"
                and site.hostname in settings.ALLOWED_HOSTS
                and site.username is None
                and site.port in (None, 443)
                and not (site.path or site.query or site.fragment)
            )
        except ValueError:
            valid = False
        if not valid:
            errors.append("SITE_URL must be an allowed HTTPS origin on port 443")

        provider = settings.SOCIALACCOUNT_PROVIDERS.get("orcid", {})
        app = provider.get("APP", {})
        if provider.get("BASE_DOMAIN") != "orcid.org" or not all(
            app.get(field, "").strip() for field in ("client_id", "secret")
        ):
            errors.append("Require production ORCID_CLIENT_ID and ORCID_CLIENT_SECRET")
        mailer = settings.MAILERS.get("default", {})
        smtp = mailer.get("OPTIONS", {})
        if (
            mailer.get("BACKEND") != "django.core.mail.backends.smtp.EmailBackend"
            or not smtp.get("host", "").strip()
            or bool(smtp.get("username")) != bool(smtp.get("password"))
        ):
            errors.append("Check SMTP_HOST and SMTP credential configuration")
        try:
            Fernet(settings.MFA_ENCRYPTION_KEY or "")
        except ValueError:
            errors.append("Invalid MFA_ENCRYPTION_KEY")
        if settings.MFA_ENCRYPTION_KEY == settings.SECRET_KEY:
            errors.append("MFA_ENCRYPTION_KEY must be independent of SECRET_KEY")
        if not config._orcid_transition_enabled or (
            config._orcid_transition_end < timezone.now().date()
        ):
            errors.append("Approve and enable an unexpired ORCID transition for cutover")
        if config._orcid_campaign_enabled:
            errors.append("Keep campaign mail off at cutover")
        if not config._staff_mfa_required:
            errors.append("Require MFA for staff and superusers at cutover")
        if errors:
            raise CommandError("\n".join(errors))
        self.stdout.write(
            "Initial configuration OK. Verify registration and delivery manually."
        )
        self.stdout.write(
            f"ORCID callback: {settings.SITE_URL}{reverse('orcid_callback')}"
        )
