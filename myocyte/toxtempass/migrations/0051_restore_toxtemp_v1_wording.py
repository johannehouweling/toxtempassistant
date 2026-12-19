"""Give questions 9.3 and 4.9 of question set v1 ToxTemp's own wording.

ToxTemp_v1.json was made in 2024 from the questionnaire in Krebs et al., ALTEX
2019 (Box 1, pp. 685-692). 9.3 lost its last three questions at a page break,
and 4.9 got "how" where the paper has "How". The file is fixed; this gives
databases seeded from the old file the same text. A question whose text was
edited since is left alone.
"""

from django.db import migrations

# The three questions that close 9.3 in the paper (top of p. 692).
MISSING_93 = (
    " Are there interventions (knock-out, knockdown, chemical inhibitors, specific"
    " pathway triggering) that support the use of the test for certain"
    " toxicological questions and that corroborate expectations to the test"
    " system? Is there a form of mechanistic validation? Do toxicant-altered genes"
    " (or other biomarkers) correspond to changes in mimicked human tissue (after"
    " poisoning or in relevant pathologies)?"
)
END_93 = "may need to contain bile canalicular structures, etc.)?"
OLD_49, NEW_49 = "For primary cells: how are they", "For primary cells: How are they"


def restore(apps, schema_editor):
    """Give v1's 9.3 and 4.9 the paper's wording where they still have the old one."""
    Question = apps.get_model("toxtempass", "Question")
    v1 = Question.objects.filter(
        subsection__section__question_set__label="v1", parent_question__isnull=True
    )
    for question in v1.filter(subsection__title__startswith="9.3 "):
        text = question.question_text.rstrip()
        if text.endswith(END_93):
            question.question_text = text + MISSING_93
            question.save(update_fields=["question_text"])
    for question in v1.filter(subsection__title__startswith="4.9 "):
        if OLD_49 in question.question_text:
            question.question_text = question.question_text.replace(OLD_49, NEW_49)
            question.save(update_fields=["question_text"])


class Migration(migrations.Migration):

    dependencies = [
        ("toxtempass", "0050_assay_history"),
    ]

    operations = [
        migrations.RunPython(restore, migrations.RunPython.noop),
    ]
