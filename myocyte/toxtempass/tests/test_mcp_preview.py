"""Personal access and draft lifecycle through the preview HTTP boundary."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone

from toxtempass.tests.fixtures.factories import (
    AnswerFactory,
    AssayFactory,
    QuestionFactory,
    WorkspaceFactory,
    WorkspaceInvestigationFactory,
    WorkspaceMemberFactory,
)
from toxtempass.tests.test_api_contract import check

pytestmark = pytest.mark.django_db
BASE = "/api/preview/mcp/"
ACCOUNT = "/account/mcp/"


def grant(client, person, write=False):
    client.force_login(person)
    response = client.post(
        ACCOUNT, {"action": "issue", "scope": "draft" if write else "read"}
    )
    token = response.json()["grant"]
    client.logout()
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def test_mcp_deep_link_and_twelve_hour_grant(client):
    user = WorkspaceFactory().owner
    client.force_login(user)
    page = client.get(ACCOUNT, follow=True)
    assert page.redirect_chain == [(reverse("overview") + "?mcp=1", 302)]
    assert b'id="mcpAccessDialog"' in page.content
    assert b'data-bs-target="#mcpAccessDialog"' in page.content
    assert b"bootstrap.min.css" in page.content
    now = timezone.now()
    with patch("toxtempass.mcp_api.timezone.now", return_value=now):
        issued = client.post(ACCOUNT, {"action": "issue"})
    assert "no-store" in issued["Cache-Control"]
    assert issued.json()["expires_at"] == (now + timedelta(hours=12)).isoformat()
    assert not issued.json()["allow_drafts"]
    state = client.get(ACCOUNT, HTTP_ACCEPT="application/json")
    assert "grant" not in state.json() and state.json()["active"]
    assert "no-store" in state["Cache-Control"]
    auth = {"HTTP_AUTHORIZATION": "Bearer " + issued.json()["grant"]}
    with patch("toxtempass.mcp_api.timezone.now", return_value=now + timedelta(hours=11)):
        assert client.get(BASE + "me/", **auth).status_code == 200
    with patch("toxtempass.mcp_api.timezone.now", return_value=now + timedelta(hours=12)):
        assert client.get(BASE + "me/", **auth).status_code == 401


def test_duration_options_and_limit_do_not_replace_a_valid_grant_on_error(client):
    client.force_login(WorkspaceFactory().owner)
    now = timezone.now()
    with patch("toxtempass.mcp_api.timezone.now", return_value=now):
        issued = client.post(ACCOUNT, {"action": "issue", "hours": "744"}).json()
    assert issued["expires_at"] == (now + timedelta(days=31)).isoformat()
    for hours in ("0", "-1", "745", "744.5", "", "invalid"):
        assert (
            client.post(ACCOUNT, {"action": "issue", "hours": hours}).status_code == 400
        )
    auth = {"HTTP_AUTHORIZATION": "Bearer " + issued["grant"]}
    with patch("toxtempass.mcp_api.timezone.now", return_value=now + timedelta(days=30)):
        assert (
            client.get(BASE + "me/", **auth).json()["expires_at"] == issued["expires_at"]
        )
    with patch("toxtempass.mcp_api.timezone.now", return_value=now + timedelta(days=31)):
        assert client.get(BASE + "me/", **auth).status_code == 401


@pytest.mark.parametrize("mode", ["session", "persistent"])
def test_storage_hint_only_restricts_duration(client, mode):
    client.force_login(WorkspaceFactory().owner)
    url = ACCOUNT + "?storage=" + mode
    assert client.get(url).url == reverse("overview") + "?mcp=1&storage=" + mode
    choices = client.get(url, HTTP_ACCEPT="application/json").json()["choices"]
    assert choices == ([12] if mode == "session" else [12, 24, 72, 168, 336, 744])
    assert client.post(url, {"action": "issue", "hours": "745"}).status_code == 400
    if mode == "session":
        assert client.post(url, {"action": "issue", "hours": "744"}).status_code == 400
    assert client.post(url, {"action": "issue"}).status_code == 200
    assert 744 in client.get(ACCOUNT, HTTP_ACCEPT="application/json").json()["choices"]


def test_personal_checkout_and_revoke(client):
    workspace = WorkspaceFactory()
    user = workspace.owner
    q = QuestionFactory(subsection__section__question_set__label="mcp-read")
    assay = AssayFactory(
        study__investigation__owner=user, question_set=q.subsection.section.question_set
    )
    AnswerFactory(assay=assay, question=q, accepted=True, answer_text="Reviewed")
    other = AssayFactory(question_set=assay.question_set)
    auth = grant(client, user)
    me = BASE + "me/"
    for path in (me, BASE + "assays/", BASE + f"assays/{assay.pk}/"):
        check(client.get(path, **auth), path)
    assert client.get(me, **auth).json()["workspaces"][0]["id"] == workspace.pk
    assert client.get(BASE + "assays/", **auth).json()["assays"][0]["id"] == assay.pk
    assert client.get(BASE + f"assays/{assay.pk}/", **auth).json()["answers"][str(q.pk)][
        "accepted"
    ]
    assert client.get(BASE + f"assays/{other.pk}/", **auth).status_code == 404
    client.force_login(user)
    assert client.get(me).status_code == 401
    assert client.get(me, HTTP_AUTHORIZATION="Bearer ttw_example").status_code == 401
    revoked = client.post(ACCOUNT, {"action": "revoke"})
    assert not revoked.json()["active"] and "grant" not in revoked.json()
    assert client.get(me, **auth).status_code == 401
    assert client.get(BASE + "assays/", **auth).status_code == 401
    assert client.post(BASE + f"assays/{assay.pk}/sync/", **auth).status_code == 401


def test_sync_requires_write_and_never_accepts_or_overwrites(client):
    q = QuestionFactory(subsection__section__question_set__label="mcp-sync")
    locked = QuestionFactory(subsection=q.subsection)
    assay = AssayFactory(question_set=q.subsection.section.question_set)
    owner = assay.study.investigation.owner
    AnswerFactory(assay=assay, question=locked, accepted=True)
    path = BASE + f"assays/{assay.pk}/"
    key = str(q.pk)
    auth = grant(client, owner)
    initial = client.get(path, **auth).json()
    change = {"revision": None, "text": "Local draft", "abstained": False}
    body = {"template": initial["template"], "changes": {key: change}}

    def send():
        return client.post(path + "sync/", body, content_type="application/json", **auth)

    assert send().status_code == 403
    auth = grant(client, owner, write=True)
    change["accepted"] = True
    assert send().status_code == 400
    del change["accepted"]
    body["changes"][str(locked.pk)] = {
        **change,
        "revision": initial["answers"][str(locked.pk)]["revision"],
    }
    assert send().status_code == 409
    assert key not in client.get(path, **auth).json()["answers"]
    del body["changes"][str(locked.pk)]
    result = send()
    check(result, path + "sync/", "post")
    assert result.status_code == 200
    after = client.get(path, **auth).json()["answers"][key]
    assert after["text"] == "Local draft" and not after["accepted"]
    assert send().json() == result.json()
    change["text"] = "Conflicting draft"
    assert send().status_code == 409
    assert client.get(path, **auth).json()["answers"][key] == after


def test_shared_assay_membership_is_rechecked(client):
    link = WorkspaceInvestigationFactory()
    member = WorkspaceMemberFactory(workspace=link.workspace)
    q = QuestionFactory(subsection__section__question_set__label="mcp-shared")
    assay = AssayFactory(
        study__investigation=link.investigation,
        question_set=q.subsection.section.question_set,
    )
    auth = grant(client, member.user, write=True)
    path = BASE + "assays/"
    assert assay.pk in [a["id"] for a in client.get(path, **auth).json()["assays"]]
    detail = path + f"{assay.pk}/"
    assert client.get(detail, **auth).status_code == 200
    member.delete()
    assert client.get(detail, **auth).status_code == 404
    assert client.post(detail + "sync/", {}, **auth).status_code == 404
