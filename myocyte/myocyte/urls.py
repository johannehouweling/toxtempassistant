"""URL configuration for myocyte project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.1/topics/http/urls/

Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))

"""

from allauth.account import views as account_views
from allauth.account.decorators import secure_admin_login
from allauth.socialaccount import views as social_views
from allauth.socialaccount.providers.orcid import views as orcid
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth.views import (
    PasswordResetCompleteView,
    PasswordResetDoneView,
)
from django.contrib.sitemaps.views import sitemap
from django.urls import include, path
from toxtempass import (
    account,
    api,
    authentication,
    email_previews,
    error_views,
    mcp_api,
    seo,
    views,
)

from myocyte import settings

admin.site.login = secure_admin_login(admin.site.login)
handler400 = error_views.bad_request
handler403 = error_views.forbidden
handler404 = error_views.not_found
handler500 = error_views.server_error

urlpatterns = [
    path("account/security/", include("allauth.mfa.urls")),
    path("account/sessions/", include("allauth.usersessions.urls")),
    path(
        "account/reauthenticate/",
        account_views.reauthenticate,
        name="account_reauthenticate",
    ),
    path("login/", views.LoginView.as_view(), name="login"),
    path("login/", views.LoginView.as_view(), name="account_login"),
    path(
        "login/confirm-code/",
        account_views.confirm_login_code,
        name="account_confirm_login_code",
    ),
    path(
        "login/cancelled/",
        social_views.login_cancelled,
        name="socialaccount_login_cancelled",
    ),
    path("login/error/", social_views.login_error, name="socialaccount_login_error"),
    path("account/logout/", account_views.logout, name="account_logout"),
    path("account/inactive/", account_views.account_inactive, name="account_inactive"),
    path("admin/", admin.site.urls),
    # Crawler-facing endpoints
    path("robots.txt", seo.robots_txt, name="robots_txt"),
    path("sitemap.xml", sitemap, {"sitemaps": seo.SITEMAPS}, name="sitemap"),
    path("favicon.ico", seo.favicon, name="favicon"),
    path(
        "init/<slug:label>",
        views.init_db,
        name="init_db",
        # e.g., /init/v1 -> loads ToxTemp_v1.json questions into the database
    ),  # initializes database, meaning it creates the questions, sub/sections.
]

urlpatterns += [
    path("", views.AssayListView.as_view(), name="overview"),
    path("add/", views.new_form_view, name="add_new"),
    # Legal documents: full pages, and fragments (?partial=1) for the modals
    path(
        "terms/",
        views.legal_document,
        {"document": "terms"},
        name="terms_of_service",
    ),
    path("license/", views.legal_document, {"document": "license"}, name="license"),
    path("about/", views.about, name="about"),
    path("toxtemp/", views.toxtemp_questions, name="toxtemp_questions"),
    # Login stuff
    path("logout/", views.logout_view, name="logout"),
    path("login/orcid/", authentication.start_orcid, name="orcid_login"),
    path("login/signup/", views.signup, name="signup"),
    path(
        "login/signup/ror-organizations/",
        views.ror_organization_lookup,
        name="ror_organization_lookup",
    ),
    path("orcid/callback/", orcid.oauth2_callback, name="orcid_callback"),
    path("orcid/signup/", views.orcid_signup, name="orcid_signup"),
    # Password reset
    path(
        "password-reset/",
        views.PasswordResetRequestView.as_view(),
        name="password_reset",
    ),
    path(
        "password-reset/done/",
        PasswordResetDoneView.as_view(
            template_name="toxtempass/password_reset_done.html"
        ),
        name="password_reset_done",
    ),
    path(
        "password-reset/confirm/<uidb64>/<token>/",
        views.PasswordResetConfirmView.as_view(),
        name="password_reset_confirm",
    ),
    path(
        "password-reset/complete/",
        PasswordResetCompleteView.as_view(
            template_name="toxtempass/password_reset_complete.html"
        ),
        name="password_reset_complete",
    ),
    # Email confirmation and unsubscribe links ("resend" must come before <token>)
    path(
        "account/confirm-email/resend/",
        views.resend_confirmation_email,
        name="resend_confirmation_email",
    ),
    path("account/confirm-email/<str:token>/", views.confirm_email, name="confirm_email"),
    path("email/unsubscribe/<str:token>/", views.unsubscribe, name="unsubscribe"),
    # Beta flows
    path("beta/approve/<str:token>/", views.approve_beta, name="approve_beta"),
    path("beta/wait/", views.beta_wait, name="beta_wait"),
    # Admin beta management
    path(
        "beta/users/", views.AdminBetaUserListView.as_view(), name="admin_beta_user_list"
    ),
    path("beta/toggle-beta/", views.toggle_beta_admitted, name="toggle_beta_admitted"),
    # Staff KPI dashboard (aggregates only — see toxtempass/stats.py)
    path("stats/", views.stats_dashboard, name="stats_dashboard"),
    path("email-previews/", email_previews.index, name="email_previews"),
    path("error-previews/", error_views.previews, name="error_previews"),
    path("stats/data.json", views.stats_data, name="stats_data"),
    path("stats/export.csv", views.stats_export_csv, name="stats_export_csv"),
    # User preferences
    path(
        "settings/llm-model/",
        views.set_llm_preference,
        name="set_llm_preference",
    ),
    path("settings/email/", views.set_email_preference, name="set_email_preference"),
    # Account and privacy tabs of the user menu (see toxtempass/account.py)
    path("account/profile/", account.update_profile, name="account_update_profile"),
    path(
        "account/email/",
        account.request_email_change,
        name="account_request_email_change",
    ),
    path(
        "account/email/cancel/",
        account.cancel_email_change,
        name="account_cancel_email_change",
    ),
    path(
        "account/confirm-email-change/<str:token>/",
        account.confirm_email_change,
        name="account_confirm_email_change",
    ),
    path("account/password/", account.change_password, name="account_change_password"),
    path("account/orcid/unlink/", account.unlink_orcid, name="account_unlink_orcid"),
    path("account/credit/", account.set_credit_by_name, name="account_set_credit"),
    path("account/color-mode/", account.set_color_mode, name="account_set_color_mode"),
    path("account/shared-files/", account.shared_files, name="account_shared_files"),
    path("account/shared-files/stop/", account.stop_sharing, name="account_stop_sharing"),
    path(
        "account/shared-files/undo/",
        account.undo_stop_sharing,
        name="account_undo_stop_sharing",
    ),
    path("account/export/", account.export_toxtemps, name="account_export"),
    path(
        "account/delete/panel/",
        account.delete_account_panel,
        name="account_delete_panel",
    ),
    path("account/delete/", account.delete_account, name="account_delete"),
    path("account/deleted/", account.account_deleted, name="account_deleted"),
    # Investigation URLs
    path(
        "investigation/create/",
        views.create_or_update_investigation,
        name="create_investigation",
    ),
    path(
        "investigation/update/<int:pk>/",  # hard-coded in new.html
        views.create_or_update_investigation,
        name="update_investigation",
    ),
    path(
        "investigation/delete/<int:pk>/",  # hard-coded in new.html
        views.delete_investigation,
        name="delete_investigation",
    ),
    # Study URLs
    path("study/create/", views.create_or_update_study, name="create_study"),
    path(
        "study/update/<int:pk>/", views.create_or_update_study, name="update_study"
    ),  # hard-coded in new.html
    path(
        "study/delete/<int:pk>/", views.delete_study, name="delete_study"
    ),  # hard-coded in new.html
    # Assay URLs
    path("assay/create/", views.create_or_update_assay, name="create_assay"),
    path(
        "assay/gpt-allowed/<int:pk>",
        views.initial_gpt_allowed_for_assay,
        name="assay_gpt_allowed",
    ),
    path(
        "assay/scheduled-or-busy/<int:pk>",
        views.get_assay_is_busy_or_scheduled,
        name="assay_scheduled_or_busy",
    ),
    path(
        "assay/update/<int:pk>/", views.create_or_update_assay, name="update_assay"
    ),  # hard-coded in new.html
    path(
        "assay/delete/<int:pk>/", views.delete_assay, name="delete_assay"
    ),  # hard-coded in new.html
    path(
        "assay/<int:assay_id>/answer/",
        views.answer_assay_questions,
        name="answer_assay_questions",
    ),
]
# Version History

urlpatterns += [
    path(
        "assay/<int:assay_id>/answer/question/<int:question_id>/version-history/",
        views.get_version_history,
        name="get_version_history",
    ),
]
# Exports

urlpatterns += [
    path(
        "assay/<int:assay_id>/answer/time-sync/",
        views.assay_time_sync,
        name="assay_time_sync",
    ),
    path(
        "assay/<int:assay_id>/answer/hasfeedback/",
        views.assay_hasfeedback,
        name="assay_hasfeedback",
    ),
    path(
        "assay/<int:assay_id>/answer/feedback/",
        views.assay_feedback,
        name="assay_feedback",
    ),
    path(
        "assay/<int:assay_id>/answer/export/<str:export_type>/",
        views.export_assay,
        name="export_assay",
    ),
]

# Filter Investigation and Study for the first menu on new.html
# (so we only show hierachical options and not all)

urlpatterns += [
    # Other paths
    path(
        "filter-studies-by-investigation/<int:investigation_id>/",
        views.get_filtered_studies,
        name="filter_studie_by_investigation",
    ),
    path(
        "filter-assays-by-study/<int:study_id>/",
        views.get_filtered_assays,
        name="filter_assays_by_study",
    ),
]

# workspace URLs
urlpatterns += [
    path("workspace/create/", views.create_or_update_workspace, name="create_workspace"),
    path(
        "workspace/update/<int:pk>/",
        views.create_or_update_workspace,
        name="update_workspace",
    ),
    path("workspace/delete/<int:pk>/", views.delete_workspace, name="delete_workspace"),
    path(
        "workspace/<int:pk>/member/add/",
        views.add_workspace_member,
        name="add_workspace_member",
    ),
    path(
        "workspace/<int:pk>/member/add-email/",
        views.add_workspace_member_by_email,
        name="add_workspace_member_by_email",
    ),
    path(
        "workspace/<int:pk>/member/remove-email/",
        views.remove_workspace_member_by_email,
        name="remove_workspace_member_by_email",
    ),
    path(
        "workspace/<int:pk>/member/<int:user_id>/remove/",
        views.remove_workspace_member,
        name="remove_workspace_member",
    ),
    path(
        "workspace/<int:pk>/invitation/<int:invitation_id>/cancel/",
        views.cancel_workspace_invitation,
        name="cancel_workspace_invitation",
    ),
    path(
        "workspace/invitation/<int:pk>/",
        views.workspace_invitation,
        name="workspace_invitation",
    ),
    path(
        "workspace/invitation/<int:pk>/respond/",
        views.respond_workspace_invitation,
        name="respond_workspace_invitation",
    ),
    path("workspace/<int:pk>/tokens/", api.list_tokens, name="workspace_tokens"),
    path(
        "workspace/<int:pk>/tokens/create/",
        api.create_token,
        name="workspace_token_create",
    ),
    path(
        "workspace/<int:pk>/tokens/<int:token_id>/revoke/",
        api.revoke_token,
        name="workspace_token_revoke",
    ),
    # Data API. "preview" has no stability promise until the contract is agreed;
    # the frozen version will live under api/v1/ (see toxtempass/api.py).
    path("account/mcp/", mcp_api.account, name="mcp_account"),
    path("account/mcp/history/", mcp_api.history, name="mcp_history"),
    path("api/preview/mcp/me/", mcp_api.me, name="mcp_me"),
    path("api/preview/mcp/isa/", mcp_api.isa, name="mcp_isa"),
    path("api/preview/mcp/assays/", mcp_api.assays, name="mcp_assays"),
    path("api/preview/mcp/assays/<int:assay_id>/", mcp_api.checkout, name="mcp_checkout"),
    path("api/preview/mcp/assays/<int:assay_id>/sync/", mcp_api.sync, name="mcp_sync"),
    path("api/preview/", api.api_root, name="api_root"),
    path("api/preview/openapi.json", api.api_openapi, name="api_openapi"),
    path("api/preview/docs/", api.api_docs, name="api_docs"),
    path("api/preview/assays/", api.api_assay_list, name="api_assay_list"),
    path(
        "api/preview/assays/<int:assay_id>/",
        api.api_assay_detail,
        name="api_assay_detail",
    ),
    path(
        "api/preview/assays/<int:assay_id>/history/<uuid:version_id>/",
        api.api_assay_version,
        name="api_assay_version",
    ),
    path(
        "api/preview/assays/<int:assay_id>/pdf/",
        api.api_assay_pdf,
        name="api_assay_pdf",
    ),
    path(
        "api/preview/pdf-jobs/<uuid:job_id>/",
        api.api_pdf_job,
        name="api_pdf_job",
    ),
    path(
        "api/preview/pdf-jobs/<uuid:job_id>/file/",
        api.api_pdf_job_file,
        name="api_pdf_job_file",
    ),
    path(
        "workspace/<int:pk>/assay/add/",
        views.add_workspace_assay,
        name="add_workspace_assay",
    ),
    path(
        "workspace/<int:pk>/assay/<int:assay_id>/remove/",
        views.remove_workspace_assay,
        name="remove_workspace_assay",
    ),
]

urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
