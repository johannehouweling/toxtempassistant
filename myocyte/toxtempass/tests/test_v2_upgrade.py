"""After the start script loads v2, existing ToxTemps stay whole and new ones get v2."""

from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.urls import reverse

from toxtempass import utilities
from toxtempass.export import generate_json_from_assay
from toxtempass.forms import AssayAnswerForm
from toxtempass.models import Answer, Question
from toxtempass.tests.fixtures.factories import (
    AssayFactory,
    InvestigationFactory,
    PersonFactory,
    StudyFactory,
)
from toxtempass.views import create_questionset_from_json

pytestmark = pytest.mark.django_db


def _draft(client, assay):
    with patch("toxtempass.views.async_task"):
        client.post(
            reverse("add_new"),
            {
                "investigation": assay.study.investigation.pk,
                "study": assay.study.pk,
                "assay": assay.pk,
                "overwrite": "on",
            },
        )
    assay.refresh_from_db()


def _answered(document):
    return [
        question
        for section in document["sections"]
        for sub in section["subsections"]
        for question in sub["questions"]
        if (question["answer"] or {}).get("text")
    ]


def test_existing_toxtemps_stay_whole_and_new_ones_get_v2(client):
    owner = PersonFactory()
    utilities.update_prefs_atomic(
        owner, lambda prefs: prefs.update(beta_admitted=True) or True
    )
    v1 = create_questionset_from_json("v1", owner)
    study = StudyFactory(investigation=InvestigationFactory(owner=owner))
    old = AssayFactory(study=study, question_set=v1)
    questions = Question.objects.filter(subsection__section__question_set=v1)
    for question in questions:
        Answer.objects.create(
            assay=old, question=question, answer_text="as answered", accepted=True
        )

    call_command(
        "init_db", "--label", "v2", "--if-missing", "--current",
        "--display-name", "2019 v2", stdout=StringIO(),
    )  # fmt: skip
    client.force_login(owner)

    assert client.get(reverse("answer_assay_questions", args=[old.pk])).status_code == 200
    form = AssayAnswerForm(assay=old, user=owner)
    shown = [f for name, f in form.fields.items() if name.startswith("question_")]
    assert sum(1 for field in shown if field.initial) == questions.count()
    _draft(client, old)
    assert old.question_set == v1
    document = generate_json_from_assay(old)
    assert len(_answered(document)) == questions.count()
    assert document["assay"]["question_set_iri"] is None

    new = AssayFactory(study=study, question_set=None)
    _draft(client, new)
    assert new.question_set.label == "v2"
    assert generate_json_from_assay(new)["assay"]["question_set_iri"].endswith("/v1")
