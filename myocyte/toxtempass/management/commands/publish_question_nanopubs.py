"""Publish the ToxTemp questions as nanopublications, to give each a permanent IRI.

One nanopublication per term (the question set, each section, each question and
sub-question) plus an index. Without ``--publish`` nothing is signed or sent.

A nanopublication can never be deleted, and only the key that signed it can
supersede or retract it. See "Question identifiers" in CLAUDE.md before
publishing anything to the live network.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from string import ascii_lowercase
from typing import TYPE_CHECKING, Any

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from rdflib import Dataset, Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, FOAF, PROV, RDF, RDFS, SKOS, XSD

from toxtempass import Config

if TYPE_CHECKING:  # the optional group; only imported when publishing
    from nanopub import Nanopub, Profile

# Stands in for the nanopublication's own IRI until signing replaces it with
# https://w3id.org/np/RA.../ (so TEMP["1.1"] becomes .../RA.../1.1).
TEMP = Namespace("http://purl.org/nanopub/temp/np/")
NPX = Namespace("http://purl.org/nanopub/x/")
NT = Namespace("https://w3id.org/np/o/ntemplate/")

PAPER = URIRef(Config.reference_toxtemp)
CC_BY = URIRef("https://creativecommons.org/licenses/by/4.0/")
# ToxTemp as described by the FAIR Implementation Profile wizard (2025).
TOXTEMP_FIP = URIRef(
    "https://w3id.org/np/RABXCF58P5ZJ6B0IBDUXa-32f6n3jDbrs0Z3ZK5hq1w8Y#ToxTemp"
)

# Nanodash templates the nanopublications follow, so Nanodash shows them as
# forms (checked on the network 2026-11-17). A concept made from the first may
# only carry type, prefLabel, definition, broader, related, exactMatch, inScheme.
CONCEPT_TEMPLATE = URIRef(
    "https://w3id.org/np/RAVkBlSMygOmiOpUzCtYTTR15vHQQ9V7bwLvOAfNL17lE"
)  # "Defining a new SKOS concept"
DERIVED_TEMPLATE = URIRef(
    "https://w3id.org/np/RAHKGU7g81YLKWl0S7g0oKdiRD5LhcPFMjVkAgLnipR_g"
)  # "Derived from an external entity"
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

_SECTION = re.compile(r"(\d+)\.\s+(\S.*)")
_QUESTION = re.compile(r"(\d+\.\d+)\s+\S.*")


@dataclass(frozen=True)
class Term:
    """One identifier to mint: the set, a section, a question or a sub-question."""

    key: str  # the IRI's last part and the lookup key: "toxtemp-v1", "1", "1.1", "1.2a"
    kind: str  # "set", "section", "question" or "subquestion"
    label: str
    definition: str
    scheme: str | None = None  # key of the set this term belongs to
    parent: str | None = None  # key of the broader term
    adapted: bool = True  # False only for wording taken unchanged from the paper
    citation: str | None = None  # the set only: the paper, as a readable reference


def terms_from(data: dict[str, Any], label: str, adapted: frozenset[str]) -> list[Term]:
    """List the terms of a ToxTemp_<label>.json, each after the terms it points at.

    The keys become permanent, so a title that does not start with its number, or
    a number used twice, is an error and never a guess.
    """
    set_key = f"toxtemp-{label}"
    terms = [
        Term(
            key=set_key,
            kind="set",
            label=f"ToxTemp question set {label}",
            definition=(
                "The questions of the ToxTemp template for describing cell-based "
                "toxicological test methods, as numbered and used in "
                f"ToxTempAssistant (question set {label})."
            ),
            citation=data["reference"],
        )
    ]
    for section in data["sections"]:
        title = section["title"].strip()
        number, name = _match(_SECTION, title).groups()
        terms.append(
            Term(
                key=number,
                kind="section",
                label=title,
                definition=f"Section {number} of the ToxTemp template: {name}.",
                scheme=set_key,
            )
        )
        for subsection in section["subsections"]:
            title = subsection["title"].strip()
            key = _match(_QUESTION, title).group(1)
            if not key.startswith(f"{number}."):
                raise ValueError(f"'{title}' is not numbered under section {number}.")
            terms.append(
                Term(
                    key=key,
                    kind="question",
                    label=title,
                    definition=subsection["question"].strip(),
                    scheme=set_key,
                    parent=number,
                    adapted=key in adapted,
                )
            )
            # Sub-questions have no number in the file; their position is it.
            for position, subquestion in enumerate(subsection.get("subquestions", [])):
                letter = ascii_lowercase[position]
                terms.append(
                    Term(
                        key=f"{key}{letter}",
                        kind="subquestion",
                        label=f"{title}, sub-question {letter}",
                        definition=subquestion["question"].strip(),
                        scheme=set_key,
                        parent=key,
                    )
                )
    keys = [term.key for term in terms]
    if repeated := sorted({key for key in keys if keys.count(key) > 1}):
        raise ValueError(f"Numbers used more than once: {', '.join(repeated)}.")
    if empty := [term.key for term in terms if not term.definition]:
        raise ValueError(f"No question text for: {', '.join(empty)}.")
    return terms


def _match(pattern: re.Pattern[str], title: str) -> re.Match[str]:
    found = pattern.fullmatch(title)
    if not found:
        raise ValueError(f"'{title}' does not start with its number.")
    return found


def build_graphs(
    term: Term, iris: dict[str, str], orcid: URIRef, name: str
) -> tuple[Graph, Graph, Graph]:
    """Build a term's assertion, provenance and publication info, unsigned.

    ``iris`` holds the IRIs of the terms published so far. The creation time is
    left out: the registry wants it fresh, so it is added just before signing.
    """
    this, node = TEMP[""], TEMP[term.key]
    is_set = term.kind == "set"
    rdf_type = SKOS.ConceptScheme if is_set else SKOS.Concept

    assertion = Graph()
    assertion.add((node, RDF.type, rdf_type))
    assertion.add((node, SKOS.prefLabel, Literal(term.label)))
    assertion.add((node, SKOS.definition, Literal(term.definition)))
    if is_set:
        assertion.add((node, DCTERMS.source, PAPER))
        assertion.add((node, DCTERMS.bibliographicCitation, Literal(term.citation)))
        assertion.add((node, RDFS.seeAlso, TOXTEMP_FIP))
    else:
        assertion.add((node, SKOS.inScheme, URIRef(iris[term.scheme])))
        if term.parent:
            assertion.add((node, SKOS.broader, URIRef(iris[term.parent])))

    # The paper's authors wrote the questions; the publisher is named only for
    # wording that is not theirs.
    provenance = Graph()
    provenance.add((TEMP.assertion, PROV.wasDerivedFrom, PAPER))
    if term.adapted:
        provenance.add((TEMP.assertion, PROV.wasAttributedTo, orcid))

    pubinfo = Graph()
    pubinfo.add((this, DCTERMS.creator, orcid))
    pubinfo.add((this, DCTERMS.license, CC_BY))
    pubinfo.add((this, RDFS.label, Literal(term.label)))
    pubinfo.add((this, NPX.introduces, node))
    pubinfo.add((this, NPX.hasNanopubType, rdf_type))
    pubinfo.add((orcid, FOAF.name, Literal(name)))
    if not is_set:  # no template on the network fits a concept scheme
        pubinfo.add((this, NT.wasCreatedFromTemplate, CONCEPT_TEMPLATE))
        pubinfo.add(
            (
                this,
                NT.wasCreatedFromProvenanceTemplate,
                ATTRIBUTED_AND_DERIVED_TEMPLATE if term.adapted else DERIVED_TEMPLATE,
            )
        )
        for template in PUBINFO_TEMPLATES:
            pubinfo.add((this, NT.wasCreatedFromPubinfoTemplate, template))
    return assertion, provenance, pubinfo


def publish(
    terms: list[Term],
    profile: "Profile",
    lookup_path: Path,
    post: Callable[[str], None],
) -> dict[str, dict[str, str]]:
    """Sign and send every term the lookup file does not hold yet, then the index.

    Safe to run again after any failure: nothing is published twice.
    """
    from nanopub import Nanopub, NanopubConf, create_nanopub_index  # optional group

    conf = NanopubConf(profile=profile, add_pubinfo_generated_time=False)
    orcid = URIRef(profile.orcid_id)
    lookup = json.loads(lookup_path.read_text()) if lookup_path.exists() else {}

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
        # would get a new IRI and could never be removed.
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
        if term.key in lookup:
            continue
        iris = {key: entry["iri"] for key, entry in lookup.items() if "iri" in entry}
        assertion, provenance, pubinfo = build_graphs(term, iris, orcid, profile.name)
        pubinfo.add((TEMP[""], DCTERMS.created, _now()))
        signed = Nanopub(
            conf=conf, assertion=assertion, provenance=provenance, pubinfo=pubinfo
        )
        signed.sign()
        iri = signed.pubinfo.value(URIRef(signed.source_uri), NPX.introduces)
        send(term.key, signed, iri=str(iri))

    if "index" not in lookup:
        [index] = create_nanopub_index(
            conf,
            [lookup[term.key]["nanopub"] for term in terms],
            title=f"{terms[0].label}: nanopublication index",
            description=(
                f"The nanopublications that introduce the {terms[0].label}, "
                "its sections and its questions."
            ),
            creation_time=str(_now()),
            creators=[profile.orcid_id],
        )
        send("index", index)
    return lookup


def _now() -> Literal:
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    return Literal(now.replace("+00:00", "Z"), datatype=XSD.dateTime)


def _trig(term: Term, iris: dict[str, str], orcid: URIRef, name: str) -> str:
    """Show a term as the unsigned nanopublication it would become."""
    dataset = Dataset()
    for prefix, namespace in (("sub", TEMP), ("npx", NPX), ("nt", NT)):
        dataset.bind(prefix, namespace)
    parts = zip(
        ("assertion", "provenance", "pubinfo"),
        build_graphs(term, iris, orcid, name),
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

        if not network:
            self._dry_run(terms)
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
            self.stdout.write(
                f"This signs {len(terms)} nanopublications and an index as "
                f"{profile.orcid_id} and publishes them to {server}.\n"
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

        lookup_path = settings.BASE_DIR / f"nanopubs_ToxTemp_{label}.{network}.json"
        try:
            lookup = publish(terms, profile, lookup_path, post)
        except requests.RequestException as error:
            raise CommandError(
                f"Stopped: {error}\nWhat was published is recorded in "
                f"{lookup_path.name}. Run the same command again to continue."
            ) from None
        self.stdout.write(
            self.style.SUCCESS(
                f"{len(lookup) - 1} terms and the index are on the {network} "
                f"network; their IRIs are in {lookup_path.name}."
            )
        )

    def _dry_run(self, terms: list[Term]) -> None:
        orcid = URIRef("https://orcid.org/0000-0002-1825-0097")  # ORCID's example iD
        iris = {term.key: f"https://w3id.org/np/RA-DRY-RUN/{term.key}" for term in terms}
        largest = max(
            sum(map(len, build_graphs(term, iris, orcid, "Dry Run"))) for term in terms
        )
        for term in terms:
            wording = "our wording" if term.adapted else "from the paper"
            self.stdout.write(f"{term.key:<12}{term.kind:<13}{wording:<16}{term.label}")
        self.stdout.write(
            f"\n{len(terms)} terms, at most {largest} triples each before signing "
            "(the limit is 1200). Nothing was signed or sent.\n"
        )
        for term in (terms[0], next(t for t in terms if t.kind == "question")):
            self.stdout.write(_trig(term, iris, orcid, "Dry Run"))
