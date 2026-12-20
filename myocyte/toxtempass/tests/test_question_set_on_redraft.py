"""A ToxTemp keeps the question set its answers belong to."""

from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from toxtempass import utilities
from toxtempass.models import Answer, Question, QuestionSet, Section, Subsection
from toxtempass.tests.fixtures.factories import (
    AssayFactory,
    InvestigationFactory,
    PersonFactory,
    StudyFactory,
)

pytestmark = pytest.mark.django_db


def _toxtemp(user, has_set, answered):
    sets = {
        name: QuestionSet.objects.create(label=name, created_by=user)
        for name in ("earlier", "current")
    }
    QuestionSet.objects.filter(pk=sets["earlier"].pk).update(is_visible=False)
    assay = AssayFactory(
        study=StudyFactory(investigation=InvestigationFactory(owner=user)),
        question_set=sets["earlier"] if has_set else None,
    )
    if answered:
        section = Section.objects.create(question_set=sets["earlier"], title="1. A")
        subsection = Subsection.objects.create(section=section, title="1.1 B")
        question = Question.objects.create(subsection=subsection, question_text="Q?")
        Answer.objects.create(assay=assay, question=question, answer_text="kept")
    return assay, sets


@pytest.mark.parametrize(
    ("has_set", "answered", "expected"),
    [
        (True, True, "earlier"),
        (True, False, "earlier"),
        (False, True, "earlier"),  # an old ToxTemp without a set
        (False, False, "current"),
    ],
)
def test_drafting_again_keeps_the_question_set(client, has_set, answered, expected):
    user = PersonFactory()
    utilities.update_prefs_atomic(
        user, lambda prefs: prefs.update(beta_admitted=True) or True
    )
    assay, sets = _toxtemp(user, has_set, answered)
    client.force_login(user)

    with patch("toxtempass.views.async_task"):
        client.post(
            reverse("add_new"),
            {
                "question_set": sets["current"].pk,
                "investigation": assay.study.investigation.pk,
                "study": assay.study.pk,
                "assay": assay.pk,
                "overwrite": "on",
            },
        )

    assay.refresh_from_db()
    assert assay.question_set == sets[expected]


def test_the_admin_cannot_move_answers_out_of_sight():
    assay, sets = _toxtemp(PersonFactory(), has_set=True, answered=True)
    assay.question_set = sets["current"]

    with pytest.raises(ValidationError, match="answers in another question set"):
        assay.full_clean()
