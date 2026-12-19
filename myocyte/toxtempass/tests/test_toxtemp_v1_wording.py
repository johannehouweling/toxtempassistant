"""Questions 9.3 and 4.9 carry ToxTemp's own wording, also in older databases."""

import importlib

from django.apps import apps

from toxtempass.models import Question
from toxtempass.tests.fixtures.factories import PersonFactory
from toxtempass.views import create_questionset_from_json

migration = importlib.import_module(
    "toxtempass.migrations.0051_restore_toxtemp_v1_wording"
)


def _text(number):
    return Question.objects.get(
        subsection__title__startswith=f"{number} ",
        subsection__section__question_set__label="v1",
        parent_question=None,
    ).question_text


def _set_text(number, text):
    Question.objects.filter(
        subsection__title__startswith=f"{number} ", parent_question=None
    ).update(question_text=text)


def test_a_database_seeded_from_the_old_file_gets_the_papers_wording_once(db):
    create_questionset_from_json("v1", PersonFactory())
    fixed = {number: _text(number) for number in ("9.3", "4.9", "3.7")}
    # The file holds exactly what the migration adds to an older database.
    assert fixed["9.3"].endswith(migration.MISSING_93)
    old_93 = fixed["9.3"].removesuffix(migration.MISSING_93)
    assert old_93.endswith(migration.END_93)
    assert migration.NEW_49 in fixed["4.9"]
    assert migration.OLD_49 in fixed["3.7"]  # the paper writes "how" in 3.7

    _set_text("9.3", old_93)  # as seeded in 2024
    _set_text("4.9", fixed["4.9"].replace(migration.NEW_49, migration.OLD_49))

    for _ in range(2):  # a second run changes nothing
        migration.restore(apps, None)
    assert {number: _text(number) for number in fixed} == fixed
