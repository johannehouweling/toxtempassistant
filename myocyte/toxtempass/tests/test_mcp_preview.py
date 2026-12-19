"""Personal access and draft lifecycle through the preview HTTP boundary."""

import pytest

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
    token = response.context["grant"]
    client.logout()
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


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
    client.post(ACCOUNT, {"action": "revoke"})
    assert client.get(me, **auth).status_code == 401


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
