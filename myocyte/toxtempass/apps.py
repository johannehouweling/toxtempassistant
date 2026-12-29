import logging
import os

from django.apps import AppConfig
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

_LOG = logging.getLogger(__name__)

limit = 32


def _limit(val: str, limit: int = limit) -> str:
    """Limit length of displayed value."""
    if not val:
        return ""
    if not isinstance(val, str):
        val = str(val)
    return val if len(val) <= limit else val[:limit] + "..."


class ToxtempassConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "toxtempass"

    def ready(self) -> None:
        """Log a summary of key settings on startup."""
        import toxtempass.signals  # noqa: F401, I001
        import toxtempass.authentication  # noqa: F401
        from toxtempass import config

        if config._orcid_campaign_enabled and not (
            config._orcid_campaign_support.strip() and settings.SITE_URL
        ):
            raise ImproperlyConfigured("Campaign requires a support address and SITE_URL")

        summary = {
            "DJANGO_DEBUG": _limit(settings.DEBUG),
            "TESTING": _limit(getattr(settings, "TESTING", False)),
            "USE_POSTGRES": _limit(getattr(settings, "USE_POSTGRES", False)),
            "DB_ENGINE": _limit(settings.DATABASES["default"]["ENGINE"]),
            "DB_NAME": _limit(settings.DATABASES["default"].get("NAME")),
            "DB_USER": _limit(settings.DATABASES["default"].get("USER")),
            "DB_HOST": _limit(settings.DATABASES["default"].get("HOST")),
            "DB_PORT": _limit(settings.DATABASES["default"].get("PORT")),
            "ALLOWED_HOSTS": _limit(settings.ALLOWED_HOSTS),
            "CSRF_TRUSTED_ORIGINS": _limit(settings.CSRF_TRUSTED_ORIGINS),
            "SECRET_KEY configured": bool(settings.SECRET_KEY),
            "OPENAI_API_KEY configured": bool(os.getenv("OPENAI_API_KEY")),
        }

        title = "ENV VARIABLES FOR DJANGO SETUP"
        topbarlength = 60
        minbarlength = len(title) + 2
        filllength = topbarlength - minbarlength
        toptitlebar = (
            "#" * (int(filllength / 2) - 1)
            + " "
            + title
            + " "
            + "#" * (int(filllength / 2) - 1)
        )
        _LOG.info(toptitlebar)
        for k, v in summary.items():
            _LOG.info(f"{k:<22} {v}")
        _LOG.info("#" * len(toptitlebar))


   