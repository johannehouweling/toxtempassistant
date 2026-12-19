"""Publish the questions ToxTempAssistant uses as nanopublications.

Each term (the question set, each section, each question and sub-question) gets
a persistent IRI such as https://w3id.org/toxtempassistant/questions/v1/5.2 and
one nanopublication that introduces it, plus an index that is the release.
Without ``--publish`` nothing is signed or sent.

A nanopublication can never be deleted, and a published question set is frozen.
See "Question identifiers" in CLAUDE.md before publishing to the live network.
"""

import fcntl
import json
import os
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from rdflib import Dataset, Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, FOAF, OWL, PROV, RDF, RDFS, SKOS, XSD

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
# OECD Guidance Document 211 for describing non-guideline in vitro test methods
# (OECD 2017, as the ToxTemp paper cites it), which ToxTemp was developed to fulfil.
OECD_GD211 = URIRef("https://doi.org/10.1787/9789264274730-en")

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

# Asked before a live run whether any IRI of the set is already introduced.
QUERY_SERVICE = "https://query.knowledgepixels.com/repo/full"

# The question set's name, the same in every version: its version (the label of
# ToxTemp_<label>.json) is in its IRI and its owl:versionInfo.
SET_NAME = "ToxTemp question set"

# Per question set: the questions whose wording differs from Krebs et al. 2019.
# They are attributed to the publisher as well as derived from the paper, which
# is how CC BY's "indicate if changes were made" is met. A question set gets an
# entry here once its file has been compared with the paper; until then
# publishing it to the live network is refused.
#
# v1, compared on 2026-12-19 with the questionnaire the paper prints (Box 1,
# pp. 685-692): all 11 section titles and 70 question titles match. Of the 77
# question texts only 1.2's lead-in is reworded; its seven sub-questions are the
# paper's items, listed separately. 9.3 had lost its last three questions and
# 4.9 a capital letter; both were restored from the paper (migration 0051). The
# rest match apart from typography (single for double quotes in 2.3, 5.10 and
# 7.7, a Greek mu for the micro sign in 4.3, EC10 and EC50 without their
# subscripts in 6.4, 7.3 and 7.4), and 2.4 quotes only its first two sentences;
# the rest of 2.4 is the app's guidance, which is not published. An earlier
# comparison, with a ToxTempAssistant export, could not see any of this.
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
    version: str | None = None  # the set only: its version, e.g. "v1"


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
                        # ToxTemp titles none of them, so the label is the
                        # number and the question itself. Splitting 1.2 into
                        # lettered items is ours, so each counts as our wording.
                        label=f"{subkey} {subquestion['question'].strip()}",
                        definition=subquestion["question"].strip(),
                        iri=question_iris.iri(label, subkey),
                        scheme_iri=scheme,
                        parent_iri=question_iri,
                    )
                )
    the_set = Term(
        key="set",
        kind="set",
        label=SET_NAME,
        version=label,
        definition=_set_definition(),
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


def _set_definition() -> str:
    # Published with the first term and frozen from then on, so it states nothing
    # a later term could contradict.
    return (
        f"Questions as cited from the ToxTemp template (Krebs et al., ALTEX 2019, "
        f"{PAPER}) to "
        "describe non-guideline cell-based toxicological test methods in line with "
        f"OECD Guidance Document 211 (GD211, OECD 2017, {OECD_GD211}). Questions are "
        "used by ToxTempAssistant."
    )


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
        # Cited by its DOI: the file's reference string gives only the pages of
        # Box 1, the questionnaire (685-692), not the article's (682-699).
        # A typed citation (CiTO): the set is derived from the paper.
        assertion.bind("cito", CITO)
        assertion.add((node, CITO.citesAsSourceDocument, PAPER))
        assertion.add((node, DCTERMS.conformsTo, TOXTEMP_RECORD))
        assertion.add((node, DCTERMS.conformsTo, OECD_GD211))
        assertion.add((node, OWL.versionInfo, Literal(term.version)))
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
    if not is_set:  # no template fits the question set's assertion
        pubinfo.add((this, NT.wasCreatedFromTemplate, CONCEPT_TEMPLATE))
    if term.adapted:  # no template describes a quotation
        pubinfo.add(
            (this, NT.wasCreatedFromProvenanceTemplate, ATTRIBUTED_AND_DERIVED_TEMPLATE)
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
    # The set lists its sections, so they are frozen with it even before the index.
    the_set = next((term for term in terms if term.kind == "set"), None)
    if the_set and "trig" in published.get("set", {}):
        try:
            listed = _top_concepts(published["set"]["trig"])
        except Exception:  # noqa: BLE001 - rdflib raises several kinds
            raise ValueError(
                "The set's signed TriG in the record does not parse. Restore the "
                "record from git."
            ) from None
        if listed != set(the_set.top_concepts):
            problems.append("the set's sections are not the ones it was published with")
    return problems


def _top_concepts(trig: str) -> set[str]:
    """Return the sections a published question set lists."""
    dataset = Dataset(default_union=True)
    dataset.parse(data=trig, format="trig")
    return {str(section) for section in dataset.objects(None, SKOS.hasTopConcept)}


def _recorded(lookup: dict[str, dict]) -> dict[str, str]:
    """Map each IRI the record holds, and "index", to its nanopublication."""
    recorded = {e["iri"]: e["nanopub"] for e in lookup.values() if "iri" in e}
    if "index" in lookup:
        recorded["index"] = lookup["index"]["nanopub"]
    return recorded


def unrecorded(lookup: dict[str, dict], introduced: dict[str, set[str]]) -> list[str]:
    """List the IRIs (and "index") the network has, but not as the lookup records.

    Publishing any of them would make a second, permanent version.
    """
    recorded = _recorded(lookup)
    return sorted(iri for iri, nps in introduced.items() if recorded.get(iri) not in nps)


def duplicated(lookup: dict[str, dict], introduced: dict[str, set[str]]) -> list[str]:
    """List the IRIs the network has as recorded and also as another nanopublication."""
    recorded = _recorded(lookup)
    return sorted(
        iri
        for iri, nps in introduced.items()
        if recorded.get(iri) in nps and len(nps) > 1
    )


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


def supersedable(terms: list[Term], lookup: dict[str, dict]) -> list[Term]:
    """Return the published terms whose own wording may get a new version.

    Only words that are ours and not a question's: the set's name and
    description, and the sub-questions' labels. Every question text is frozen.
    """
    changed = []
    for term in terms:
        entry = lookup.get(term.key) or {}
        if "label" not in entry:
            continue
        label = entry["label"] != term.label
        definition = entry["definition"] != term.definition
        if (term.kind == "set" and (label or definition)) or (
            term.kind == "subquestion" and label and not definition
        ):
            changed.append(term)
    return changed


def refuse_to_publish(
    terms: list[Term],
    lookup: dict[str, dict],
    introduced: dict[str, set[str]],
    name: str,
    supersede: bool = False,
) -> None:
    """Raise ValueError if publishing these terms could change or repeat a release.

    ``supersede`` lets through the changes ``supersedable`` allows.
    """
    problems = frozen_problems(terms, lookup)
    if supersede:
        allowed = {f"{t.key} is worded differently" for t in supersedable(terms, lookup)}
        problems = [problem for problem in problems if problem not in allowed]
    if problems:
        raise ValueError(
            f"A published question set is frozen: {'; '.join(problems)}. "
            "Put the change in a new question set version."
        )
    if unknown := unrecorded(lookup, introduced):
        raise ValueError(
            f"Already on the network, but not as {name} records it: "
            f"{', '.join(unknown)}. Restore that file from git; publishing these "
            "again would make second versions."
        )
    if twice := duplicated(lookup, introduced):
        raise ValueError(
            f"Introduced by more than one nanopublication: {', '.join(twice)}. "
            f"Retract the ones {name} does not record, with the key that signed them."
        )


@contextmanager
def _one_run_at_a_time(lookup_path: Path) -> Iterator[None]:
    """Refuse a second run on a lookup file while one is going on.

    Two runs at once would each sign the same terms: two versions of each.
    """
    lock = lookup_path.with_name(f".{lookup_path.name}.lock")  # beside the file
    with open(lock, "w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"Another run is publishing {lookup_path.name}.") from None
        yield


def publish(
    terms: list[Term],
    profile: "Profile",
    lookup_path: Path,
    post: Callable[[str], None],
    only: set[str] | None = None,
    introduced: dict[str, set[str]] | None = None,
    supersede: bool = False,
) -> dict[str, dict[str, Any]]:
    """Sign and send every term the lookup file does not hold yet, then the index.

    ``supersede`` publishes a new version of each term ``supersedable`` names, and
    then a new index, each superseding the one before.

    ``only`` limits this run to those terms, with their sections and the set. The
    index, which is the release, follows only once every term is published, so a
    later run without ``only`` completes the set.

    ``introduced`` maps the IRIs of this set that the network already introduces
    to the nanopublications that do. One the lookup file does not record stops
    the run: publishing it again would make a second, permanent version.

    Safe to run again after any failure: nothing is published twice. Refuses to
    touch a question set whose published wording or terms have changed.
    """
    with _one_run_at_a_time(lookup_path):
        return _publish(
            terms, profile, lookup_path, post, only, introduced or {}, supersede
        )


def _publish(
    terms: list[Term],
    profile: "Profile",
    lookup_path: Path,
    post: Callable[[str], None],
    only: set[str] | None,
    introduced: dict[str, set[str]],
    supersede: bool = False,
) -> dict[str, dict[str, Any]]:
    selected = with_ancestors(terms, only) if only else {t.key for t in terms}
    lookup = json.loads(lookup_path.read_text()) if lookup_path.exists() else {}
    refuse_to_publish(terms, lookup, introduced, lookup_path.name, supersede)

    from nanopub import Nanopub, NanopubConf, NanopubIndex  # optional group

    conf = NanopubConf(profile=profile, add_pubinfo_generated_time=False)
    orcid = URIRef(profile.agent_id)

    def save() -> None:
        # Replaced in one step, so an interrupted save never leaves half a file.
        draft = lookup_path.with_name(f".{lookup_path.name}.draft")
        with open(draft, "w") as file:
            file.write(json.dumps(lookup, indent=2) + "\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(draft, lookup_path)

    def deliver(key: str) -> None:
        post(lookup[key]["trig"])
        del lookup[key]["pending"]
        save()

    def send(key: str, signed: "Nanopub", **entry: str) -> None:
        # Written down, signed bytes included, before it is sent. If the answer
        # is lost on the way back, the rerun sends these same bytes again (same
        # hash, so the registry holds one nanopublication) instead of signing a
        # second one, which would be a second, undeletable version of the term.
        lookup[key] = {
            **entry,
            "nanopub": signed.source_uri,
            "trig": signed.rdf.serialize(format="trig"),
            "pending": True,
        }
        save()
        deliver(key)

    for key in [key for key, entry in lookup.items() if entry.get("pending")]:
        deliver(key)

    # New versions of the set's own wording; every IRI stays as it is.
    for term in supersedable(terms, lookup) if supersede else []:
        recorded = lookup[term.key]["nanopub"]
        assertion, provenance, pubinfo = build_graphs(term, orcid, profile.name)
        pubinfo.add((TEMP[""], DCTERMS.created, _now()))
        pubinfo.add((TEMP[""], NPX.supersedes, URIRef(recorded)))
        signed = Nanopub(
            conf=conf, assertion=assertion, provenance=provenance, pubinfo=pubinfo
        )
        signed.sign()
        send(
            term.key,
            signed,
            iri=term.iri,
            label=term.label,
            definition=term.definition,
            supersedes=recorded,
        )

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

    members = {lookup[term.key]["nanopub"] for term in terms if term.key in lookup}
    released = lookup.get("index")
    # A superseded term makes the release name an old version: it is released anew.
    outdated = (
        supersede
        and released is not None
        and _index_members(released.get("trig", "")) != members
    )
    if len(members) == len(terms) and (released is None or outdated):
        the_set, day = terms[0], datetime.now(timezone.utc).date().isoformat()
        name = f"{the_set.label} {the_set.version}"
        title = f"{name}, published {day}"
        # ponytail: one index holds up to 1100 nanopublications; a larger set
        # needs nanopub's create_nanopub_index, which splits it.
        index = NanopubIndex(
            conf,
            [lookup[term.key]["nanopub"] for term in terms],
            title=title,
            description=(
                f"The release of the {name}: the nanopublications of the question "
                "set, its sections and its questions."
            ),
            creation_time=str(_now()),
            creators=[profile.agent_id],
            see_also=the_set.iri,
        )
        # The library leaves these out; every other nanopublication here has them.
        index.pubinfo.add((TEMP[""], RDFS.label, Literal(title)))
        index.pubinfo.add((TEMP[""], DCTERMS.creator, orcid))
        index.pubinfo.add((TEMP[""], DCTERMS.license, CC_BY))
        replaces = {"supersedes": released["nanopub"]} if outdated else {}
        if outdated:
            index.pubinfo.add((TEMP[""], NPX.supersedes, URIRef(released["nanopub"])))
        index.sign()
        send("index", index, **replaces)
    return lookup


def _index_members(trig: str) -> set[str]:
    """Return the nanopublications a published index lists."""
    dataset = Dataset(default_union=True)
    dataset.parse(data=trig, format="trig")
    return {str(member) for member in dataset.objects(None, NPX.includesElement)}


def _now() -> Literal:
    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    return Literal(now.replace("+00:00", "Z"), datatype=XSD.dateTime)


def introductions_query(scheme_iri: str) -> str:
    """SPARQL for what valid nanopublications publish of a question set.

    The IRIs they introduce in their own publication info, and as "index" any
    release (an index that names the set). Left out are those retracted or
    superseded with the key that signed them; anyone else's word does not count.
    """
    return (
        "PREFIX np: <http://www.nanopub.org/nschema#> "
        "PREFIX npx: <http://purl.org/nanopub/x/> "
        "PREFIX npa: <http://purl.org/nanopub/admin/> "
        "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> "
        "SELECT ?iri ?np WHERE { "
        "GRAPH ?head { ?np np:hasPublicationInfo ?info } "
        "{ GRAPH ?info { ?np npx:introduces ?iri } "
        f'FILTER(?iri = <{scheme_iri}> || STRSTARTS(STR(?iri), "{scheme_iri}/")) }} '
        "UNION { GRAPH ?info { ?np a npx:NanopubIndex ; "
        f'rdfs:seeAlso <{scheme_iri}> }} BIND("index" AS ?iri) }} '
        "FILTER NOT EXISTS { GRAPH npa:graph { "
        "?newer npx:invalidates ?np ; npa:hasValidSignatureForPublicKeyHash ?key . "
        "?np npa:hasValidSignatureForPublicKeyHash ?key } } }"
    )


def introduced_on_network(scheme_iri: str) -> dict[str, set[str]]:
    """Map what the live network publishes of this question set to its nanopubs."""
    response = requests.get(
        QUERY_SERVICE,
        params={"query": introductions_query(scheme_iri)},
        headers={"Accept": "application/sparql-results+json"},
        timeout=120,
    )
    response.raise_for_status()
    found: dict[str, set[str]] = {}
    for row in response.json()["results"]["bindings"]:
        found.setdefault(row["iri"]["value"], set()).add(row["np"]["value"])
    return found


def _served(server: str, nanopub: str) -> bool:
    """Tell whether the registry serves this nanopublication."""
    try:
        response = requests.get(
            server + nanopub.rsplit("/", 1)[-1],
            headers={"Accept": "application/trig"},
            timeout=30,
        )
    except requests.RequestException:
        return False
    return response.status_code == 200


def _not_served(registry: str, nanopubs: list[str]) -> list[str]:
    """Return those of these nanopublications the registry does not serve (yet).

    Registries copy from each other within seconds to minutes, so a missing one
    is asked for once more after a short wait.
    """
    missing = [nanopub for nanopub in nanopubs if not _served(registry, nanopub)]
    if missing:
        time.sleep(30)
        missing = [nanopub for nanopub in missing if not _served(registry, nanopub)]
    return missing


def _delivered(before: dict[str, dict], after: dict[str, dict]) -> list[str]:
    """Return the nanopublications a run delivered: new or resent, and acknowledged."""
    return [
        entry["nanopub"]
        for key, entry in after.items()
        if (key not in before or before[key].get("pending")) and not entry.get("pending")
    ]


def _nothing_to_do(before: dict[str, dict], terms: list[Term], name: str) -> str:
    """Say why a run has nothing to publish, without suggesting a release it lacks."""
    if "index" in before:
        return f"Nothing to publish: {name} holds the whole release."
    done = len([term for term in terms if term.key in before])
    return (
        f"Nothing to publish among the terms asked for. {done} of {len(terms)} terms "
        f"are recorded in {name}; the release follows once all are."
    )


def _read_lookup(lookup_path: Path) -> dict[str, dict]:
    """Read the record of what was published; never guess when it is unreadable."""
    if not lookup_path.exists():
        return {}
    try:
        lookup = json.loads(lookup_path.read_text())
    except ValueError as error:
        lookup = error
    readable = isinstance(lookup, dict) and all(
        isinstance(entry, dict) for entry in lookup.values()
    )
    if not readable:
        why = f"not valid JSON ({lookup})" if isinstance(lookup, ValueError) else (
            "not a record of entries"
        )
        raise CommandError(
            f"{lookup_path.name} is {why}. Restore it from git; never delete it, or "
            "published terms would be signed again."
        )
    return lookup


def _introduced(network: str, scheme_iri: str) -> dict[str, set[str]]:
    """Ask the live network what it introduces already (the query service has no test)."""
    if network != "live":
        return {}
    try:
        return introduced_on_network(scheme_iri)
    except (requests.RequestException, KeyError, TypeError, ValueError) as error:
        raise CommandError(
            f"Could not ask {QUERY_SERVICE} what is already published ({error}). "
            "Nothing was signed or sent."
        ) from None


def _announcement(
    new: list[str],
    index: bool,
    resend: list[str],
    profile: "Profile",
    server: str,
    replaced: list[str] | None = None,
) -> str:
    """Say what a live run will sign and send, before it asks to go ahead."""
    what = [f"new versions of {', '.join(replaced)}"] if replaced else []
    if new:
        what.append(f"{len(new)} nanopublications")
    if index:
        what.append(f"{'a new' if replaced else 'the'} index (the release)")
    text = f"This signs {' and '.join(what)}" if what else "This signs nothing new"
    if resend:
        text += f" and sends {len(resend)} signed earlier again"
    return f"{text}, as {profile.agent_id}, to {server}.\nThey can never be deleted."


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
        parser.add_argument(
            "--supersede",
            action="store_true",
            help="With --publish: publish new versions of the published wording that "
            "is ours and not a question's (the set's name and description, the "
            "sub-questions' labels) where it changed, and a new release, each "
            "superseding the old one. Question texts never change.",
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
            if not only:  # an empty set would read as "everything" further on
                raise CommandError("--only needs at least one question number.")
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

        lookup_path = question_iris.lookup_path(label, network)
        # On live, sent to one registry and read back from another: the one that
        # answered 201 has stored it by definition. The test network has one.
        server = readback = TEST_NANOPUB_REGISTRY_URL
        if network == "live":
            server, readback = NANOPUB_REGISTRY_URLS[0], NANOPUB_REGISTRY_URLS[1]

        def post(trig: str) -> None:
            response = requests.post(
                server,
                data=trig.encode(),
                headers={"Content-Type": "application/trig"},
                timeout=60,
                allow_redirects=False,  # a redirect would turn the POST into a GET
            )
            if response.status_code != 201:  # a registry's answer once it is stored
                raise requests.HTTPError(
                    f"{response.status_code} {response.reason}: {response.text[:300]}",
                    response=response,
                )

        try:
            # Everything that can refuse runs before the prompt, under the lock.
            with _one_run_at_a_time(lookup_path):
                before = _read_lookup(lookup_path)
                introduced = _introduced(network, terms[0].iri)
                supersede = bool(options["supersede"])
                refuse_to_publish(terms, before, introduced, lookup_path.name, supersede)
                selected = {term.key for term in terms_now}
                resend = [key for key, entry in before.items() if entry.get("pending")]
                new = [t.key for t in terms if t.key in selected and t.key not in before]
                replaced = [t.key for t in supersedable(terms, before) if supersede]
                index = (bool(replaced) and "index" in before) or (
                    "index" not in before
                    and all(t.key in before or t.key in new for t in terms)
                )
                if not (new or resend or index or replaced):
                    self.stdout.write(_nothing_to_do(before, terms, lookup_path.name))
                    return
                if network == "live":
                    self.stdout.write(
                        _announcement(new, index, resend, profile, server, replaced)
                    )
                    if input("Type 'publish live' to go ahead: ") != "publish live":
                        raise CommandError("Nothing was published.")
                lookup = _publish(
                    terms, profile, lookup_path, post, only, introduced, supersede
                )
        except ValueError as error:
            raise CommandError(str(error)) from None
        except requests.RequestException as error:
            # What got its 201 before the stop is read back too.
            recorded = json.loads(lookup_path.read_text()) if lookup_path.exists() else {}
            missing = _not_served(readback, _delivered(before, recorded))
            unserved = (
                f"\nNot served by {readback} yet: {', '.join(missing)}" if missing else ""
            )
            raise CommandError(
                f"Stopped: {error}\nWhat was published is recorded in "
                f"{lookup_path.name}. Run the same command again to continue. If the "
                "registry keeps refusing the same nanopublication, read 'Question "
                f"identifiers' in CLAUDE.md before changing that file.{unserved}"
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
        if missing := _not_served(readback, _delivered(before, lookup)):
            self.stdout.write(
                self.style.WARNING(
                    f"Accepted, but {readback} does not serve these yet; check again "
                    "later: " + ", ".join(missing)
                )
            )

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
