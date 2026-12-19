"""The OpenAPI file is the API contract; these tests hold the code to it.

``toxtempass/openapi/preview.yaml`` is written by hand and is what partners read.
Here every route must be in it, every real response must validate against it
(including the status code, headers and the absence of undocumented fields), and
the file itself must be a valid OpenAPI document. Breaking changes to a frozen
version are caught separately in CI (``oasdiff``, .github/workflows/api-contract.yml).
"""

import io
import re
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from django.http import FileResponse
from django.urls import get_resolver, resolve, reverse
from jsonschema import Draft202012Validator
from openapi_spec_validator import validate as validate_openapi
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from toxtempass import question_iris
from toxtempass.models import (
    ApiPdfJob,
    Person,
    Question,
    Section,
    Subsection,
    WorkspaceApiToken,
    WorkspaceInvestigation,
)
from toxtempass.tests.fixtures.factories import (
    AnswerFactory,
    AssayFactory,
    InvestigationFactory,
    QuestionFactory,
    QuestionSetFactory,
    SectionFactory,
    StudyFactory,
    SubsectionFactory,
    WorkspaceFactory,
)
from toxtempass.tests.history_helpers import age_history

pytestmark = pytest.mark.django_db

SPEC_FILE = Path(__file__).parents[1] / "openapi" / "preview.yaml"
SPEC = yaml.safe_load(SPEC_FILE.read_text(encoding="utf-8"))
REGISTRY = Registry().with_resource(
    "urn:spec", Resource.from_contents(SPEC, default_specification=DRAFT202012)
)
# Served for humans and tools, not part of the data API itself.
NOT_IN_CONTRACT = {"api_docs", "api_openapi"}


def _resolve_ref(node: dict) -> dict:
    """Follow a ``#/components/...`` reference to the object it points at."""
    while "$ref" in node:
        target = SPEC
        for part in node["$ref"].removeprefix("#/").split("/"):
            target = target[part]
        node = target
    return node


def _spec_path(url_path: str) -> str:
    """Return the spec's path template for a real URL, e.g. ``.../{assay_id}/``."""
    route = "/" + str(resolve(url_path).route).lstrip("^").rstrip("$")
    out = route
    for kwarg in resolve(url_path).kwargs:
        out = out.replace(f"<int:{kwarg}>", f"{{{kwarg}}}")
        out = out.replace(f"<uuid:{kwarg}>", f"{{{kwarg}}}")
    return out


def check(response, url_path: str, method: str = "get") -> None:
    """Assert a response is one the contract describes, in status, headers and body."""
    operation = SPEC["paths"][_spec_path(url_path)][method]
    declared = operation["responses"]
    assert str(response.status_code) in declared, (
        f"{url_path} returned {response.status_code}, which the spec does not declare"
    )
    spec_response = _resolve_ref(declared[str(response.status_code)])
    for header in spec_response.get("headers", {}):
        assert header in response, f"{url_path}: header {header} is documented but absent"
    content = spec_response.get("content", {})
    media = response["Content-Type"].split(";")[0]
    assert media in content, f"{url_path}: {media} is not a documented content type"
    schema = content[media]["schema"]
    if media == "application/json":
        body = response.json()
        validator = Draft202012Validator(_inline(schema), registry=REGISTRY)
        errors = sorted(validator.iter_errors(body), key=lambda e: list(e.path))
        assert not errors, f"{url_path}: {errors[0].message} at {list(errors[0].path)}"


def _inline(schema: dict) -> dict:
    """Turn a local ``#/components/...`` ref into one the registry can resolve."""
    if "$ref" in schema:
        return {"$ref": "urn:spec" + schema["$ref"]}
    return schema


def _bearer(secret: str) -> dict:
    return {"HTTP_AUTHORIZATION": f"Bearer {secret}"}


@pytest.fixture(autouse=True)
def _clear_cache():
    from django.core.cache import cache

    cache.clear()


@pytest.fixture
def populated(client):
    """A workspace sharing one fully answered ToxTemp and one legacy, empty one."""
    workspace = WorkspaceFactory()
    investigation = InvestigationFactory(owner=workspace.owner)
    qset = QuestionSetFactory(label="vcontract")
    section = SectionFactory(question_set=qset)
    sub = SubsectionFactory(section=section)
    parent = QuestionFactory(subsection=sub)
    child = QuestionFactory(subsection=sub, parent_question=parent)
    full = AssayFactory(
        study=StudyFactory(investigation=investigation), question_set=qset
    )
    AnswerFactory(
        assay=full,
        question=parent,
        answer_text="HepG2",
        accepted=True,
        llm_abstained=False,
        answer_documents=["protocol.pdf"],
    )
    AnswerFactory(assay=full, question=child, answer_text="", accepted=None)
    legacy = AssayFactory(study=StudyFactory(investigation=investigation))
    WorkspaceInvestigation.objects.create(
        workspace=workspace, investigation=investigation
    )
    # The investigation owner is the last author; once they agree they are named.
    Person.objects.filter(pk=workspace.owner_id).update(credit_by_name=True)
    client.force_login(workspace.owner)
    secret = client.post(
        reverse("workspace_token_create", args=[workspace.pk]), {"name": "contract"}
    ).json()["token"]
    client.logout()
    return {
        "workspace": workspace,
        "full": full,
        "legacy": legacy,
        "auth": _bearer(secret),
    }


def test_spec_is_a_valid_openapi_document():
    validate_openapi(SPEC)


def test_every_route_is_in_the_spec_and_the_other_way_round():
    routes = set()
    for pattern in get_resolver().url_patterns:
        route = str(pattern.pattern)
        if route.startswith("api/preview/") and pattern.name not in NOT_IN_CONTRACT:
            routes.add("/" + re.sub(r"<(?:int|uuid):(\w+)>", r"{\1}", route))
    assert routes == set(SPEC["paths"])


def test_every_documented_response_is_defined():
    """Every status a path declares has a description (no empty promises)."""
    for path, item in SPEC["paths"].items():
        for operation in item.values():
            for status, response in operation["responses"].items():
                assert _resolve_ref(response).get("description"), f"{path} {status}"


def test_root(client, populated):
    url = reverse("api_root")
    check(client.get(url, **populated["auth"]), url)


def test_list(client, populated):
    url = reverse("api_assay_list")
    response = client.get(url, **populated["auth"])
    check(response, url)
    assert response.json()["count"] == 2
    paged = client.get(url, {"limit": 1}, **populated["auth"])
    check(paged, url)
    assert paged.json()["next_offset"] == 1


@pytest.mark.parametrize("which", ["full", "legacy"])
def test_detail(client, populated, which):
    url = reverse("api_assay_detail", args=[populated[which].pk])
    response = client.get(url, **populated["auth"])
    check(response, url)
    body = response.json()
    assert [a["credited"] for a in body["metadata"]["authors"]] == [True]
    assert body["format_version"] == 2
    assert body["assay"]["version"] == body["history"][0]["id"]
    if which == "full":
        question = body["sections"][0]["subsections"][0]["questions"]
        assert {q["parent_question_id"] for q in question} == {None, question[0]["id"]}


@pytest.fixture(autouse=True)
def _pdf_dir(tmp_path):
    with patch.object(ApiPdfJob, "directory", staticmethod(lambda: tmp_path)):
        yield tmp_path


@pytest.fixture
def fake_pdf():
    def build(request, assay, export_type, credited_ids=None):
        return FileResponse(io.BytesIO(b"%PDF"), content_type="application/pdf")

    with patch("toxtempass.api.export_assay_to_file", side_effect=build) as mocked:
        yield mocked


def test_detail_with_published_question_iris(client, populated, monkeypatch):
    """Once a question set is published, its IRIs are in the documented layout."""
    Section.objects.filter(question_set__label="vcontract").update(title="1. Overview")
    Subsection.objects.filter(section__question_set__label="vcontract").update(
        title="1.2 Abstract"
    )
    # Picked by their relation, not by sorting: databases disagree on where an
    # empty parent sorts (SQLite first, PostgreSQL last).
    questions = Question.objects.filter(
        subsection__section__question_set__label="vcontract"
    )
    main = questions.get(parent_question=None)
    sub = questions.get(parent_question=main)
    base = "https://w3id.org/toxtempassistant/questions/vcontract"
    release = {
        "set": {"iri": base, "label": "ToxTempAssistant question set vcontract"},
        "1": {"iri": f"{base}/1", "label": "1. Overview"},
        "1.2": {
            "iri": f"{base}/1.2",
            "label": "1.2 Abstract",
            "definition": main.question_text,
        },
        "1.2a": {
            "iri": f"{base}/1.2a",
            "label": "1.2a Which toxicological target is modelled?",
            "definition": sub.question_text,
        },
        "index": {"nanopub": "https://w3id.org/np/RAindex"},
    }
    monkeypatch.setattr(question_iris, "release", lambda label: release)
    url = reverse("api_assay_detail", args=[populated["full"].pk])

    response = client.get(url, **populated["auth"])

    check(response, url)
    body = response.json()
    assert body["assay"]["question_set_iri"] == base
    assert body["sections"][0]["iri"] == f"{base}/1"
    questions = body["sections"][0]["subsections"][0]["questions"]
    assert {q["iri"] for q in questions} == {f"{base}/1.2", f"{base}/1.2a"}


def test_an_earlier_version_is_served_in_the_documented_layout(client, populated):
    full = populated["full"]
    age_history(full, 3600)  # what was saved so far is one version ...
    answer = full.answers.first()
    answer.answer_text = "changed later"
    answer.save()  # ... and this, an hour later, another
    detail = client.get(reverse("api_assay_detail", args=[full.pk]), **populated["auth"])
    history = detail.json()["history"]
    assert len(history) == 2
    oldest = history[-1]["id"]
    url = reverse("api_assay_version", args=[full.pk, oldest])
    response = client.get(url, **populated["auth"])
    assert response.status_code == 200
    check(response, url)
    body = response.json()
    assert body["assay"]["version"] == oldest
    assert body["assay"]["status"] is None  # not recorded in the history


def test_versions_that_do_not_exist_are_not_found(client, populated):
    full, legacy = populated["full"], populated["legacy"]
    detail = client.get(reverse("api_assay_detail", args=[full.pk]), **populated["auth"])
    theirs = detail.json()["history"][0]["id"]
    for assay_id, version_id in (
        (full.pk, uuid.uuid4()),  # no such version
        (legacy.pk, theirs),  # a version of another ToxTemp
        (999999, theirs),  # no such ToxTemp
    ):
        url = reverse("api_assay_version", args=[assay_id, version_id])
        response = client.get(url, **populated["auth"])
        assert response.status_code == 404
        check(response, url)


def test_versions_need_a_token(client, populated):
    url = reverse("api_assay_version", args=[populated["full"].pk, uuid.uuid4()])
    response = client.get(url)
    assert response.status_code == 401
    check(response, url)


def test_pdf_request_poll_and_download(client, populated, fake_pdf):
    url = reverse("api_assay_pdf", args=[populated["full"].pk])
    queued = client.post(url, **populated["auth"])
    assert queued.status_code == 202
    check(queued, url, "post")
    job_url = queued["Location"]
    # The queue runs inline in tests, so the job is already finished.
    job = client.get(job_url, **populated["auth"])
    check(job, job_url)
    assert job.json()["status"] == "done"
    file_url = job.json()["file_url"]
    download = client.get(file_url, **populated["auth"])
    check(download, file_url)
    assert b"".join(download.streaming_content) == b"%PDF"


def test_the_documented_limits_match_the_configuration():
    from toxtempass import config

    def flat(text: str) -> str:
        return " ".join(text.split())

    text = flat(SPEC["info"]["description"])
    assert f"every **{config._api_pdf_cooldown_seconds} seconds**" in text
    assert f"kept for **{config._api_pdf_retention_minutes} minutes**" in text
    download = SPEC["paths"]["/api/preview/pdf-jobs/{job_id}/file/"]["get"]
    assert (
        f"{config._api_pdf_retention_minutes} minutes after"
        in flat(download["description"])
    )


def test_pdf_cooldown_is_documented(client, populated, fake_pdf):
    url = reverse("api_assay_pdf", args=[populated["full"].pk])
    client.post(url, **populated["auth"])
    limited = client.post(url, **populated["auth"])
    assert limited.status_code == 429
    check(limited, url, "post")


def test_pdf_busy_is_documented(client, populated, fake_pdf):
    url = reverse("api_assay_pdf", args=[populated["full"].pk])
    with patch("toxtempass.api.config._api_pdf_max_active_jobs", 0):
        busy = client.post(url, **populated["auth"])
    assert busy.status_code == 503
    check(busy, url, "post")


def test_job_states_are_documented(client, populated):
    token = WorkspaceApiToken.objects.get()
    job = ApiPdfJob.objects.create(
        workspace=populated["workspace"], token=token, assay=populated["full"]
    )
    job_url = reverse("api_pdf_job", args=[job.pk])
    file_url = reverse("api_pdf_job_file", args=[job.pk])
    queued = client.get(job_url, **populated["auth"])
    check(queued, job_url)
    assert queued.json()["status"] == "queued"
    not_ready = client.get(file_url, **populated["auth"])
    assert not_ready.status_code == 409
    check(not_ready, file_url)
    job.status = ApiPdfJob.Status.FAILED
    job.error = "The PDF could not be built; request it again."
    job.save()
    failed = client.get(file_url, **populated["auth"])
    assert failed.status_code == 410
    check(failed, file_url)
    check(client.get(job_url, **populated["auth"]), job_url)
    missing = reverse("api_pdf_job", args=[uuid.uuid4()])
    check(client.get(missing, **populated["auth"]), missing)
    missing_file = reverse("api_pdf_job_file", args=[uuid.uuid4()])
    check(client.get(missing_file, **populated["auth"]), missing_file)


def test_pdf_routes_need_a_token(client, populated):
    job_id = uuid.uuid4()
    for name, method, args in (
        ("api_assay_pdf", "post", [populated["full"].pk]),
        ("api_pdf_job", "get", [job_id]),
        ("api_pdf_job_file", "get", [job_id]),
    ):
        url = reverse(name, args=args)
        response = getattr(client, method)(url)
        assert response.status_code == 401
        check(response, url, method)


@pytest.mark.parametrize("name", ["api_root", "api_assay_list", "api_assay_detail"])
def test_unauthorized(client, populated, name):
    args = [populated["full"].pk] if name == "api_assay_detail" else []
    url = reverse(name, args=args)
    response = client.get(url)
    assert response.status_code == 401
    check(response, url)


def test_not_found(client, populated):
    url = reverse("api_assay_detail", args=[999999])
    response = client.get(url, **populated["auth"])
    assert response.status_code == 404
    check(response, url)


def test_pdf_of_an_unknown_assay_is_not_found(client, populated):
    url = reverse("api_assay_pdf", args=[999999])
    response = client.post(url, **populated["auth"])
    assert response.status_code == 404
    check(response, url, "post")


def test_bad_query_is_documented(client, populated):
    url = reverse("api_assay_list")
    response = client.get(url, {"limit": "x"}, **populated["auth"])
    assert response.status_code == 400
    check(response, url)


def test_an_undocumented_field_would_fail_the_contract(client, populated):
    """The check has teeth: an extra field in a response is a contract violation."""
    url = reverse("api_root")
    body = client.get(url, **populated["auth"]).json()
    body["workspace"]["owner_email"] = "leak@example.org"
    validator = Draft202012Validator(
        {"$ref": "urn:spec#/components/schemas/Root"}, registry=REGISTRY
    )
    assert list(validator.iter_errors(body))


def test_docs_are_public_and_serve_the_same_file(client):
    assert client.get(reverse("api_docs")).status_code == 200
    served = client.get(reverse("api_openapi"))
    assert served.status_code == 200
    assert served.json() == SPEC
