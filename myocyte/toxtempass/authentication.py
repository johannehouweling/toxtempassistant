"""Browser authentication and absolute session deadlines."""

from collections.abc import Callable
from datetime import datetime, timedelta

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.internal.flows.reauthentication import did_recently_reauthenticate
from allauth.account.models import EmailAddress, Login
from allauth.account.signals import email_confirmed
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.mfa.adapter import DefaultMFAAdapter
from allauth.mfa.models import Authenticator
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.adapter import get_adapter as social_adapter
from allauth.socialaccount.models import SocialAccount, SocialLogin
from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.signals import user_logged_in
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.dispatch import receiver
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from . import config, utilities
from .models import Person, WorkspaceRole


class AccountAdapter(DefaultAccountAdapter):
    def format_email_subject(self, subject: str) -> str:
        """Match the campaign's hostname prefix without adding allauth's twice."""
        return utilities.account_mail_prefix() + str(subject)

    def send_mail(self, template_prefix: str, email: str, context: dict) -> None:
        """Use the configured site in the shared email footer."""
        super().send_mail(
            template_prefix, email, {**context, "site_url": settings.SITE_URL}
        )

    def get_login_stages(self) -> list[str]:
        """Keep #381 reconciliation after every normal login challenge."""
        stages = super().get_login_stages()
        if config._orcid_transition_enabled:
            stages.append("toxtempass.orcid_transition.FinishReconnection")
        return stages

    def is_login_by_code_required(self, login: Login) -> bool:
        """Verify returning accounts and require independent proof for #381."""
        if login.state.get("reconnect_orcid"):
            return True
        if login.user and not login.signup and not login.user.email_confirmed_at:
            return True
        return super().is_login_by_code_required(login)


@receiver(email_confirmed, dispatch_uid="tta_verified_primary")
def record_confirmation(email_address: EmailAddress, **kwargs) -> None:
    """Keep the original first verification date for the current address."""
    if email_address.primary and email_address.verified:
        Person.objects.filter(
            pk=email_address.user_id,
            email__iexact=email_address.email,
            email_confirmed_at__isnull=True,
        ).update(email_confirmed_at=timezone.now())


@require_http_methods(["GET", "POST"])
def start_orcid(request: HttpRequest) -> HttpResponse:
    """Bind the intended account to allauth's provider state on explicit consent."""
    linking = request.user.is_authenticated
    if linking and not recent(request):
        return redirect(reverse("account_reauthenticate", query={"next": request.path}))
    provider = social_adapter().get_provider(request, "orcid")
    process = "connect" if linking else "login"
    if request.method == "GET":
        return render(
            request,
            "socialaccount/login.html",
            {"provider": provider, "process": process},
        )
    return provider.redirect(request, process, data={"person": request.user.pk})


class OrcidAdapter(DefaultSocialAccountAdapter):
    def pre_social_login(self, request: HttpRequest, sociallogin: SocialLogin) -> None:
        """Distinguish explicit linking, returning researchers and first signup."""
        uid = sociallogin.account.uid
        data = sociallogin.state.get("data") or {}
        if (
            not uid
            or sociallogin.account.provider != "orcid"
            or "person" not in data
            or data["person"] != request.user.pk
        ):
            raise PermissionDenied
        if request.user.is_authenticated:
            if not recent(request):
                raise ImmediateHttpResponse(redirect("account_reauthenticate"))
            with transaction.atomic():
                person = Person.objects.select_for_update().get(pk=request.user.pk)
                if (person.orcid_id and person.orcid_id != uid) or Person.objects.filter(
                    orcid_id=uid
                ).exclude(pk=person.pk).exists():
                    raise PermissionDenied
                if sociallogin.is_existing and sociallogin.user.pk != person.pk:
                    raise PermissionDenied
                if not sociallogin.is_existing:
                    SocialAccount.objects.create(user=person, provider="orcid", uid=uid)
                person.orcid_id = uid
                person.legacy_orcid_pending = ""
                person.save(update_fields=["orcid_id", "legacy_orcid_pending"])
            raise ImmediateHttpResponse(redirect("overview"))
        if sociallogin.is_existing:
            if sociallogin.user.orcid_id != uid:
                raise PermissionDenied
            return
        person = Person.objects.filter(orcid_id=uid).first()
        if person:
            if not config._orcid_transition_enabled:
                raise ImmediateHttpResponse(
                    render(request, "orcid_reconnect.html", status=403)
                )
            from . import orcid_transition

            raise ImmediateHttpResponse(orcid_transition.begin(request, person))
        request.session["orcid_signup"] = {
            "uid": uid,
            "first_name": sociallogin.user.first_name,
            "last_name": sociallogin.user.last_name,
            "started": timezone.now().timestamp(),
        }
        raise ImmediateHttpResponse(redirect("orcid_signup"))


class MFAAdapter(DefaultMFAAdapter):
    def can_delete_authenticator(self, authenticator: Authenticator) -> bool:
        """Do not allow mandatory TOTP to be turned off by its owner."""
        user = authenticator.user
        if config._staff_mfa_required and (user.is_staff or user.is_superuser):
            return authenticator.type != "totp"
        return super().can_delete_authenticator(authenticator)

    def encrypt(self, text: str) -> str:
        """Protect authenticator material with the dedicated deployment key."""
        return Fernet(settings.MFA_ENCRYPTION_KEY).encrypt(text.encode()).decode()

    def decrypt(self, encrypted_text: str) -> str:
        """Read only authenticated ciphertext."""
        return Fernet(settings.MFA_ENCRYPTION_KEY).decrypt(encrypted_text).decode()


def recent(request: HttpRequest) -> bool:
    """Accept a recent full login or an explicit allauth reauthentication."""
    started = datetime.fromisoformat(request.session["tta_login_at"])
    return (
        (timezone.now() - started).total_seconds()
        < settings.ACCOUNT_REAUTHENTICATION_TIMEOUT
        or did_recently_reauthenticate(request)
    )


def require_recent(request: HttpRequest) -> JsonResponse | None:
    """JSON clients retry manually after allauth reauthentication; never replay writes."""
    if not recent(request):
        return JsonResponse(
            {
                "success": False,
                "error": "Confirm your identity and retry.",
                "reauthenticate": reverse("account_reauthenticate"),
            },
            status=401,
        )
    return None


def _hours(user: Person) -> int:
    if user.is_superuser:
        return 8
    if user.is_staff:
        return 12
    if user.workspace_memberships.filter(
        role__in=(WorkspaceRole.OWNER, WorkspaceRole.ADMIN)
    ).exists():
        return 24
    return 168


@receiver(user_logged_in, dispatch_uid="tta_session_deadline")
def start_session(request: HttpRequest, user: Person, **kwargs) -> None:
    """Start the fixed deadline only once authentication has completed."""
    now = timezone.now()
    request.session["tta_login_at"] = now.isoformat()
    request.session.set_expiry(now + timedelta(hours=_hours(user)))


def session_policy(get_response: Callable) -> Callable:
    """Expire legacy sessions; promotions shorten but never extend a deadline."""

    def middleware(request: HttpRequest) -> HttpResponse:
        # #381: invalidate even challenges that have already reached the MFA stage.
        pending = request.session.get("account_login") or {}
        if pending.get("state", {}).get("reconnect_orcid") and (
            not config._orcid_transition_enabled
            or timezone.now().date() > config._orcid_transition_end
        ):
            from allauth.account.internal.stagekit import clear_login

            clear_login(request)
        user = request.user
        if user.is_authenticated:
            started = request.session.get("tta_login_at")
            if not started:
                logout(request)
            else:
                deadline = datetime.fromisoformat(started) + timedelta(hours=_hours(user))
                if timezone.now() >= deadline:
                    logout(request)
                elif deadline < request.session.get_expiry_date():
                    request.session.set_expiry(deadline)
        if (
            config._staff_mfa_required
            and request.user.is_authenticated
            and (user.is_staff or user.is_superuser)
            and not user.authenticator_set.filter(type="totp").exists()
            and not request.path.startswith("/account/confirm-email/")
            and request.path
            not in {
                reverse(name)
                for name in (
                    "mfa_index",
                    "mfa_activate_totp",
                    "account_reauthenticate",
                    "logout",
                    "resend_confirmation_email",
                )
            }
        ):
            return redirect(
                "mfa_activate_totp" if user.email_confirmed_at else "mfa_index"
            )
        return get_response(request)

    return middleware
