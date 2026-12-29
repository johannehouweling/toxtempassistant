"""Temporary #381: reconfirm historical ORCID via allauth's staged email + MFA login."""

from allauth.account.internal.flows.login import perform_login
from allauth.account.models import Login
from allauth.account.stages import LoginStage
from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from .models import Person
from .utilities import is_rate_limited


def available() -> bool:
    """Give the cutoff precedence over the rollout switch."""
    return (
        settings.ORCID_TRANSITION_ENABLED
        and timezone.now().date() <= settings.ORCID_TRANSITION_END
    )


def begin(request: HttpRequest, person: Person) -> HttpResponse:
    """Start an allauth challenge addressed only to the original verified email."""
    if (
        not available()
        or not person.is_active
        or not person.email_confirmed_at
        or person.legacy_orcid_pending != person.orcid_id
    ):
        return render(request, "orcid_reconnect.html", status=403)
    if is_rate_limited(request, "login"):
        raise PermissionDenied("Please try again later.")
    return perform_login(
        request,
        Login(
            user=person,
            email=person.email.lower(),
            redirect_url="/",
            state={"reconnect_orcid": person.orcid_id},
        ),
    )


class FinishReconnection(LoginStage):
    """Last stage only: no social account is created until email and MFA succeed."""

    key = "finish_orcid_reconnection"

    def handle(self) -> tuple:
        """Recheck the original identity and cutoff before persisting the link."""
        uid = self.login.state.get("reconnect_orcid")
        if not uid:
            return None, True
        with transaction.atomic():
            person = Person.objects.select_for_update().get(pk=self.login.user.pk)
            if (
                not available()
                or not person.is_active
                or not person.email_confirmed_at
                or person.orcid_id != uid
                or person.legacy_orcid_pending != uid
                or person.email.lower() != self.login.email
                or person.socialaccount_set.filter(provider="orcid").exists()
            ):
                return self.abort(), False
            SocialAccount.objects.create(user=person, provider="orcid", uid=uid)
            Person.objects.filter(pk=person.pk).update(legacy_orcid_pending="")
        return None, True
