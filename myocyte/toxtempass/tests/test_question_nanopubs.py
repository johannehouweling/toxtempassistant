"""The ToxTemp questions as nanopublications: what is built, and what is refused.

Runs offline with test keys; live runs go to a made-up network.
"""

import hashlib
import json
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timezone
from io import StringIO
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from rdflib import Dataset, Literal, URIRef
from rdflib.namespace import DCTERMS, OWL, PROV, RDF, RDFS, SKOS

from toxtempass import Config, question_iris
from toxtempass.export import generate_json_from_assay
from toxtempass.management.commands import publish_question_nanopubs as cmd
from toxtempass.models import Question
from toxtempass.tests.fixtures.factories import AssayFactory, PersonFactory
from toxtempass.views import create_questionset_from_json

ORCID = URIRef("https://orcid.org/0000-0002-1825-0097")
PAPER = URIRef(Config.reference_toxtemp)
V1 = "https://w3id.org/toxtempassistant/questions/v1"


@pytest.fixture(scope="module")
def source():
    return json.loads((settings.BASE_DIR / "ToxTemp_v1.json").read_text())


@pytest.fixture(scope="module")
def terms(source):
    return cmd.terms_from(source, "v1", adapted=frozenset())


def graphs(term):
    return cmd.build_graphs(term, ORCID, "Test Person")


def term(terms, key):
    return next(t for t in terms if t.key == key)


def test_v1_gives_one_term_per_set_section_and_question(terms):
    kinds = [t.kind for t in terms]
    assert {k: kinds.count(k) for k in set(kinds)} == {
        "set": 1,
        "section": 11,
        "question": 70,
        "subquestion": 7,
    }
    assert len({t.iri for t in terms}) == len(terms)


def test_iris_are_the_question_set_version_and_the_number(terms):
    assert term(terms, "set").iri == V1
    assert term(terms, "5").iri == f"{V1}/5"
    assert term(terms, "5.2").iri == f"{V1}/5.2"
    assert term(terms, "5.10").iri == f"{V1}/5.10"
    assert [t.key for t in terms if t.key.startswith("1.2")] == [
        "1.2", "1.2a", "1.2b", "1.2c", "1.2d", "1.2e", "1.2f", "1.2g",
    ]  # fmt: skip
    assert term(terms, "1.2c").iri == f"{V1}/1.2c"
    assert term(terms, "1.2c").parent_iri == f"{V1}/1.2"
    assert term(terms, "1.2c").label == "1.2 Abstract, sub-question c"
    assert term(terms, "5.2").label == "5.2 Endpoint(s) of the test method"


def test_a_term_is_listed_after_the_terms_it_points_at(terms):
    seen = set()
    for t in terms:
        assert t.parent_iri is None or t.parent_iri in seen
        seen.add(t.iri)


def test_a_title_without_a_number_is_refused():
    bad = {"reference": "x", "sections": [{"title": "Overview", "subsections": []}]}
    with pytest.raises(ValueError, match="Overview"):
        cmd.terms_from(bad, "v1", adapted=frozenset())


def test_a_question_carries_only_what_the_concept_template_allows(source, terms):
    assertion, _, _ = graphs(term(terms, "1.1"))
    concept = URIRef(f"{V1}/1.1")

    assert set(assertion) == {
        (concept, RDF.type, SKOS.Concept),
        (concept, SKOS.prefLabel, Literal("1.1 Descriptive full-text title")),
        (
            concept,
            SKOS.definition,
            Literal(source["sections"][0]["subsections"][0]["question"].strip()),
        ),
        (concept, SKOS.broader, URIRef(f"{V1}/1")),
        (concept, SKOS.inScheme, URIRef(V1)),
    }


def test_the_set_is_toxtempassistants_question_set_not_toxtemp(source, terms):
    assertion, _, pubinfo = graphs(term(terms, "set"))
    scheme, this = URIRef(V1), cmd.TEMP[""]

    assert (scheme, RDF.type, SKOS.ConceptScheme) in assertion
    # One name for every version.
    assert assertion.value(scheme, SKOS.prefLabel) == Literal(
        "ToxTemp question set"
    )
    assert assertion.value(scheme, OWL.versionInfo) == Literal("v1")
    # A typed citation (CiTO): the set is derived from the paper.
    assert (scheme, cmd.CITO.citesAsSourceDocument, PAPER) in assertion
    # It follows ToxTemp and says so, pointing at the record FIPs declare.
    assert (scheme, DCTERMS.conformsTo, cmd.TOXTEMP_RECORD) in assertion
    assert (scheme, DCTERMS.conformsTo, cmd.OECD_GD211) in assertion
    assert str(assertion.value(scheme, SKOS.definition)) == (
        f"Questions as cited from the ToxTemp template (Krebs et al., ALTEX 2019, "
        f"{PAPER}) to "
        "describe non-guideline cell-based toxicological test methods in line with "
        f"OECD Guidance Document 211 (GD211, OECD 2017, {cmd.OECD_GD211}). Questions "
        "are used by ToxTempAssistant."
    )
    # It lists its sections, so the set leads to every question.
    assert set(assertion.objects(scheme, SKOS.hasTopConcept)) == {
        URIRef(t.iri) for t in terms if t.kind == "section"
    }
    # It is not a second ToxTemp in the FIP catalogue.
    assert not [o for o in assertion.objects() if "fair/fip" in str(o)]
    # No template fits the set's assertion; its provenance and pubinfo match theirs.
    assert (this, cmd.NT.wasCreatedFromTemplate, None) not in pubinfo
    assert (
        this,
        cmd.NT.wasCreatedFromProvenanceTemplate,
        cmd.ATTRIBUTED_AND_DERIVED_TEMPLATE,
    ) in pubinfo
    assert set(pubinfo.objects(this, cmd.NT.wasCreatedFromPubinfoTemplate)) == set(
        cmd.PUBINFO_TEMPLATES
    )
    # The file's reference string gives the pages of Box 1 (685-692), not the
    # article's, so the citation goes out as the DOI only.
    assert not [o for o in assertion.objects() if source["reference"] in str(o)]


def test_the_set_says_nothing_a_later_term_could_contradict(source, terms):
    """The set goes out with the first term and is frozen from then on."""
    definition = term(terms, "set").definition

    # Finding another reworded question later leaves the published set as it is.
    more = cmd.terms_from(source, "v1", adapted=frozenset({"1.2", "9.3"}))
    assert term(more, "set").definition == definition


def test_every_section_and_question_belongs_to_the_set(terms):
    for t in terms[1:]:
        assertion, _, _ = graphs(t)
        assert (URIRef(t.iri), SKOS.inScheme, URIRef(V1)) in assertion


def test_every_term_is_quoted_or_derived_from_the_paper(source):
    """Word-for-word questions are quotations; our own wording is derived."""
    terms = cmd.terms_from(source, "v1", adapted=frozenset({"2.1"}))
    for t in terms:
        _, provenance, pubinfo = graphs(t)
        quoted = (cmd.TEMP.assertion, PROV.wasQuotedFrom, PAPER) in provenance
        derived = (cmd.TEMP.assertion, PROV.wasDerivedFrom, PAPER) in provenance
        assert (quoted, derived) == (not t.adapted, t.adapted), t.key
        # No template describes a quotation, so a quoted one claims none.
        claims_template = any(
            pubinfo.objects(None, cmd.NT.wasCreatedFromProvenanceTemplate)
        )
        assert claims_template == t.adapted, t.key
    assert next(t for t in terms if t.key == "2.1").adapted
    assert not next(t for t in terms if t.key == "1.1").adapted


def test_only_our_own_wording_is_attributed_to_the_publisher(source):
    terms = cmd.terms_from(source, "v1", adapted=frozenset({"2.1"}))
    ours = {
        t.key
        for t in terms
        if (cmd.TEMP.assertion, PROV.wasAttributedTo, ORCID) in graphs(t)[1]
    }

    # The set, the sections and the sub-question labels are our wording; a
    # question is the paper's unless the comparison found it changed.
    assert ours == {t.key for t in terms if t.kind != "question"} | {"2.1"}


def test_pubinfo_introduces_the_term_under_cc_by_as_the_publisher(terms):
    t = term(terms, "1.1")
    _, _, pubinfo = graphs(t)
    this = cmd.TEMP[""]

    assert (this, cmd.NPX.introduces, URIRef(f"{V1}/1.1")) in pubinfo
    assert (this, DCTERMS.creator, ORCID) in pubinfo
    assert (this, DCTERMS.license, cmd.CC_BY) in pubinfo
    assert (this, RDFS.label, Literal(t.label)) in pubinfo
    assert (this, cmd.NT.wasCreatedFromTemplate, cmd.CONCEPT_TEMPLATE) in pubinfo


def test_only_titles_and_question_text_are_published(source, terms):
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

    published = {str(o) for t in terms for g in graphs(t) for o in g.objects()}
    assert not [text for text in private if any(text in p for p in published)]


def test_a_published_set_is_frozen(terms):
    published = {
        t.key: {"iri": t.iri, "label": t.label, "definition": t.definition} for t in terms
    }
    release = {**published, "index": {"nanopub": "https://w3id.org/np/RA-index"}}
    assert cmd.frozen_problems(terms, release) == []

    reworded = [
        t if t.key != "5.2" else replace(t, definition="Something else?") for t in terms
    ]
    assert cmd.frozen_problems(reworded, release) == ["5.2 is worded differently"]
    assert cmd.frozen_problems(terms[:-1], release) == ["11.4 is gone"]
    extra = [*terms, replace(terms[-1], key="11.5", iri=f"{V1}/11.5")]
    assert cmd.frozen_problems(extra, release) == ["11.5 is new"]
    # A run that stopped halfway may still add the terms it had not reached.
    assert cmd.frozen_problems(extra, published) == []


def test_the_questionnaire_file_matches_every_published_release():
    """Edit a published question set and this fails: make a new version instead.

    Our own words, not a question's, may differ until --supersede.
    """
    records = sorted(settings.BASE_DIR.glob("ToxTemp_*.nanopubs.json"))
    if not records:
        pytest.skip("no question set has been published to the live network yet")
    for path in records:
        record = json.loads(path.read_text())
        data = json.loads(path.with_name(path.name.replace(".nanopubs", "")).read_text())
        version = record["set"]["iri"].rsplit("/", 1)[-1]
        terms = cmd.terms_from(data, version, cmd.ADAPTED_QUESTIONS[version])
        cmd.refuse_to_publish(terms, record, {}, path.name, supersede=True)
        assert data["question_set_iri"] == record["set"]["iri"], path.name
        assert data["question_set_release"] == record["index"]["nanopub"], path.name


def test_v2_carries_each_published_identifier_on_its_own_question():
    v2 = json.loads((settings.BASE_DIR / "ToxTemp_v2.json").read_text())
    record = json.loads((settings.BASE_DIR / "ToxTemp_v2.nanopubs.json").read_text())
    terms = cmd.terms_from(v2, "v1", cmd.ADAPTED_QUESTIONS["v1"])
    attached = []
    for section in v2["sections"]:
        attached.append(section["iri"])
        for sub in section["subsections"]:
            attached.append(sub["iri"])
            attached += [q["iri"] for q in sub.get("subquestions", [])]

    assert attached == [t.iri for t in terms[1:]]
    assert attached == [record[t.key]["iri"] for t in terms[1:]]
    assert v2["question_set_iri"] == record["set"]["iri"] == terms[0].iri


def test_toxtemp_v1_never_changes():
    """ToxTemps were answered against it: a change belongs in a new version."""
    v1 = (settings.BASE_DIR / "ToxTemp_v1.json").read_bytes()
    assert hashlib.sha256(v1).hexdigest() == (
        "d1e31fb77de9079223ae67c735226233f0e58d8a4d0a7cfbfc063c1ab6b2e929"
    )


def test_v2_loads_like_any_question_set(db):
    question_set = create_questionset_from_json("v2", PersonFactory())
    v2 = json.loads((settings.BASE_DIR / "ToxTemp_v2.json").read_text())

    assert question_set.label == "v2"
    assert Question.objects.filter(
        subsection__section__question_set=question_set
    ).count() == sum(
        1 + len(sub.get("subquestions", []))
        for section in v2["sections"]
        for sub in section["subsections"]
    )


def test_the_app_and_the_publish_command_number_the_real_questionnaire_alike(
    db, source, monkeypatch
):
    """Seeded by the app's own loader, every section and question finds its IRI."""
    assay = AssayFactory(question_set=create_questionset_from_json("v1", PersonFactory()))
    terms = cmd.terms_from(source, "v1", cmd.ADAPTED_QUESTIONS["v1"])
    release = {
        t.key: {"iri": t.iri, "label": t.label, "definition": t.definition} for t in terms
    } | {"index": {"nanopub": "https://w3id.org/np/RA-index"}}
    monkeypatch.setattr(question_iris, "release", lambda label: release)

    document = generate_json_from_assay(assay)

    iris = [s["iri"] for s in document["sections"]] + [
        q["iri"]
        for s in document["sections"]
        for sub in s["subsections"]
        for q in sub["questions"]
    ]
    assert sorted(iris) == sorted(t.iri for t in terms[1:])
    assert cmd.export_problems(terms, document) == []


def test_an_export_worded_differently_from_the_file_is_reported(db, source):
    """Run before publishing: publishing freezes the file's wording."""
    assay = AssayFactory(question_set=create_questionset_from_json("v1", PersonFactory()))
    terms = cmd.terms_from(source, "v1", cmd.ADAPTED_QUESTIONS["v1"])
    reworded = Question.objects.get(
        subsection__title__startswith="5.2 ", parent_question=None
    )
    reworded.question_text = "Which endpoints, exactly?"
    reworded.save()

    problems = cmd.export_problems(terms, generate_json_from_assay(assay))

    assert problems == ["5.2 is worded differently in the export"]
    assert cmd.export_problems(terms, {"sections": []})[:2] == [
        "1 is not in the export",
        "1.1 is not in the export",
    ]


# rdflib's TriG writer warns about its own use of a renamed Dataset method.
@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
def test_a_dry_run_lists_every_term_and_sends_nothing(monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("a dry run must not reach the network")

    monkeypatch.setattr(cmd.requests, "post", no_network)
    out = StringIO()
    lookups = sorted(settings.BASE_DIR.glob("ToxTemp_*.nanopubs*.json"))
    before = [(path, path.read_bytes()) for path in lookups]

    call_command("publish_question_nanopubs", "--label", "v1", stdout=out)

    assert "89 terms" in out.getvalue()
    assert "1.2g" in out.getvalue()
    assert V1 in out.getvalue()
    # It writes no lookup file and leaves an existing one (a real release) alone.
    lookups = sorted(settings.BASE_DIR.glob("ToxTemp_*.nanopubs*.json"))
    assert [(path, path.read_bytes()) for path in lookups] == before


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
@pytest.mark.filterwarnings("ignore:ConjunctiveGraph:DeprecationWarning")
def test_a_rerun_after_a_failure_publishes_nothing_twice(source, tmp_path):
    nanopub = pytest.importorskip("nanopub")
    profile = nanopub.Profile(agent_id=str(ORCID), name="Test Person")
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
    assert lookup["1.1"] | {"nanopub": None, "trig": None} == {
        "iri": f"{V1}/1.1",
        "label": "1.1 Descriptive full-text title",
        "definition": term(terms, "1.1").definition,
        "nanopub": None,
        "trig": None,
    }
    assert lookup["1.1"]["nanopub"].startswith("https://w3id.org/np/RA")
    # The record keeps the exact bytes that went out.
    assert {entry["trig"] for entry in lookup.values()} == set(sent)
    assert V1 in sent[-1]  # the index points at the set
    today = datetime.now(timezone.utc).date().isoformat()
    index = Dataset()
    index.parse(data=sent[-1], format="trig")
    release = URIRef(lookup["index"]["nanopub"])
    about_release = {(p, o) for s, p, o, _ in index.quads((release, None, None, None))}
    assert (DCTERMS.creator, ORCID) in about_release
    assert (DCTERMS.license, cmd.CC_BY) in about_release
    assert [o for p, o in about_release if p == RDFS.label] == [
        Literal(f"ToxTemp question set v1, published {today}")
    ]


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
@pytest.mark.filterwarnings("ignore:ConjunctiveGraph:DeprecationWarning")
def test_a_term_on_the_network_but_not_in_the_file_is_never_signed_again(
    source, tmp_path
):
    """A checkout without the lookup file must not publish second versions."""
    nanopub = pytest.importorskip("nanopub")
    profile = nanopub.Profile(agent_id=str(ORCID), name="Test Person")
    terms = cmd.terms_from(source, "v1", adapted=frozenset())[:3]  # set, 1, 1.1
    lookup_path = tmp_path / "lookup.json"
    sent = []

    with pytest.raises(ValueError, match="not as lookup.json records it"):
        cmd.publish(
            terms,
            profile,
            lookup_path,
            sent.append,
            introduced={V1: {"https://w3id.org/np/RA-from-another-checkout"}},
        )
    assert sent == []
    assert not lookup_path.exists()

    # What the file records is no obstacle.
    cmd.publish(terms, profile, lookup_path, sent.append)
    lookup = json.loads(lookup_path.read_text())
    on_network = {e["iri"]: {e["nanopub"]} for e in lookup.values() if "iri" in e}
    cmd.publish(terms, profile, lookup_path, sent.append, introduced=on_network)
    assert len(sent) == 4  # 3 terms and the index, once
    # A second version made elsewhere is refused too.
    duplicate = on_network | {V1: on_network[V1] | {"https://w3id.org/np/RA-copy"}}
    with pytest.raises(ValueError, match=V1):
        cmd.publish(terms, profile, lookup_path, sent.append, introduced=duplicate)


def test_a_second_run_at_the_same_time_is_refused(tmp_path):
    lookup_path = tmp_path / "lookup.json"

    with cmd._one_run_at_a_time(lookup_path):
        with pytest.raises(ValueError, match="Another run"):
            cmd.publish([], None, lookup_path, lambda trig: None)
    assert (tmp_path / ".lookup.json.lock").exists()


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
@pytest.mark.filterwarnings("ignore:ConjunctiveGraph:DeprecationWarning")
def test_the_sections_are_frozen_with_the_set(source, terms):
    the_set = term(terms, "set")
    published = {
        "set": {
            "iri": V1,
            "label": the_set.label,
            "definition": the_set.definition,
            "trig": cmd._trig(the_set, ORCID, "Test Person"),
        }
    }
    assert cmd.frozen_problems(terms, published) == []

    without_11 = {**source, "sections": source["sections"][:-1]}
    fewer = cmd.terms_from(without_11, "v1", adapted=frozenset())
    assert cmd.frozen_problems(fewer, published) == [
        "the set's sections are not the ones it was published with"
    ]


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
@pytest.mark.filterwarnings("ignore:ConjunctiveGraph:DeprecationWarning")
def test_the_network_query_counts_only_valid_introductions_of_this_set():
    def np(name):
        return f"https://w3id.org/np/{name}"

    def signed(name, key, pubinfo):
        this = np(name)
        return (
            f"<{this}/Head> {{ <{this}> np:hasPublicationInfo <{this}/info> . }}"
            f"<{this}/info> {{ <{this}> {pubinfo} . }}"
            f'npa:graph {{ <{this}> npa:hasValidSignatureForPublicKeyHash "{key}" . }}'
        )

    def introduction(name, iri, key="ours"):
        return signed(name, key, f"npx:introduces <{iri}>")

    def invalidates(newer, older, key):
        return signed(newer, key, "a npx:Nanopub") + (
            f"npa:graph {{ <{np(newer)}> npx:invalidates <{np(older)}> . }}"
        )

    network = Dataset()
    network.parse(
        format="trig",
        data="@prefix np: <http://www.nanopub.org/nschema#> ."
        "@prefix npx: <http://purl.org/nanopub/x/> ."
        "@prefix npa: <http://purl.org/nanopub/admin/> ."
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> ."
        + introduction("RA-ours", f"{V1}/5.2")
        # superseded with the key that signed it: gone
        + introduction("RA-superseded", f"{V1}/5.3")
        + invalidates("RA-newer", "RA-superseded", key="ours")
        # 'retracted' by someone else's key: still there
        + introduction("RA-kept", f"{V1}/5.4")
        + invalidates("RA-stranger", "RA-kept", key="theirs")
        # another question set, and a claim inside someone's assertion
        + introduction("RA-v10", f"{V1}0/1.1")
        + f"<{np('RA-other')}/assertion> {{ <{np('x')}> npx:introduces <{V1}/9.9> . }}"
        # the release of this set counts, another set's does not
        + signed("RA-release", "ours", f"a npx:NanopubIndex ; rdfs:seeAlso <{V1}>")
        + signed("RA-v2-release", "ours", f"a npx:NanopubIndex ; rdfs:seeAlso <{V1}0>"),
    )

    rows = {(str(r.iri), str(r.np)) for r in network.query(cmd.introductions_query(V1))}

    assert rows == {
        (f"{V1}/5.2", np("RA-ours")),
        (f"{V1}/5.4", np("RA-kept")),
        ("index", np("RA-release")),
    }


@pytest.fixture
def live(monkeypatch, tmp_path):
    """A made-up live network: nothing leaves the machine."""
    nanopub = pytest.importorskip("nanopub")
    from nanopub.definitions import NANOPUB_REGISTRY_URLS

    profile = nanopub.Profile(agent_id=str(ORCID), name="Test Person")
    record = tmp_path / "ToxTemp_v1.nanopubs.json"
    state = SimpleNamespace(
        record=record, posts=[], prompts=[], statuses=[], network={}, query=None,
        reads=[], sleeps=[], unserved=set(), late=False,
    )  # fmt: skip

    def post(url, data, headers, timeout, allow_redirects=True):
        trig = data.decode()
        state.posts.append({"url": url, "redirects": allow_redirects, "trig": trig})
        status = state.statuses.pop(0) if state.statuses else 201
        return SimpleNamespace(status_code=status, reason="", text="")

    def get(url, params=None, headers=None, timeout=None):
        if url == cmd.QUERY_SERVICE:
            rows = [
                {"iri": {"value": iri}, "np": {"value": nanopub}}
                for iri, nanopubs in state.network.items()
                for nanopub in nanopubs
            ]
            answer = state.query or {"results": {"bindings": rows}}
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: answer)
        state.reads.append(url)
        code = url.rsplit("/", 1)[-1]
        posted = any(code in p["trig"] for p in state.posts)
        first_ask = state.reads.count(url) == 1
        served = (
            url.startswith(NANOPUB_REGISTRY_URLS[1])
            and posted
            and code not in state.unserved
            and not (state.late and first_ask)
        )
        return SimpleNamespace(status_code=200 if served else 404)

    def ask(prompt):
        state.prompts.append(prompt)
        return "publish live"

    monkeypatch.setattr(nanopub, "load_profile", lambda: profile)
    monkeypatch.setattr(question_iris, "lookup_path", lambda label, network: record)
    monkeypatch.setattr(cmd.requests, "post", post)
    monkeypatch.setattr(cmd.requests, "get", get)
    monkeypatch.setattr(cmd.time, "sleep", state.sleeps.append)
    monkeypatch.setattr("builtins.input", ask)
    return state


def run_live(*args):
    out = StringIO()
    call_command(
        "publish_question_nanopubs", "--label", "v1", *args, "--publish", "live",
        stdout=out,
    )  # fmt: skip
    return out.getvalue()


def code(nanopub):
    return nanopub.rsplit("/", 1)[-1]


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
@pytest.mark.filterwarnings("ignore:ConjunctiveGraph:DeprecationWarning")
def test_a_live_run_signs_what_it_announces(live):
    from nanopub.definitions import NANOPUB_REGISTRY_URLS

    out = run_live("--only", "1.1,5.2")

    assert "This signs 5 nanopublications, as" in out
    assert len(live.prompts) == 1
    assert len(live.posts) == 5
    assert {(p["url"], p["redirects"]) for p in live.posts} == {
        (NANOPUB_REGISTRY_URLS[0], False)
    }
    record = json.loads(live.record.read_text())
    assert list(record) == ["set", "1", "1.1", "5", "5.2"]
    assert not [entry for entry in record.values() if entry.get("pending")]

    out = run_live("--only", "1.1,5.2")
    assert "5 of 89 terms are recorded" in out
    assert len(live.prompts) == 1

    out = run_live()

    assert "This signs 84 nanopublications and the index (the release), as" in out
    assert len(live.posts) == 5 + 85
    assert "index" in json.loads(live.record.read_text())

    assert "holds the whole release" in run_live()
    assert len(live.prompts) == 2


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
@pytest.mark.filterwarnings("ignore:ConjunctiveGraph:DeprecationWarning")
def test_each_delivered_nanopublication_is_read_back_from_the_other_registry(live):
    from nanopub.definitions import NANOPUB_REGISTRY_URLS

    live.late = True  # the other registry copies them a moment later

    out = run_live("--only", "1.1")

    record = json.loads(live.record.read_text())
    assert {code(url) for url in live.reads} == {
        code(entry["nanopub"]) for entry in record.values()
    }
    assert all(url.startswith(NANOPUB_REGISTRY_URLS[1]) for url in live.reads)
    assert live.sleeps == [30]  # one wait per run, not per item
    assert "does not serve" not in out

    # One that never shows up is named.
    live.late, live.reads[:] = False, []
    live.statuses = [201, 500]  # a stopped run still reads back what got its 201
    with pytest.raises(CommandError, match="Stopped: 500"):
        run_live("--only", "5.2")  # section 5 goes, then 5.2 fails
    record = json.loads(live.record.read_text())
    assert code(record["5"]["nanopub"]) in {code(url) for url in live.reads}
    pending = record["5.2"]
    assert pending["pending"] is True
    live.unserved.add(code(pending["nanopub"]))
    out = run_live("--only", "5.2")  # sends 5.2 again
    assert f"does not serve these yet; check again later: {pending['nanopub']}" in out


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
@pytest.mark.filterwarnings("ignore:ConjunctiveGraph:DeprecationWarning")
def test_a_refused_nanopublication_stays_pending_and_goes_again_unchanged(live):
    live.statuses = [200]  # not 201: not known to be stored

    with pytest.raises(CommandError, match="Stopped: 200"):
        run_live("--only", "1.1")

    record = json.loads(live.record.read_text())
    assert list(record) == ["set"]
    assert record["set"]["pending"] is True

    out = run_live("--only", "1.1")

    assert "This signs 2 nanopublications and sends 1 signed earlier again" in out
    assert live.posts[1]["trig"] == live.posts[0]["trig"]
    assert not json.loads(live.record.read_text())["set"].get("pending")


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
@pytest.mark.filterwarnings("ignore:ConjunctiveGraph:DeprecationWarning")
@pytest.mark.parametrize(
    ("setup", "refusal"),
    [
        ("other checkout", "Already on the network"),
        ("second version", "more than one nanopublication"),
        ("second release", "Already on the network.*index"),
        ("garbled record", "not valid JSON"),
        ("record of the wrong shape", "not a record of entries"),
        ("garbled signed set", "does not parse"),
        ("garbled answer", "Could not ask"),
        ("empty --only", "needs at least one question number"),
        ("run going on", "Another run"),
    ],
)
def test_a_live_run_refuses_before_asking(live, setup, refusal):
    args = ["--only", "1.1"]
    if setup in ("second version", "second release", "garbled signed set"):
        run_live(*args)
        record = json.loads(live.record.read_text())
        live.network = {e["iri"]: {e["nanopub"]} for e in record.values()}
        live.prompts[:], live.posts[:] = [], []
    if setup == "other checkout":
        live.network = {V1: {"https://w3id.org/np/RA-from-another-checkout"}}
    elif setup == "second version":
        live.network[V1].add("https://w3id.org/np/RA-copy")
    elif setup == "second release":
        live.network["index"] = {"https://w3id.org/np/RA-release-elsewhere"}
    elif setup == "garbled record":
        live.record.write_text("<<<<<<< HEAD\n")
    elif setup == "record of the wrong shape":
        live.record.write_text("[]")
    elif setup == "garbled signed set":
        record["set"]["trig"] = record["set"]["trig"][:200]
        live.record.write_text(json.dumps(record))
    elif setup == "garbled answer":
        live.query = {"results": []}
    elif setup == "empty --only":
        args = ["--only", " , "]

    with ExitStack() as held:
        if setup == "run going on":
            held.enter_context(cmd._one_run_at_a_time(live.record))
        with pytest.raises(CommandError, match=refusal):
            run_live(*args)

    assert live.prompts == []
    assert live.posts == []


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
@pytest.mark.filterwarnings("ignore:ConjunctiveGraph:DeprecationWarning")
def test_our_own_wording_may_get_a_new_version_and_the_questions_never(
    live, monkeypatch
):
    def signed(trig):
        dataset = Dataset(default_union=True)
        dataset.parse(data=trig, format="trig")
        return dataset

    run_live()  # every term and the release
    # As if the set and the sub-questions had gone out under other names.
    record = json.loads(live.record.read_text())
    for key in ("1.2a", "1.2b", "1.2c", "1.2d", "1.2e", "1.2f", "1.2g"):
        record[key]["label"] = f"{key} {record[key]['definition']}"
    live.record.write_text(json.dumps(record))
    before = record
    monkeypatch.setattr(cmd, "SET_NAME", "Renamed question set")

    with pytest.raises(CommandError, match="set is worded differently"):
        run_live()
    out = run_live("--supersede")

    replaced = ["set", "1.2a", "1.2b", "1.2c", "1.2d", "1.2e", "1.2f", "1.2g"]
    assert f"This signs new versions of {', '.join(replaced)} and a new index" in out
    assert len(live.posts) == 90 + 9
    after = json.loads(live.record.read_text())
    kept = set(before) - set(replaced) - {"index"}
    assert {k: after[k]["nanopub"] for k in kept} == {
        k: before[k]["nanopub"] for k in kept
    }
    for key in [*replaced, "index"]:
        assert after[key]["supersedes"] == before[key]["nanopub"]
        assert {str(o) for o in signed(after[key]["trig"]).objects(
            None, cmd.NPX.supersedes
        )} == {before[key]["nanopub"]}  # fmt: skip
    assert after["set"]["label"] == "Renamed question set"
    assert after["1.2a"]["label"] == "1.2 Abstract, sub-question a"
    assert (None, PROV.wasDerivedFrom, PAPER) in signed(after["1.2a"]["trig"])
    assert cmd._index_members(after["index"]["trig"]) == {
        after[key]["nanopub"] for key in after if key != "index"
    }
    assert "Nothing to publish" in run_live("--supersede")

    record = json.loads(live.record.read_text())
    record["5.2"]["definition"] = "An older wording?"
    live.record.write_text(json.dumps(record))
    with pytest.raises(CommandError, match="5.2 is worded differently"):
        run_live("--supersede")


def test_only_takes_the_named_terms_with_their_section_and_the_set(terms):
    assert cmd.with_ancestors(terms, {"5.2"}) == {"set", "5", "5.2"}
    assert cmd.with_ancestors(terms, {"1.2c", "5.2"}) == {
        "set", "1", "1.2", "1.2c", "5", "5.2",
    }  # fmt: skip
    with pytest.raises(ValueError, match="has no 99.9"):
        cmd.with_ancestors(terms, {"99.9"})


def test_only_refuses_a_number_the_question_set_does_not_have():
    with pytest.raises(CommandError, match="has no 99.9"):
        call_command("publish_question_nanopubs", "--label", "v1", "--only", "99.9")


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
@pytest.mark.filterwarnings("ignore:ConjunctiveGraph:DeprecationWarning")
def test_a_first_few_questions_get_no_release_until_all_are_published(source, tmp_path):
    nanopub = pytest.importorskip("nanopub")
    profile = nanopub.Profile(agent_id=str(ORCID), name="Test Person")
    # set, 1, 1.1, 1.2, 1.2a, 1.2b
    terms = cmd.terms_from(source, "v1", adapted=frozenset())[:6]
    lookup_path = tmp_path / "lookup.json"
    sent = []

    cmd.publish(terms, profile, lookup_path, sent.append, only={"1.2a"})

    assert list(json.loads(lookup_path.read_text())) == ["set", "1", "1.2", "1.2a"]
    assert len(sent) == 4  # no release yet

    cmd.publish(terms, profile, lookup_path, sent.append)

    lookup = json.loads(lookup_path.read_text())
    assert list(lookup) == ["set", "1", "1.2", "1.2a", "1.1", "1.2b", "index"]
    assert len(sent) == 7
    assert all(lookup[t.key]["nanopub"] in sent[-1] for t in terms)  # the release


def test_loading_v2_makes_it_the_set_for_new_toxtemps_once(db):
    """Runs init_db as django_startup.sh does."""
    from toxtempass.models import QuestionSet

    v1 = create_questionset_from_json("v1", PersonFactory())

    call_command(
        "init_db", "--label", "v2", "--if-missing", "--current",
        "--display-name", "2019 v2", stdout=StringIO(),
    )  # fmt: skip

    v2 = QuestionSet.objects.get(label="v2")
    assert v2.display_name == "2019 v2"
    assert list(QuestionSet.objects.filter(is_visible=True)) == [v2]
    v1.refresh_from_db()
    assert not v1.is_visible

    # Later starts change nothing, even after an admin shows v1 again.
    QuestionSet.objects.filter(pk=v1.pk).update(is_visible=True)
    out = StringIO()
    call_command("init_db", "--label", "v2", "--if-missing", "--current", stdout=out)
    assert "nothing to do. Offered for new ToxTemps: v1, v2." in out.getvalue()
    assert QuestionSet.objects.filter(is_visible=True).count() == 2


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
def test_v2_is_handled_as_the_release_whose_identifiers_it_carries():
    out = StringIO()
    call_command("publish_question_nanopubs", "--label", "v2", stdout=out)
    assert f"IRIs: {V1}/<number>" in out.getvalue()
    # Never published afresh: no record for the test network, so no run.
    with pytest.raises(CommandError, match="their record, .* is missing"):
        call_command("publish_question_nanopubs", "--label", "v2", "--publish", "test")


@pytest.mark.filterwarnings("ignore:Dataset:DeprecationWarning")
@pytest.mark.filterwarnings("ignore:ConjunctiveGraph:DeprecationWarning")
def test_superseding_from_v2_gives_the_abstract_its_first_labels_again(live):
    """The maintainer's run, on the real record."""
    real = json.loads((settings.BASE_DIR / "ToxTemp_v2.nanopubs.json").read_text())
    live.record.write_text(json.dumps(real))

    out = StringIO()
    call_command(
        "publish_question_nanopubs", "--label", "v2", "--supersede", "--publish", "live",
        stdout=out,
    )  # fmt: skip

    after = json.loads(live.record.read_text())
    labels = {key: real[key]["label"] for key in real if key != "index"}
    changed = {key for key in labels if after[key]["label"] != labels[key]}
    if not changed:  # first labels restored already
        assert live.posts == []
        return
    assert changed == {f"1.2{letter}" for letter in "abcdefg"}
    assert len(live.posts) == len(changed) + 1  # and a new index
    for key in changed:
        assert after[key]["label"] == f"1.2 Abstract, sub-question {key[-1]}"
        assert after[key]["supersedes"] == real[key]["nanopub"]
    assert after["index"]["supersedes"] == real["index"]["nanopub"]
    assert sorted(map(code, live.reads)) == sorted(
        code(after[key]["nanopub"]) for key in [*changed, "index"]
    )  # read back from the other registry
    kept = set(real) - changed - {"index"}
    assert {key: after[key] for key in kept} == {key: real[key] for key in kept}
