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
            "label": "1.2 Abstract, sub-question a",
            "definition": "Which target?",
        },
        "1.2b": {
            "iri": f"{SET}/1.2b",
            "label": "1.2 Abstract, sub-question b",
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


def test_release_reads_the_identifiers_a_question_file_carries(settings, tmp_path):
    settings.BASE_DIR = tmp_path
    path = tmp_path / "ToxTemp_vtest.json"
    question_iris.release.cache_clear()
    assert question_iris.release("vtest") is None  # no file

    questions = {
        "title": "1.2 Abstract",
        "question": "Write an abstract.",
        "subquestions": [{"question": "Which target?"}, {"question": "Which readout?"}],
    }
    plain = {"sections": [{"title": "1. Overview", "subsections": [questions]}]}
    path.write_text(json.dumps(plain))
    question_iris.release.cache_clear()
    assert question_iris.release("vtest") is None  # no identifiers

    carrying = {
        "question_set_iri": SET,
        "question_set_release": INDEX,
        "sections": [
            {
                "title": "1. Overview",
                "iri": f"{SET}/1",
                "subsections": [
                    {
                        **questions,
                        "iri": f"{SET}/1.2",
                        "subquestions": [
                            {"question": "Which target?", "iri": f"{SET}/1.2a"},
                            {"question": "Which readout?", "iri": f"{SET}/1.2b"},
                        ],
                    }
                ],
            }
        ],
    }
    path.write_text(json.dumps(carrying))
    question_iris.release.cache_clear()
    assert question_iris.release("vtest") == {
        "set": {"iri": SET},
        "index": {"nanopub": INDEX},
        "1": {"iri": f"{SET}/1", "label": "1. Overview"},
        "1.2": {
            "iri": f"{SET}/1.2",
            "label": "1.2 Abstract",
            "definition": "Write an abstract.",
        },
        "1.2a": {"iri": f"{SET}/1.2a", "definition": "Which target?"},
        "1.2b": {"iri": f"{SET}/1.2b", "definition": "Which readout?"},
    }
    assert question_iris.release(None) is None
    question_iris.release.cache_clear()


def test_a_v2_toxtemp_names_every_question_and_a_v1_toxtemp_none(db):
    """v1 keeps the wording earlier ToxTemps answered."""
    from toxtempass.tests.fixtures.factories import PersonFactory
    from toxtempass.views import create_questionset_from_json

    question_iris.release.cache_clear()
    person = PersonFactory()
    v1 = generate_json_from_assay(
        AssayFactory(question_set=create_questionset_from_json("v1", person))
    )
    v2 = generate_json_from_assay(
        AssayFactory(question_set=create_questionset_from_json("v2", person))
    )

    def every_iri(document):
        return [section["iri"] for section in document["sections"]] + [
            question["iri"]
            for section in document["sections"]
            for sub in section["subsections"]
            for question in sub["questions"]
        ]

    assert set(every_iri(v1)) == {None}
    assert v1["assay"]["question_set_iri"] is None
    named = every_iri(v2)
    assert None not in named and len(named) == len(set(named)) == 11 + 77
    assert v2["assay"]["question_set_iri"] == f"{question_iris.NAMESPACE}v1"
    assert v2["assay"]["question_set_release"].startswith("https://w3id.org/np/RA")
    assert v1["metadata"]["toxtemp_iri"] == v2["metadata"]["toxtemp_iri"] == (
        "https://w3id.org/np/RABXCF58P5ZJ6B0IBDUXa-32f6n3jDbrs0Z3ZK5hq1w8Y#ToxTemp"
    )
