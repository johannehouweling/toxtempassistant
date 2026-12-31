"""Browser responses, standalone pages and staff-only previews."""

import pytest
from bs4 import BeautifulSoup
from django.test import Client
from django.urls import get_resolver, reverse
from error_pages import PAGES, page

from toxtempass.tests.fixtures.factories import AdminFactory, PersonFactory


@pytest.mark.parametrize("key", PAGES)
def test_pages_are_standalone(key):
    doc = BeautifulSoup(page(key), "html.parser")
    assert doc.h1.text == PAGES[key][0]
    assert doc.select_one("header svg.bi.bi-clipboard-heart")
    assert doc.select_one("svg.art") and doc.select_one("a.btn-solid")
    assert not doc.select("link, script, [src], form")
    assert "noindex" in doc.select_one("meta[name=robots]")["content"]
    assert ".btn-solid" in doc.style.text
    if key in {"500", "502", "503", "504"}:
        link = doc.find("a", string="Check service status")
        assert link["href"] == "https://status.bigcat-bioinformatics.org/target/toxtempassistant.html"
        assert "noreferrer" in link["rel"]
    else:
        assert doc.find("a", string="About the project")["href"] == "/about/"


@pytest.mark.parametrize("status", [400, 403, 404, 500])
def test_handlers_need_no_database_or_request_context(rf, status):
    handler = get_resolver().resolve_error_handler(status)
    request = rf.get("/private-record/", HTTP_ACCEPT="text/html")
    kwargs = {} if status == 500 else {"exception": Exception("private-detail")}
    response = handler(request, **kwargs)
    assert response.status_code == status
    assert response.content.decode() == page(str(status))
    assert b"private" not in response.content and response["Cache-Control"] == "no-store"


@pytest.mark.django_db
def test_missing_browser_page_and_csrf(settings):
    settings.DEBUG = False
    browser = Client(enforce_csrf_checks=True, HTTP_ACCEPT="text/html")
    response = browser.get("/not-a-real-page/")
    assert response.status_code == 404 and response.content.decode() == page("404")
    response = browser.post(reverse("login"), {})
    assert response.status_code == 403 and response.content.decode() == page("csrf")


@pytest.mark.parametrize(
    "path,headers",
    [
        ("/api/preview/mcp/missing/", {}),
        ("/api/missing/", {}),
        ("/missing/", {"HTTP_ACCEPT": "application/json"}),
        ("/missing/", {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}),
        ("/missing/", {"HTTP_SEC_FETCH_DEST": "empty"}),
    ],
)
def test_non_navigation_keeps_django_default(rf, path, headers):
    handler = get_resolver().resolve_error_handler(404)
    response = handler(rf.get(path, **headers), Exception())
    assert response.status_code == 404 and b"ToxTempAssistant" not in response.content


@pytest.mark.django_db
def test_preview_is_staff_only_and_does_not_raise_errors(client, mailoutbox):
    url = reverse("error_previews")
    client.force_login(PersonFactory())
    assert client.get(url).status_code == 302
    client.force_login(AdminFactory())
    response = client.get(url, {"page": "500"})
    assert response.status_code == 200
    frame = BeautifulSoup(response.content, "html.parser").select_one("iframe[sandbox]")
    assert frame["srcdoc"] == page("500")
    assert not mailoutbox
