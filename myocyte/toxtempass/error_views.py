"""Browser-only error responses without a request context or application queries."""

from django.contrib.admin.views.decorators import staff_member_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.views import csrf, defaults
from django.views.decorators.http import require_safe
from error_pages import PAGES, page


def _browser(request: HttpRequest) -> bool:
    if request.path_info.startswith(("/api/", "/account/mcp/")) or any(
        part in request.path_info for part in ("/export/", "/download/", "/files/")
    ):
        return False
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return False
    if request.headers.get("Sec-Fetch-Dest", "document") != "document":
        return False
    return request.get_preferred_type(["text/html", "application/json"]) == "text/html"


def _response(key: str) -> HttpResponse:
    return HttpResponse(
        page(key),
        status=403 if key == "csrf" else int(key),
        headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"},
    )


def bad_request(request: HttpRequest, exception: Exception) -> HttpResponse:
    """Handle malformed browser requests."""
    if _browser(request):
        return _response("400")
    return defaults.bad_request(request, exception)


def forbidden(request: HttpRequest, exception: Exception) -> HttpResponse:
    """Do not disclose record or permission details."""
    if _browser(request):
        return _response("403")
    return defaults.permission_denied(request, exception)


def not_found(request: HttpRequest, exception: Exception) -> HttpResponse:
    """Show the same recovery advice for all missing pages."""
    if _browser(request):
        return _response("404")
    return defaults.page_not_found(request, exception)


def server_error(request: HttpRequest) -> HttpResponse:
    """Keep the last-resort response independent of Django templates."""
    if _browser(request):
        return _response("500")
    return defaults.server_error(request)


def csrf_failure(request: HttpRequest, reason: str = "") -> HttpResponse:
    """Offer form recovery without echoing the rejection reason."""
    if _browser(request):
        return _response("csrf")
    return csrf.csrf_failure(request, reason=reason)


@staff_member_required(login_url="/login/")
@require_safe
def previews(request: HttpRequest) -> HttpResponse:
    """Render one inert sample at a time, without raising an actual exception."""
    key = request.GET.get("page", "404")
    if key not in PAGES:
        key = "404"
    return render(
        request,
        "admin/error_previews.html",
        {"pages": PAGES, "key": key, "document": page(key)},
    )
