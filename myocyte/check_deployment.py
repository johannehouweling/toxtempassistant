"""Offline CI smoke test. Run in a fresh process with the dummy environment."""

import os
import secrets
import tempfile
import unittest
from datetime import date
from io import StringIO
from unittest.mock import patch

import django
from cryptography.fernet import Fernet
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.http import HttpRequest, HttpResponse
from django.middleware.csrf import get_token
from django.test import Client, SimpleTestCase, override_settings
from django.urls import path


def issue_cookies(request: HttpRequest) -> HttpResponse:
    """Exercise both cookie middlewares without using a database."""
    get_token(request)
    request.session["probe"] = True
    return HttpResponse("ok")


urlpatterns = [path("probe/", issue_cookies)]


class DeploymentTests(SimpleTestCase):
    @override_settings(
        SOCIALACCOUNT_PROVIDERS={
            "orcid": {
                "BASE_DOMAIN": "orcid.org",
                "APP": {"client_id": "synthetic-id", "secret": "synthetic-secret"},
            }
        },
        MAILERS={
            "default": {
                "BACKEND": "django.core.mail.backends.smtp.EmailBackend",
                "OPTIONS": {"host": "smtp.example.invalid"},
            }
        },
    )
    def test_initial_auth_rollout(self) -> None:
        """Validate the first release without a database, provider or mail server."""
        from toxtempass import config

        self.enterContext(
            patch.multiple(
                config,
                _orcid_transition_enabled=True,
                _orcid_transition_end=date.max,
                _orcid_campaign_enabled=False,
                _staff_mfa_required=False,
            )
        )
        output = StringIO()
        call_command("check_auth_rollout", stdout=output)
        self.assertIn("/orcid/callback/", output.getvalue())
        self.assertNotIn("synthetic-secret", output.getvalue())
        for invalid in (
            {"_staff_mfa_required": True},
            {"_orcid_campaign_enabled": True},
            {"_orcid_transition_enabled": False},
            {"_orcid_transition_end": date.min},
            {"SITE_URL": "http://example.invalid"},
            {"SITE_URL": "https://other.invalid"},
            {"MFA_ENCRYPTION_KEY": settings.SECRET_KEY},
            {"MAILERS": {}},
            {"SOCIALACCOUNT_PROVIDERS": {}},
            {"DEBUG": True},
            {"TESTING": True},
        ):
            field = next(iter(invalid))
            override = (
                patch.multiple(config, **invalid)
                if field.startswith("_")
                else override_settings(**invalid)
            )
            with self.subTest(field=field), override:
                with self.assertRaises(CommandError) as error:
                    call_command("check_auth_rollout", stdout=output)
                self.assertNotIn("synthetic-secret", str(error.exception))

    def test_deployment_check(self) -> None:
        """Run the startup check against the real application URL configuration."""
        call_command("check", "--deploy", "--fail-level", "WARNING")

    @override_settings(
        ROOT_URLCONF=__name__,
        SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies",
    )
    def test_https_and_cookies(self) -> None:
        """Verify the proxy contract and browser-facing response headers."""
        client = Client(HTTP_HOST="example.invalid")
        self.assertRedirects(
            client.get("/probe/"),
            "https://example.invalid/probe/",
            status_code=301,
            fetch_redirect_response=False,
        )
        response = client.get("/probe/", HTTP_X_FORWARDED_PROTO="https")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Strict-Transport-Security"], "max-age=300")
        for name in (settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME):
            self.assertTrue(response.cookies[name]["secure"])
        self.assertTrue(response.cookies[settings.SESSION_COOKIE_NAME]["httponly"])


if __name__ == "__main__":
    os.environ.update(
        DJANGO_SETTINGS_MODULE="myocyte.settings",
        DJANGO_DEBUG="false",
        TESTING="false",
        USE_POSTGRES="true",
        ALLOWED_HOSTS="example.invalid",
        CSRF_TRUSTED_ORIGINS="https://example.invalid",
        SITE_URL="https://example.invalid",
        SECRET_KEY=secrets.token_urlsafe(60),
        MFA_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    )
    with tempfile.TemporaryDirectory() as logs:
        if "errors" in settings.LOGGING["handlers"]:
            settings.LOGGING["handlers"]["errors"]["filename"] = f"{logs}/errors.log"
        django.setup()
        unittest.main()
