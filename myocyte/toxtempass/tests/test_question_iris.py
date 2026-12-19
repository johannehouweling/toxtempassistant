"""Question IRIs in the ToxTemp document.

A section or question carries its IRI once its question set has been published
to the live network, and only while the app's wording is the published wording,
so an exported answer never points at a question it did not answer.
"""

import json

import pytest

from toxtempass import question_iris
from toxtempass.export import generate_json_from_assay
from toxtempass.tests.fixtures.factories import (
    AssayFactory,
    QuestionFactory,
    QuestionSetFactory,
    SectionFactory,
    SubsectionFactory,
)

SET = "https://w3id.org/toxtempassistant/questions/vtest"
INDEX = "https://w3id.org/np/RAindexindexindexindexindexindexindexindexi"


def published(**changes):
    entries = {
        "set": {"iri": SET, "label": "ToxTempAssistant question set vtest"},
        "1": {"iri": f"{SET}/1", "label": "1. Overview"},
        "1.2": {
            "iri": f"{SET}/1.2",
            "label": "1.2 Abstract",
            "definition": "Write an abstract.",
        },
        "1.2a": {
            "iri": f"{SET}/1.2a",
            "label": "1.2a Which toxicological target is modelled?",
            "definition": "Which target?",
        },
        "1.2b": {
            "iri": f"{SET}/1.2b",
            "label": "1.2b Which test system and readout(s) are used?",
            "definition": "Which readout?",
        },
        "index": {"nanopub": INDEX},
    }
    return {**entries, **changes}


@pytest.fixture
def questionnaire(db):
    qset = QuestionSetFactory(label="vtest")
    section = SectionFactory(question_set=qset, title="1. Overview")
    sub = SubsectionFactory(section=section, title="1.2 Abstract")
    main = QuestionFactory(subsection=sub, question_text="Write an abstract.")
    first = QuestionFactory(
        subsection=sub, parent_question=main, question_text="Which target?"
    )
    second = QuestionFactory(
        subsection=sub, parent_question=main, question_text="Which readout?"
    )
    assay = AssayFactory(question_set=qset)
    return assay, {"main": main, "first": first, "second": second}


def iris_in(document):
    [section] = document["sections"]
    [subsection] = section["subsections"]
    return section["iri"], {q["id"]: q["iri"] for q in subsection["questions"]}


def test_a_published_question_set_names_every_section_and_question(
    questionnaire, monkeypatch
):
    assay, q = questionnaire
    monkeypatch.setattr(question_iris, "release", lambda label: published())

    document = generate_json_from_assay(assay)

    assert document["assay"]["question_set_iri"] == SET
    assert document["assay"]["question_set_release"] == INDEX
    section, questions = iris_in(document)
    assert section == f"{SET}/1"
    assert questions == {
        q["main"].pk: f"{SET}/1.2",
        q["first"].pk: f"{SET}/1.2a",
        q["second"].pk: f"{SET}/1.2b",
    }


def test_an_unpublished_question_set_names_nothing(questionnaire, monkeypatch):
    assay, _ = questionnaire
    monkeypatch.setattr(question_iris, "release", lambda label: None)

    document = generate_json_from_assay(assay)

    assert document["assay"]["question_set_iri"] is None
    assert document["assay"]["question_set_release"] is None
    section, questions = iris_in(document)
    assert section is None
    assert set(questions.values()) == {None}


def test_a_question_worded_differently_from_the_published_one_gets_no_iri(
    questionnaire, monkeypatch
):
    assay, q = questionnaire
    q["second"].question_text = "Which readouts, and why?"
    q["second"].save()
    monkeypatch.setattr(question_iris, "release", lambda label: published())

    _, questions = iris_in(generate_json_from_assay(assay))

    assert questions[q["second"].pk] is None
    assert questions[q["first"].pk] == f"{SET}/1.2a"


def test_release_reads_only_a_complete_live_lookup_file(settings, tmp_path):
    settings.BASE_DIR = tmp_path
    path = tmp_path / "nanopubs_ToxTemp_vtest.live.json"
    question_iris.release.cache_clear()
    assert question_iris.release("vtest") is None

    unfinished = published()
    del unfinished["index"]
    path.write_text(json.dumps(unfinished))
    question_iris.release.cache_clear()
    assert question_iris.release("vtest") is None

    path.write_text(json.dumps(published(**{"1": {"iri": "x", "pending": "trig"}})))
    question_iris.release.cache_clear()
    assert question_iris.release("vtest") is None

    path.write_text(json.dumps(published()))
    question_iris.release.cache_clear()
    assert question_iris.release("vtest") == published()
    assert question_iris.release(None) is None
    question_iris.release.cache_clear()
