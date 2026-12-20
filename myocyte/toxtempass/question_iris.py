"""Persistent identifiers of the questions ToxTempAssistant uses.

Every section and question of a published question set has an IRI made of the
question set's version and the number ToxTemp gives it, for example
``https://w3id.org/toxtempassistant/questions/v1/5.2``. A published question set
never changes, so within it the number is a stable identifier; a change makes a
new version, with new IRIs.

``manage.py publish_question_nanopubs`` publishes them and records what it
published in ``nanopubs_ToxTemp_<label>.live.json``. This module reads that file
to tell the export which IRIs exist and in what wording they were published.
"""

import json
import logging
import re
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from string import ascii_lowercase

from django.conf import settings

from toxtempass.models import Question, Section

logger = logging.getLogger(__name__)

# w3id.org/toxtempassistant/ redirects these to Nanodash (see CLAUDE.md).
NAMESPACE = "https://w3id.org/toxtempassistant/questions/"

SECTION = re.compile(r"(\d+)\.\s+(\S.*)")  # "5. Test method exposure scheme ..."
QUESTION = re.compile(r"(\d+\.\d+)\s+\S.*")  # "5.2 Endpoint(s) of the test method"


def iri(label: str, key: str | None = None) -> str:
    """Return the IRI of a question set, or of one of its sections or questions."""
    return f"{NAMESPACE}{label}/{key}" if key else f"{NAMESPACE}{label}"


def subquestion_key(question_key: str, position: int) -> str:
    """Return a sub-question's key: ToxTemp numbers none, so its position does."""
    return f"{question_key}{ascii_lowercase[position]}"


def lookup_path(label: str, network: str) -> Path:
    """Return where the publish command records a question set's nanopublications."""
    return settings.BASE_DIR / f"nanopubs_ToxTemp_{label}.{network}.json"


@lru_cache(maxsize=16)
def release(label: str | None) -> dict | None:
    """Return what the live network holds for this question set, or None.

    Also None while a publishing run is unfinished: IRIs are only given out once
    every term and the index are on the network. Callers must not change it.
    """
    if not label:
        return None
    try:
        lookup = json.loads(lookup_path(label, "live").read_text())
    except FileNotFoundError:
        return None
    if "index" not in lookup or any("pending" in e for e in lookup.values()):
        return None
    return lookup


def iris_by_pk(
    published: dict | None, sections: Iterable[Section]
) -> tuple[dict[int, str | None], dict[int, str | None]]:
    """Return the IRIs of these sections and of their questions, by primary key.

    A section or question gets its IRI only while its wording here is the wording
    that was published, so an answer never points at a question it did not answer.
    """
    section_iris: dict[int, str | None] = {}
    question_iris: dict[int, str | None] = {}
    for section in sections:
        found = SECTION.fullmatch(section.title.strip())
        section_iris[section.pk] = _if_same(
            published, found and found.group(1), label=section.title
        )
        for subsection in section.subsections.all():
            questions = list(subsection.questions.all())
            question_iris |= _question_iris(published, subsection.title, questions)
    return section_iris, question_iris


def _question_iris(
    published: dict | None, title: str, questions: list[Question]
) -> dict[int, str | None]:
    """IRIs of a subsection's question and its sub-questions (in creation order)."""
    iris: dict[int, str | None] = dict.fromkeys(q.pk for q in questions)
    found = QUESTION.fullmatch(title.strip())
    if not published or not found:
        return iris
    key = found.group(1)
    subquestions = sorted(
        (q for q in questions if q.parent_question_id is not None), key=lambda q: q.pk
    )
    for q in questions:
        if q.parent_question_id is None:
            iris[q.pk] = _if_same(published, key, label=title, definition=q.question_text)
    for position, q in enumerate(subquestions[: len(ascii_lowercase)]):
        iris[q.pk] = _if_same(
            published, subquestion_key(key, position), definition=q.question_text
        )
    return iris


def _if_same(published: dict | None, key: str | None, **wording: str) -> str | None:
    """Return the IRI of ``key`` if its wording here is still the published one."""
    entry = (published or {}).get(key) if key else None
    if entry is None:
        return None
    if all(entry.get(field) == text.strip() for field, text in wording.items()):
        return entry["iri"]
    logger.warning(
        "%s: worded differently than published, so it gets no IRI.", entry["iri"]
    )
    return None
