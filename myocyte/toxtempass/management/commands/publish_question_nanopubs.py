"""Publish the questions ToxTempAssistant uses as nanopublications.

Each term (the question set, each section, each question and sub-question) gets
a persistent IRI such as https://w3id.org/toxtempassistant/questions/v1/5.2 and
one nanopublication that introduces it, plus an index that is the release.
Without ``--publish`` nothing is signed or sent.

A nanopublication can never be deleted, and a published question set is frozen.
See "Question identifiers" in CLAUDE.md before publishing to the live network.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from rdflib import Dataset, Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, FOAF, PROV, RDF, RDFS, SKOS, XSD

from toxtempass import Config, question_iris

if TYPE_CHECKING:  # the optional group; only imported when publishing
    from nanopub import Nanopub, Profile

# Stands in for the nanopublication's own IRI until signing replaces it with
# https://w3id.org/np/RA... The terms' IRIs are ours and are not touched.
TEMP = Namespace("http://purl.org/nanopub/temp/np/")
NPX = Namespace("http://purl.org/nanopub/x/")
NT = Namespace("https://w3id.org/np/o/ntemplate/")
CITO = Namespace("http://purl.org/spar/cito/")

PAPER = URIRef(Config.reference_toxtemp)
CC_BY = URIRef("https://creativecommons.org/licenses/by/4.0/")
# ToxTemp itself, as the FIP Wizard recorded it in 2025: the record a FAIR
# Implementation Profile declares. Our question set points at it and does not
# stand in for it.
TOXTEMP_RECORD = URIRef(
    "https://w3id.org/np/RABXCF58P5ZJ6B0IBDUXa-32f6n3jDbrs0Z3ZK5hq1w8Y#ToxTemp"
)

# Nanodash templates the concepts follow, so Nanodash shows them as forms
# (checked on the network 2026-11-17). A concept made from CONCEPT_TEMPLATE may
# only carry type, prefLabel, definition, broader, related, exactMatch, inScheme.
# No template fits the question set, so it has none.
CONCEPT_TEMPLATE = URIRef(
    "https://w3id.org/np/RAVkBlSMygOmiOpUzCtYTTR15vHQQ9V7bwLvOAfNL17lE"
)  # "Defining a new SKOS concept"
ATTRIBUTED_AND_DERIVED_TEMPLATE = URIRef(
    "http://purl.org/np/RAefFjYMSnydcZtTqdT8TG8rJeJa76ryG7h10VHQiWKgY"
)  # "Attributed to myself/others and (partly) derived from existing entities"
PUBINFO_TEMPLATES = (
    URIRef("https://w3id.org/np/RACJ58Gvyn91LqCKIO9zu1eijDQIeEff28iyDrJgjSJF8"),
    URIRef("https://w3id.org/np/RA-N4_kFxcruvBTlo1yJv29E4SLOXsx5KO_th69PprMrA"),
)  # "License", "Creator"

# Per question set: the questions whose wording differs from Krebs et al. 2019.
# They are attributed to the publisher as well as derived from the paper, which
# is how CC BY's "indicate if changes were made" is met. A question set gets an
# entry here once its file has been compared with the paper; until then
# publishing it to the live network is refused.
#
# v1, confirmed by the maintainer on 2026-11-17: compared with a filled-in copy
# of the original template (evaluation/real_world/input_files/hNPT), not with
# the paper's own file. All 70 titles and 76 of 77 question texts match, apart
# from straight instead of curly quotes in 2.3, 5.10 and 7.7. Only the main
# question of 1.2 is reworded; its seven sub-questions are the paper's sentences,
# split into separate items here.
ADAPTED_QUESTIONS: dict[str, frozenset[str]] = {"v1": frozenset({"1.2"})}


@dataclass(frozen=True)
class Term:
    """One identifier to mint: the set, a section, a question or a sub-question."""

    key: str  # "set", or the number: "5", "5.2", "1.2a"; the lookup file's key
    kind: str  # "set", "section", "question" or "subquestion"
    label: str
    definition: str
    iri: str
    scheme_iri: str | None = None  # the question set this term belongs to
    parent_iri: str | None = None  # the broader term
    adapted: bool = True  # False only for wording taken unchanged from the paper
    top_concepts: tuple[str, ...] = ()  # the set only: its sections


def terms_from(data: dict[str, Any], label: str, adapted: frozenset[str]) -> list[Term]:
    """List the terms of a ToxTemp_<label>.json, each after the terms it points at.

    The numbers become identifiers, so a title that does not start with its
    number, or a number used twice, is an error and never a guess.
    """
    scheme = question_iris.iri(label)
    terms = []
    for section in data["sections"]:
        title = section["title"].strip()
        number, name = _match(question_iris.SECTION, title).groups()
        section_iri = question_iris.iri(label, number)
        terms.append(
            Term(
                key=number,
                kind="section",
                label=title,
                definition=f"Section {number} of the ToxTemp template: {name}.",
                iri=section_iri,
                scheme_iri=scheme,
            )
        )
        for subsection in section["subsections"]:
            title = subsection["title"].strip()
            key = _match(question_iris.QUESTION, title).group(1)
            if not key.startswith(f"{number}."):
                raise ValueError(f"'{title}' is not numbered under section {number}.")
            question_iri = question_iris.iri(label, key)
            terms.append(
                Term(
                    key=key,
                    kind="question",
                    label=title,
                    definition=subsection["question"].strip(),
                    iri=question_iri,
                    scheme_iri=scheme,
                    parent_iri=section_iri,
                    adapted=key in adapted,
                )
            )
            for position, subquestion in enumerate(subsection.get("subquestions", [])):
                subkey = question_iris.subquestion_key(key, position)
                terms.append(
                    Term(
                        key=subkey,
                        kind="subquestion",
                        label=f"{title}, sub-question {subkey[-1]}",
                        definition=subquestion["question"].strip(),
                        iri=question_iris.iri(label, subkey),
                        scheme_iri=scheme,
                        parent_iri=question_iri,
                    )
                )
    the_set = Term(
        key="set",
        kind="set",
        label=f"ToxTempAssistant question set {label}",
        definition=_set_definition(adapted, terms),
        iri=scheme,
        top_concepts=tuple(t.iri for t in terms if t.kind == "section"),
    )
    terms.insert(0, the_set)
    keys = [term.key for term in terms]
    if repeated := sorted({key for key in keys if keys.count(key) > 1}):
        raise ValueError(f"Numbers used more than once: {', '.join(repeated)}.")
    if empty := [term.key for term in terms if not term.definition]:
        raise ValueError(f"No question text for: {', '.join(empty)}.")
    return terms


def _set_definition(adapted: frozenset[str], terms: list[Term]) -> str:
    definition = (
        "The questions ToxTempAssistant uses to describe cell-based toxicological "
        "test methods: the questions of the ToxTemp template (Krebs et al., ALTEX "
        f"2019, {PAPER}), with ToxTemp's own numbering."
    )
    if adapted:
        definition += f" Worded differently from the paper: {', '.join(sorted(adapted))}."
    if any(t.kind == "subquestion" for t in terms):
        definition += (
            " Questions the paper asks together under one number are listed "
            "separately here, with a letter added to the number."
        )
    return definition


def _match(pattern: re.Pattern[str], title: str) -> re.Match[str]:
    found = pattern.fullmatch(title)
    if not found:
        raise ValueError(f"'{title}' does not start with its number.")
    return found


def build_graphs(term: Term, orcid: URIRef, name: str) -> tuple[Graph, Graph, Graph]:
    """Build a term's assertion, provenance and publication info, unsigned.

    The creation time is left out: the registry wants it fresh, so it is added
    just before signing.
    """
    this, node = TEMP[""], URIRef(term.iri)
    is_set = term.kind == "set"
    rdf_type = SKOS.ConceptScheme if is_set else SKOS.Concept

    assertion = Graph()
    assertion.add((node, RDF.type, rdf_type))
    assertion.add((node, SKOS.prefLabel, Literal(term.label)))
    assertion.add((node, SKOS.definition, Literal(term.definition)))
    if is_set:
        # Cited by its DOI, not by the file's reference string, whose page range
        # is wrong.
        # A typed citation (CiTO): the set is derived from the paper.
        assertion.bind("cito", CITO)
        assertion.add((node, CITO.citesAsSourceDocument, PAPER))
        assertion.add((node, DCTERMS.conformsTo, TOXTEMP_RECORD))
        for section in term.top_concepts:
            assertion.add((node, SKOS.hasTopConcept, URIRef(section)))
    else:
        assertion.add((node, SKOS.inScheme, URIRef(term.scheme_iri)))
        if term.parent_iri:
            assertion.add((node, SKOS.broader, URIRef(term.parent_iri)))

    # The paper's authors wrote the questions; the publisher is named only for
    # wording that is not theirs.
    # A question copied word for word is a quotation of the paper; wording that
    # is ours is derived from it, and attributed to the publisher as well.
    provenance = Graph()
    if term.adapted:
        provenance.add((TEMP.assertion, PROV.wasDerivedFrom, PAPER))
        provenance.add((TEMP.assertion, PROV.wasAttributedTo, orcid))
    else:
        provenance.add((TEMP.assertion, PROV.wasQuotedFrom, PAPER))

    pubinfo = Graph()
    pubinfo.add((this, DCTERMS.creator, orcid))
    pubinfo.add((this, DCTERMS.license, CC_BY))
    pubinfo.add((this, RDFS.label, Literal(term.label)))
    pubinfo.add((this, NPX.introduces, node))
    pubinfo.add((this, NPX.hasNanopubType, rdf_type))
    pubinfo.add((orcid, FOAF.name, Literal(name)))
    if not is_set:
        pubinfo.add((this, NT.wasCreatedFromTemplate, CONCEPT_TEMPLATE))
        if term.adapted:  # no template describes a quotation
            pubinfo.add(
                (
                    this,
                    NT.wasCreatedFromProvenanceTemplate,
                    ATTRIBUTED_AND_DERIVED_TEMPLATE,
                )
            )
        for template in PUBINFO_TEMPLATES:
            pubinfo.add((this, NT.wasCreatedFromPubinfoTemplate, template))
    return assertion, provenance, pubinfo


def frozen_problems(terms: list[Term], lookup: dict[str, dict]) -> list[str]:
    """List how these terms differ from what the lookup file says was published.

    A published question set never changes: changed wording, a removed term or,
    once the release (the index) is out, an added term belong in a new version.
    """
    published = {key: entry for key, entry in lookup.items() if key != "index"}
    keys = {term.key for term in terms}
    problems = [
        f"{term.key} is worded differently"
        for term in terms
        if term.key in published
        and (published[term.key].get("label"), published[term.key].get("definition"))
        != (term.label, term.definition)
    ]
    problems += [f"{key} is gone" for key in published if key not in keys]
    if "index" in lookup:
        problems += [f"{term.key} is new" for term in terms if term.key not in published]
    return problems


def export_problems(terms: list[Term], document: dict[str, Any]) -> list[str]:
    """List where a ToxTemp exported from the running app differs from these terms.

    For use before publishing. Publishing freezes the wording in the file, and
    the app only gives a question its IRI while the database holds that wording.
    """
    wanted = {term.key: term for term in terms if term.kind != "set"}
    found: dict[str, tuple[str | None, str | None]] = {}
    for section in document["sections"]:
        if number := question_iris.SECTION.fullmatch(section["title"].strip()):
            found[number.group(1)] = (section["title"].strip(), None)
        for subsection in section["subsections"]:
            title = subsection["title"].strip()
            if not (number := question_iris.QUESTION.fullmatch(title)):
                continue
            key = number.group(1)
            questions = sorted(subsection["questions"], key=lambda q: q["id"])
            subquestions = [q for q in questions if q["parent_question_id"] is not None]
            for q in questions:
                if q["parent_question_id"] is None:
                    found[key] = (title, q["question_text"].strip())
            for position, q in enumerate(subquestions):
                subkey = question_iris.subquestion_key(key, position)
                found[subkey] = (None, q["question_text"].strip())
    problems = [f"{key} is not in the export" for key in wanted if key not in found]
    for key, (label, definition) in found.items():
        term = wanted.get(key)
        if term is None:
            problems.append(f"{key} is in the export but not in the file")
        elif (
            (term.kind == "section" and label != term.label)
            or (
                term.kind == "question"
                and (label, definition) != (term.label, term.definition)
            )
            or (term.kind == "subquestion" and definition != term.definition)
        ):
            problems.append(f"{key} is worded differently in the export")
    return problems


def with_ancestors(terms: list[Term], keys: set[str]) -> set[str]:
    """Return these terms' keys with those of their sections and the set.

    A question is published with what it points at, so its links resolve.
    """
    by_iri = {term.iri: term for term in terms}
    by_key = {term.key: term for term in terms}
    if unknown := sorted(keys - set(by_key)):
        raise ValueError(f"The question set has no {', '.join(unknown)}.")
    selected = {"set"}
    for key in keys:
        term = by_key[key]
        while term is not None:
            selected.add(term.key)
            term = by_iri.get(term.parent_iri)
    return selected


def publish(
    terms: list[Term],
    profile: "Profile",
    lookup_path: Path,
    post: Callable[[str], None],
    only: set[str] | None = None,
) -> dict[str, dict[str, str]]:
    """Sign and send every term the lookup file does not hold yet, then the index.

    ``only`` limits this run to those terms, with their sections and the set. The
    index, which is the release, follows only once every term is published, so a
    later run without ``only`` completes the set.

    Safe to run again after any failure: nothing is published twice. Refuses to
    touch a question set whose published wording or terms have changed.
    """
    selected = with_ancestors(terms, only) if only else {t.key for t in terms}
    lookup = json.loads(lookup_path.read_text()) if lookup_path.exists() else {}
    if problems := frozen_problems(terms, lookup):
        raise ValueError(
            f"A published question set is frozen: {'; '.join(problems)}. "
            "Put the change in a new question set version."
        )

    from nanopub import Nanopub, NanopubConf, NanopubIndex  # optional group

    conf = NanopubConf(profile=profile, add_pubinfo_generated_time=False)
    orcid = URIRef(profile.agent_id)

    def save() -> None:
        lookup_path.write_text(json.dumps(lookup, indent=2) + "\n")

    def deliver(key: str) -> None:
        post(lookup[key]["pending"])
        del lookup[key]["pending"]
        save()

    def send(key: str, signed: "Nanopub", **entry: str) -> None:
        # Written down before it is sent. If the answer is lost on the way back,
        # the rerun sends these same bytes again (same hash, so the registry
        # holds one nanopublication) instead of signing a second one, which
        # would be a second, undeletable version of the same term.
        lookup[key] = {
            **entry,
            "nanopub": signed.source_uri,
            "pending": signed.rdf.serialize(format="trig"),
        }
        save()
        deliver(key)

    for key in [key for key, entry in lookup.items() if "pending" in entry]:
        deliver(key)

    for term in terms:
        if term.key in lookup or term.key not in selected:
            continue
        assertion, provenance, pubinfo = build_graphs(term, orcid, profile.name)
        pubinfo.add((TEMP[""], DCTERMS.created, _now()))
        signed = Nanopub(
            conf=conf, assertion=assertion, provenance=provenance, pubinfo=pubinfo
        )
        signed.sign()
        send(term.key, signed, iri=term.iri, label=term.label, definition=term.definition)

    if "index" not in lookup and all(term.key in lookup for term in terms):
        the_set, day = terms[0], datetime.now(timezone.utc).date().isoformat()
        title = f"{the_set.label}, published {day}"
        # ponytail: one index holds up to 1100 nanopublications; a larger set
        # needs nanopub's create_nanopub_index, which splits it.
        index = NanopubIndex(
            conf,
            [lookup[term.key]["nanopub"] for term in terms],
            title=title,
            description=(
                f"The release of the {the_set.label}: the nanopublications of the "
                "question set, its sections and its questions, in the wording "
                f"published on {day}."
            ),
            creation_time=str(_now()),
            creators=[profile.agent_id],
            see_also=the_set.iri,
        )
        # The library leaves these out; every other nanopublication here has them.
        index.pubinfo.add((TEMP[""], RDFS.label, Literal(title)))
        index.pubinfo.add((TEMP[""], DCTERMS.creator, orcid))
        index.pubinfo.add((TEMP[""], DCTERMS.license, CC_BY))
        index.sign()
        send("index", index)
    return lookup


def _now() -> Literal:
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    return Literal(now.replace("+00:00", "Z"), datatype=XSD.dateTime)


def _trig(term: Term, orcid: URIRef, name: str) -> str:
    """Show a term as the unsigned nanopublication it would become."""
    dataset = Dataset()
    for prefix, namespace in (("sub", TEMP), ("npx", NPX), ("nt", NT), ("cito", CITO)):
        dataset.bind(prefix, namespace)
    parts = zip(
        ("assertion", "provenance", "pubinfo"),
        build_graphs(term, orcid, name),
        strict=True,
    )
    for part, graph in parts:
        named = dataset.graph(TEMP[part])
        for triple in graph:
            named.add(triple)
    return dataset.serialize(format="trig")


class Command(BaseCommand):
    """Dry run by default; --publish test|live signs and sends."""

    help = (
        "Publish the questions of ToxTemp_<label>.json as nanopublications. "
        "Without --publish it only shows what would be published."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Take the question set label and the network to publish to."""
        parser.add_argument(
            "--label",
            required=True,
            help="Label matching the JSON filename: ToxTemp_<label>.json",
        )
        parser.add_argument(
            "--compare-export",
            metavar="FILE",
            help="A ToxTemp downloaded as JSON from the running app. Reports where "
            "its sections and questions differ from the file, and publishes nothing.",
        )
        parser.add_argument(
            "--only",
            metavar="NUMBERS",
            help="Comma-separated question numbers, e.g. 1.1,5.2: publish only these, "
            "with their sections and the set. The release (index) waits until every "
            "question is published.",
        )
        parser.add_argument(
            "--publish",
            choices=("test", "live"),
            help="Sign with the key in ~/.nanopub and publish to this network. "
            "'live' is permanent.",
        )

    def handle(self, *args: object, **options: object) -> None:
        """Show the terms, or publish the ones the lookup file does not hold."""
        label, network = options["label"], options["publish"]
        path = settings.BASE_DIR / f"ToxTemp_{label}.json"
        if network == "live" and label not in ADAPTED_QUESTIONS:
            raise CommandError(
                f"{path.name} has not been compared with the paper yet. List the "
                "questions whose wording differs in ADAPTED_QUESTIONS first."
            )
        try:
            terms = terms_from(
                json.loads(path.read_text()),
                label,
                ADAPTED_QUESTIONS.get(label, frozenset()),
            )
        except FileNotFoundError:
            raise CommandError(f"Could not find {path.name}") from None
        except ValueError as error:
            raise CommandError(str(error)) from None
        only = None
        if options["only"]:
            only = {key.strip() for key in options["only"].split(",") if key.strip()}
            try:
                selected = with_ancestors(terms, only)
            except ValueError as error:
                raise CommandError(str(error)) from None
            terms_now = [term for term in terms if term.key in selected]
        else:
            terms_now = terms

        if options["compare_export"]:
            document = json.loads(Path(options["compare_export"]).read_text())
            if problems := export_problems(terms, document):
                raise CommandError(
                    f"The export differs from {path.name}:\n" + "\n".join(problems)
                )
            self.stdout.write(
                self.style.SUCCESS(
                    f"The export's sections and questions are worded as in {path.name}."
                )
            )
            return
        if not network:
            self._dry_run(label, terms_now)
            return

        try:
            from nanopub import load_profile
            from nanopub.definitions import (
                NANOPUB_REGISTRY_URLS,
                TEST_NANOPUB_REGISTRY_URL,
            )
            from nanopub.profile import ProfileError
        except ImportError:
            raise CommandError(
                "Publishing needs the optional group: poetry install --with nanopub"
            ) from None
        try:
            profile = load_profile()
        except ProfileError as error:
            raise CommandError(f"No signing key found in ~/.nanopub: {error}") from None

        server = TEST_NANOPUB_REGISTRY_URL
        if network == "live":
            server = NANOPUB_REGISTRY_URLS[0]
            release = " and an index" if only is None else ""
            self.stdout.write(
                f"This signs up to {len(terms_now)} nanopublications{release} as "
                f"{profile.agent_id} and publishes them to {server}.\n"
                "They can never be deleted."
            )
            if input("Type 'publish live' to go ahead: ") != "publish live":
                raise CommandError("Nothing was published.")

        def post(trig: str) -> None:
            response = requests.post(
                server,
                data=trig.encode(),
                headers={"Content-Type": "application/trig"},
                timeout=60,
            )
            response.raise_for_status()

        lookup_path = question_iris.lookup_path(label, network)
        try:
            lookup = publish(terms, profile, lookup_path, post, only=only)
        except ValueError as error:
            raise CommandError(str(error)) from None
        except requests.RequestException as error:
            raise CommandError(
                f"Stopped: {error}\nWhat was published is recorded in "
                f"{lookup_path.name}. Run the same command again to continue."
            ) from None
        published = len([key for key in lookup if key != "index"])
        where = f"on the {network} network, recorded in {lookup_path.name}"
        if "index" in lookup:
            message = f"All {published} terms and the index (the release) are {where}."
        else:
            message = (
                f"{published} of {len(terms)} terms are {where}. "
                "The release (index) follows once all are."
            )
        self.stdout.write(self.style.SUCCESS(message))

    def _dry_run(self, label: str, terms: list[Term]) -> None:
        orcid = URIRef("https://orcid.org/0000-0002-1825-0097")  # ORCID's example iD
        largest = max(
            sum(map(len, build_graphs(term, orcid, "Dry Run"))) for term in terms
        )
        self.stdout.write(f"IRIs: {question_iris.iri(label)}/<number>\n")
        for term in terms:
            wording = "our wording" if term.adapted else "from the paper"
            self.stdout.write(f"{term.key:<12}{term.kind:<13}{wording:<16}{term.label}")
        self.stdout.write(
            f"\n{len(terms)} terms, at most {largest} triples each before signing "
            "(the limit is 1200). Nothing was signed or sent.\n"
        )
        for term in (terms[0], next(t for t in terms if t.kind == "question")):
            self.stdout.write(_trig(term, orcid, "Dry Run"))
