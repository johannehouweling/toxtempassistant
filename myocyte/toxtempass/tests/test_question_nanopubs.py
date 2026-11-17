"""The ToxTemp questions as nanopublications: what is built, and what is refused.

Everything here runs offline. Only the last test signs anything, with a key
made for the test, and it needs the optional ``nanopub`` group.
"""

import json
from io import StringIO

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from rdflib import Literal, URIRef
from rdflib.namespace import DCTERMS, PROV, RDF, RDFS, SKOS

from toxtempass import Config
from toxtempass.management.commands import publish_question_nanopubs as cmd

ORCID = URIRef("https://orcid.org/0000-0002-1825-0097")
PAPER = URIRef(Config.reference_toxtemp)


@pytest.fixture(scope="module")
def source():
    return json.loads((settings.BASE_DIR / "ToxTemp_v1.json").read_text())


@pytest.fixture(scope="module")
def terms(source):
    return cmd.terms_from(source, "v1", adapted=frozenset())


@pytest.fixture(scope="module")
def iris(terms):
    """Stand-ins for the IRIs the registry hands out."""
    return {t.key: f"https://w3id.org/np/RA-{n}/{t.key}" for n, t in enumerate(terms)}


def graphs(term, iris):
    return cmd.build_graphs(term, iris, ORCID, "Test Person")


def test_v1_gives_one_term_per_set_section_and_question(terms):
    kinds = [t.kind for t in terms]
    assert {k: kinds.count(k) for k in set(kinds)} == {
        "set": 1,
        "section": 11,
        "question": 70,
        "subquestion": 7,
    }
    assert len({t.key for t in terms}) == len(terms)


def test_keys_are_the_numbers_in_the_file(terms):
    by_key = {t.key: t for t in terms}
    assert by_key["toxtemp-v1"].parent is None
    assert by_key["11"].label == "11. Safety, ethics and specific requirements"
    assert by_key["1.1"].label == "1.1 Descriptive full-text title"
    assert by_key["1.1"].parent == "1"
    assert [k for k in by_key if k.startswith("1.2")] == [
        "1.2", "1.2a", "1.2b", "1.2c", "1.2d", "1.2e", "1.2f", "1.2g",
    ]  # fmt: skip
    assert by_key["1.2c"].parent == "1.2"
    assert by_key["1.2c"].label == "1.2 Abstract, sub-question c"


def test_a_term_is_listed_after_the_terms_it_points_at(terms):
    seen = set()
    for term in terms:
        assert term.parent is None or term.parent in seen
        seen.add(term.key)


def test_a_title_without_a_number_is_refused():
    bad = {"reference": "x", "sections": [{"title": "Overview", "subsections": []}]}
    with pytest.raises(ValueError, match="Overview"):
        cmd.terms_from(bad, "v1", adapted=frozenset())


def test_a_question_carries_only_what_the_concept_template_allows(source, terms, iris):
    term = next(t for t in terms if t.key == "1.1")
    assertion, _, _ = graphs(term, iris)
    concept = cmd.TEMP["1.1"]

    assert set(assertion) == {
        (concept, RDF.type, SKOS.Concept),
        (concept, SKOS.prefLabel, Literal("1.1 Descriptive full-text title")),
        (
            concept,
            SKOS.definition,
            Literal(source["sections"][0]["subsections"][0]["question"].strip()),
        ),
        (concept, SKOS.broader, URIRef(iris["1"])),
        (concept, SKOS.inScheme, URIRef(iris["toxtemp-v1"])),
    }


def test_the_set_names_the_paper_as_its_source(source, terms, iris):
    assertion, _, _ = graphs(terms[0], iris)
    scheme = cmd.TEMP["toxtemp-v1"]

    assert (scheme, RDF.type, SKOS.ConceptScheme) in assertion
    assert (scheme, DCTERMS.source, PAPER) in assertion
    assert (
        scheme,
        DCTERMS.bibliographicCitation,
        Literal(source["reference"]),
    ) in assertion


def test_every_term_is_derived_from_the_paper(terms, iris):
    for term in terms:
        _, provenance, _ = graphs(term, iris)
        assert (cmd.TEMP.assertion, PROV.wasDerivedFrom, PAPER) in provenance


def test_only_our_own_wording_is_attributed_to_the_publisher(source, iris):
    terms = cmd.terms_from(source, "v1", adapted=frozenset({"2.1"}))
    ours = {
        t.key
        for t in terms
        if (cmd.TEMP.assertion, PROV.wasAttributedTo, ORCID) in graphs(t, iris)[1]
    }

    # The set, the sections and the sub-question labels are our wording; a
    # question is the paper's unless the comparison found it changed.
    assert ours == {t.key for t in terms if t.kind != "question"} | {"2.1"}


def test_pubinfo_introduces_the_term_under_cc_by_as_the_publisher(terms, iris):
    term = next(t for t in terms if t.key == "1.1")
    _, _, pubinfo = graphs(term, iris)
    this = cmd.TEMP[""]

    assert (this, cmd.NPX.introduces, cmd.TEMP["1.1"]) in pubinfo
    assert (this, DCTERMS.creator, ORCID) in pubinfo
    assert (this, DCTERMS.license, cmd.CC_BY) in pubinfo
    assert (this, RDFS.label, Literal(term.label)) in pubinfo
    assert (this, cmd.NT.wasCreatedFromTemplate, cmd.CONCEPT_TEMPLATE) in pubinfo


def test_only_titles_and_question_text_are_published(source, terms, iris):
    """Guidance, seed answers and LLM instructions stay in the app."""
    kept_back = ("guidance", "answer", "additional_llm_instruction")

    def held(node):
        if isinstance(node, dict):
            yield from (node[k].strip() for k in kept_back if node.get(k, "").strip())
            for value in node.values():
                yield from held(value)
        elif isinstance(node, list):
            for item in node:
                yield from held(item)

    private = set(held(source))
    assert private, "the file is expected to hold guidance texts"

    published = {str(o) for t in terms for g in graphs(t, iris) for o in g.objects()}
    assert not [text for text in private if any(text in p for p in published)]


# rdflib's TriG writer warns about its own use of a renamed Dataset method.
@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
def test_a_dry_run_lists_every_term_and_sends_nothing(monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("a dry run must not reach the network")

    monkeypatch.setattr(cmd.requests, "post", no_network)
    out = StringIO()

    call_command("publish_question_nanopubs", "--label", "v1", stdout=out)

    assert "89 terms" in out.getvalue()
    assert "1.2g" in out.getvalue()
    assert not list(settings.BASE_DIR.glob("nanopubs_ToxTemp_v1.*.json"))


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
def test_v1_names_1_2_as_the_one_question_reworded_from_the_paper():
    out = StringIO()

    call_command("publish_question_nanopubs", "--label", "v1", stdout=out)

    rows = [line.split() for line in out.getvalue().splitlines()]
    reworded = {
        row[0]: "our wording" in " ".join(row)
        for row in rows
        if len(row) > 1 and row[1] == "question"
    }
    assert len(reworded) == 70
    assert [key for key, ours in reworded.items() if ours] == ["1.2"]


def test_live_is_refused_until_the_file_was_compared_with_the_paper(monkeypatch):
    monkeypatch.setattr(cmd, "ADAPTED_QUESTIONS", {})

    with pytest.raises(CommandError, match="compared with the paper"):
        call_command("publish_question_nanopubs", "--label", "v1", "--publish", "live")


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
def test_a_rerun_after_a_failure_publishes_nothing_twice(source, tmp_path):
    nanopub = pytest.importorskip("nanopub")
    profile = nanopub.Profile(orcid_id=str(ORCID), name="Test Person")
    terms = cmd.terms_from(source, "v1", adapted=frozenset())[:4]
    lookup_path = tmp_path / "lookup.json"
    sent = []

    def flaky_post(trig):
        # The third nanopublication is accepted, but the answer never arrives.
        sent.append(trig)
        if len(sent) == 3:
            raise ConnectionError("timeout")

    with pytest.raises(ConnectionError):
        cmd.publish(terms, profile, lookup_path, flaky_post)
    cmd.publish(terms, profile, lookup_path, sent.append)

    lookup = json.loads(lookup_path.read_text())
    assert list(lookup) == [t.key for t in terms] + ["index"]
    assert not [entry for entry in lookup.values() if "pending" in entry]
    # 4 terms + 1 index, and the interrupted one sent again unchanged.
    assert len(sent) == 6
    assert len(set(sent)) == 5
    assert sent[3] == sent[2]
    assert lookup["1.1"]["iri"] == lookup["1.1"]["nanopub"] + "/1.1"
    assert lookup["1"]["iri"] in sent[4]  # 1.2 points at its section
