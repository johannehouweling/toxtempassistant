"""Staff email samples must not send mail or use live recipients."""

import pytest
from bs4 import BeautifulSoup
from django.urls import reverse

from toxtempass.models import EmailLog
from toxtempass.tests.fixtures.factories import AdminFactory, PersonFactory

pytestmark = pytest.mark.django_db


def test_email_previews_require_staff(client):
    url = reverse("email_previews")
    assert client.get(url).status_code == 302
    client.force_login(PersonFactory())
    assert client.get(url).status_code == 302


def test_staff_can_preview_without_delivery(client, mailoutbox):
    staff = AdminFactory()
    client.force_login(staff)
    before = EmailLog.objects.count()
    response = client.get(reverse("email_previews"))
    assert response.status_code == 200
    messages = response.context["examples"]
    assert len(messages) == 18
    gallery = BeautifulSoup(response.content, "html.parser")
    frames = gallery.select("iframe[sandbox][srcdoc]")
    assert len(frames) == len(messages)
    for frame in frames:
        assert not frame["sandbox"]
        document = BeautifulSoup(frame["srcdoc"], "html.parser")
        assert document.h1 and not document.select("a[href]")
    for item in messages:
        assert item["subject"].startswith("[ToxTempAssistant] ")
        assert "<html" in item["html"] and item["text"].strip()
        assert staff.email not in item["html"]
    assert EmailLog.objects.count() == before and not mailoutbox
