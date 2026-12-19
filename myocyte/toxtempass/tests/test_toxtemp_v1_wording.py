"""Questions 9.3 and 4.9 of v1 keep the wording ToxTemps were drafted with.

Release 3.67.2 completed them from the paper (migration 0051); 0052 takes
that back until the paper's wording comes as a new question set version.
"""

import importlib

from django.apps import apps

from toxtempass.models import Question
from toxtempass.tests.fixtures.factories import PersonFactory
from toxtempass.views import create_questionset_from_json

completed = importlib.import_module(
    "toxtempass.migrations.0051_restore_toxtemp_v1_wording"
)
withdrawn = importlib.import_module(
    "toxtempass.migrations.0052_withdraw_toxtemp_v1_wording"
)


def _text(number):
    return Question.objects.get(
        subsection__title__startswith=f"{number} ",
        subsection__section__question_set__label="v1",
        parent_question=None,
    ).question_text


def test_a_database_given_the_papers_wording_gets_v1s_wording_back(db):
    create_questionset_from_json("v1", PersonFactory())
    earlier = {number: _text(number) for number in ("9.3", "4.9", "3.7")}
    # The file has v1's wording, without what 0051 added.
    assert not earlier["9.3"].endswith(withdrawn.MISSING_93)
    assert withdrawn.OLD_49 in earlier["4.9"]
    assert withdrawn.MISSING_93 == completed.MISSING_93

    completed.restore(apps, None)  # what production got with release 3.67.2
    assert _text("9.3").endswith(withdrawn.MISSING_93)
    assert withdrawn.NEW_49 in _text("4.9")

    for _ in range(2):  # a second run changes nothing
        withdrawn.withdraw(apps, None)
    assert {number: _text(number) for number in earlier} == earlier
