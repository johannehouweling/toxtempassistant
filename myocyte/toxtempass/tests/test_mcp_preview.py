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
    return {"HTTP_X_TTA_MCP_VERSION": "1", "HTTP_AUTHORIZATION": f"Bearer {token}"}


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
    auth = {
        "HTTP_X_TTA_MCP_VERSION": "1",
        "HTTP_AUTHORIZATION": "Bearer " + issued.json()["grant"],
    }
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
    auth = {
        "HTTP_X_TTA_MCP_VERSION": "1",
        "HTTP_AUTHORIZATION": "Bearer " + issued["grant"],
    }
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
    assert "author_email" not in client.get(me, **auth).json()
    assert "author_email" not in client.get(me, {"approval": "1"}, **auth).json()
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
    from uuid import uuid4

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
    approval = client.get(BASE + "me/", {"approval": "1"}, **auth)
    check(approval, BASE + "me/")
    assert approval.json()["author_email"] == owner.email
    assert "author_email" not in client.get(BASE + "me/", **auth).json()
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
    body.update(session_uuid=str(uuid4()), sync_uuid=str(uuid4()))
    result = send()
    check(result, path + "sync/", "post")
    assert result.status_code == 200
    after = client.get(path, **auth).json()["answers"][key]
    assert after["text"] == "Local draft" and not after["accepted"]
    assert send().json() == result.json()
    change.update(revision=after["revision"], text="Different payload")
    assert send().status_code == 409
    change["revision"] = None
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


def test_online_authoring_requires_separate_grant_and_parent_change(client):
    from guardian.shortcuts import assign_perm, remove_perm

    from toxtempass.models import Assay, Investigation

    user = WorkspaceFactory().owner
    other = WorkspaceFactory().owner
    qs = QuestionFactory(
        subsection__section__question_set__label="authoring"
    ).subsection.section.question_set
    auth = grant(client, user, write=True)

    def create(**body):
        return client.post(BASE + "isa/", body, content_type="application/json", **auth)

    assert create(level="investigation", title="Project").status_code == 403
    client.force_login(user)
    issued = client.post(
        ACCOUNT, {"action": "issue", "scope": "draft", "create": "yes"}
    ).json()
    auth = {
        "HTTP_X_TTA_MCP_VERSION": "1",
        "HTTP_AUTHORIZATION": "Bearer " + issued["grant"],
    }
    client.logout()
    assert client.get(BASE + "me/", **auth).json()["permissions"]["create"]
    inv = create(level="investigation", title="Project").json()["id"]
    parent = Investigation.objects.get(pk=inv)
    assert parent.owner == user
    study = create(level="study", parent_id=inv, title="Pilot").json()["id"]
    data = {
        "level": "assay",
        "parent_id": study,
        "title": "Example",
        "description": "Synthetic example",
        "question_set_id": qs.pk,
    }
    assert create(**data, accepted=True).status_code == 400
    created = create(**data)
    assert created.status_code == 201
    check(created, BASE + "isa/", "post")
    check(client.get(BASE + "isa/", **auth), BASE + "isa/")
    assay = Assay.objects.get(pk=created.json()["id"])
    assert assay.created_by == user and assay.question_set == qs
    assert client.get(BASE + f"assays/{assay.pk}/", **auth).json()["can_draft"]
    tree = client.get(BASE + "isa/", **auth).json()
    assert any(
        row["id"] == assay.pk and row["study_id"] == study for row in tree["assays"]
    )
    assert any(s["id"] == study and s["can_create"] for s in tree["studies"])
    assert create(**data).status_code == 409
    remove_perm("change_investigation", user, parent)
    assert create(**{**data, "title": "Denied"}).status_code == 403
    foreign = Investigation.objects.create(owner=other, title="Private")
    assert create(level="study", parent_id=foreign.pk, title="Denied").status_code == 403
    assign_perm("view_investigation", user, foreign)
    assert (
        create(level="study", parent_id=foreign.pk, title="Still denied").status_code
        == 403
    )


def test_contract_required_for_reads_and_writes(client):
    auth = grant(client, WorkspaceFactory().owner, write=True)
    for version in (None, "0", "2"):
        headers = {"HTTP_AUTHORIZATION": auth["HTTP_AUTHORIZATION"]}
        if version is not None:
            headers["HTTP_X_TTA_MCP_VERSION"] = version
        for response in (
            client.get(BASE + "me/", **headers),
            client.post(BASE + "isa/", **headers),
            client.post(BASE + "assays/1/sync/", **headers),
        ):
            assert response.status_code == 412
            assert response.json()["api_version"] == 1
    me = client.get(BASE + "me/", **{**auth, "HTTP_X_TTA_MCP_VERSION": "1"}).json()
    assert me["api_version"] == 1 and me["permissions"] == {
        "read": True,
        "drafts": True,
        "create": False,
    }


def test_mcp_badge_tracks_only_current_users_unexpired_grant(client):
    user = WorkspaceFactory().owner
    client.force_login(user)

    def visible():
        html = client.get(reverse("overview")).content.decode()
        badge = html.split('id="mcpAccessBadge"', 1)[1].split("</span>", 1)[0]
        assert "theme-danger" in badge and "Access granted" in badge
        return "hidden" not in badge

    assert not visible()
    client.post(ACCOUNT, {"action": "issue"})
    assert visible()
    client.force_login(WorkspaceFactory().owner)
    assert not visible()
    client.force_login(user)
    with patch(
        "django.utils.timezone.now", return_value=timezone.now() + timedelta(hours=13)
    ):
        assert not visible()
    assert visible()
    client.post(ACCOUNT, {"action": "revoke"})
    assert not visible()


def test_isa_batch_is_atomic_and_rechecks_parent(client):
    from guardian.shortcuts import remove_perm

    from toxtempass.models import Assay, Investigation, Study

    user = WorkspaceFactory().owner
    qs = QuestionFactory(
        subsection__section__question_set__label="batch"
    ).subsection.section.question_set
    client.force_login(user)
    issued = client.post(ACCOUNT, {"action": "issue", "create": "yes"}).json()
    client.logout()
    body = {
        "level": "assay",
        "title": "Example",
        "question_set_id": qs.pk,
        "description": "Example assay",
        "new_investigation": "Project",
        "new_study": "Pilot",
    }

    def create(**changes):
        return client.post(
            BASE + "isa/",
            {**body, **changes},
            content_type="application/json",
            HTTP_X_TTA_MCP_VERSION="1",
            HTTP_AUTHORIZATION="Bearer " + issued["grant"],
        )

    assert create(description=" ").status_code == 400
    assert not Investigation.objects.filter(owner=user, title="Project").exists()
    result = create()
    assert result.status_code == 201
    check(result, BASE + "isa/", "post")
    assay = Assay.objects.get(pk=result.json()["id"])
    assert assay.study.title == "Pilot" and assay.study.investigation.owner == user
    assert assay.study.created_by == user and assay.created_by == user
    assert create().status_code == 409
    inv = assay.study.investigation
    assert create(parent_id=inv.pk).status_code == 400
    del body["new_investigation"]
    assert create(parent_id=inv.pk, new_study="Follow-up").status_code == 201
    user.mcp_study_limit = user.mcp_assay_limit = 3
    user.save(update_fields=["mcp_study_limit", "mcp_assay_limit"])
    remove_perm("change_investigation", user, inv)
    assert create(parent_id=inv.pk, new_study="Denied").status_code == 403
    assert not Study.objects.filter(investigation=inv, title="Denied").exists()


def test_mcp_hourly_creation_limits(client):
    from toxtempass.models import Investigation, Study

    user = WorkspaceFactory().owner
    qs = QuestionFactory(
        subsection__section__question_set__label="hourly"
    ).subsection.section.question_set

    def authorize(person):
        client.force_login(person)
        token = client.post(ACCOUNT, {"action": "issue", "create": "yes"}).json()["grant"]
        client.logout()
        return {"HTTP_X_TTA_MCP_VERSION": "1", "HTTP_AUTHORIZATION": "Bearer " + token}

    auth = authorize(user)

    def create(level, title, **fields):
        return client.post(
            BASE + "isa/",
            {"level": level, "title": title, **fields},
            content_type="application/json",
            **auth,
        )

    now = timezone.now()
    with patch("toxtempass.mcp_api.timezone.now", return_value=now):
        inv = create("investigation", "One").json()["id"]
        assert create("investigation", "Two").status_code == 201
        auth = authorize(user)
        denied = create("investigation", "Three")
        assert denied.status_code == 429 and denied["Retry-After"] == "3600"
        check(denied, BASE + "isa/", "post")
        assert (
            denied.json()["level"] == "investigation"
            and "maintainer" in denied.json()["error"]
        )
        study = create("study", "One", parent_id=inv).json()["id"]
        assert create("study", "Two", parent_id=inv).status_code == 201
        assert create("study", "Three", parent_id=inv).status_code == 429
        args = {"description": "Example", "question_set_id": qs.pk}
        for title in ("One", "Two"):
            assert create("assay", title, parent_id=study, **args).status_code == 201
        assert create("assay", "Three", parent_id=study, **args).status_code == 429
        user.mcp_investigation_limit = 3
        user.mcp_study_limit = 3
        user.save(update_fields=["mcp_investigation_limit", "mcp_study_limit"])
        batch = {**args, "new_investigation": "Batch", "new_study": "Batch"}
        assert create("assay", "Test", **batch).json()["level"] == "assay"
        assert not Investigation.objects.filter(owner=user, title="Batch").exists()
        assert not Study.objects.filter(investigation__owner=user, title="Batch").exists()
        user.mcp_assay_limit = 3
        user.save(update_fields=["mcp_assay_limit"])
        assert create("assay", "Test", **batch).status_code == 201
    with patch(
        "toxtempass.mcp_api.timezone.now", return_value=now + timedelta(minutes=59)
    ):
        assert create("investigation", "Three")["Retry-After"] == "60"
    with patch("toxtempass.mcp_api.timezone.now", return_value=now + timedelta(hours=1)):
        assert create("investigation", "Three").status_code == 201
    other = WorkspaceFactory().owner
    auth = authorize(other)
    assert create("investigation", "One").status_code == 201
    other.mcp_investigation_limit = 0
    other.save(update_fields=["mcp_investigation_limit"])
    disabled = create("investigation", "Disabled")
    assert disabled.status_code == 429 and "Retry-After" not in disabled
    assert disabled.json()["limit"] == 0


def test_person_admin_has_mcp_limits(client):
    from toxtempass.tests.fixtures.factories import PersonFactory

    client.force_login(PersonFactory(is_staff=True, is_superuser=True))
    user = PersonFactory()
    page = client.get(reverse("admin:toxtempass_person_change", args=[user.pk]))
    for level in ("investigation", "study", "assay"):
        assert f'name="mcp_{level}_limit"' in page.content.decode()


def test_restore_own_sync_only_while_revision_is_current(client):
    from uuid import uuid4

    q = QuestionFactory(subsection__section__question_set__label="restore")
    assay = AssayFactory(question_set=q.subsection.section.question_set)
    owner = assay.study.investigation.owner
    AnswerFactory(assay=assay, question=q, accepted=False, answer_text="Before")
    path = BASE + f"assays/{assay.pk}/"
    key = str(q.pk)
    auth = grant(client, owner, write=True)
    initial = client.get(path, **auth).json()
    body = {
        "template": initial["template"],
        "session_uuid": str(uuid4()),
        "sync_uuid": str(uuid4()),
        "changes": {
            key: {
                "revision": initial["answers"][key]["revision"],
                "text": "After",
                "abstained": False,
            }
        },
    }
    assert (
        client.post(
            path + "sync/", body, content_type="application/json", **auth
        ).status_code
        == 200
    )
    client.force_login(owner)
    url = "/account/mcp/history/"
    assert body["session_uuid"] in client.get(url).content.decode()
    form = {"batch": body["sync_uuid"], "assay": assay.pk, "question": key}
    assert client.post(url, form).status_code == 302
    assert client.get(path, **auth).json()["answers"][key]["text"] == "Before"
    assert client.post(url, form).status_code == 409


def test_questionnaires_are_listed_newest_first(client):
    older, newer = (
        QuestionFactory(
            subsection__section__question_set__label=label
        ).subsection.section.question_set
        for label in ("older", "newer")
    )
    assert older.created_at < newer.created_at
    auth = grant(client, WorkspaceFactory().owner)
    listed = client.get(BASE + "isa/", **auth).json()["questionnaires"]
    assert [q["id"] for q in listed] == [newer.pk, older.pk]
