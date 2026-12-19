"""Give questions 9.3 and 4.9 of question set v1 back the wording before 0051.

Migration 0051 (release 3.67.2) completed 9.3 from the paper and capitalised
4.9. That is withdrawn: ToxTemps drafted against v1 keep the questions they
answered, and the paper's wording is to come as a new question set version.
Only text that 0051 left as it wrote it is changed back.
"""

from django.db import migrations

# What 0051 added, copied so this migration stands on its own.
MISSING_93 = (
    " Are there interventions (knock-out, knockdown, chemical inhibitors, specific"
    " pathway triggering) that support the use of the test for certain"
    " toxicological questions and that corroborate expectations to the test"
    " system? Is there a form of mechanistic validation? Do toxicant-altered genes"
    " (or other biomarkers) correspond to changes in mimicked human tissue (after"
    " poisoning or in relevant pathologies)?"
)
OLD_49, NEW_49 = "For primary cells: how are they", "For primary cells: How are they"


def withdraw(apps, schema_editor):
    """Give v1's 9.3 and 4.9 the wording they had before migration 0051."""
    Question = apps.get_model("toxtempass", "Question")
    v1 = Question.objects.filter(
        subsection__section__question_set__label="v1", parent_question__isnull=True
    )
    for question in v1.filter(subsection__title__startswith="9.3 "):
        if question.question_text.endswith(MISSING_93):
            question.question_text = question.question_text[: -len(MISSING_93)]
            question.save(update_fields=["question_text"])
    for question in v1.filter(subsection__title__startswith="4.9 "):
        if NEW_49 in question.question_text:
            question.question_text = question.question_text.replace(NEW_49, OLD_49)
            question.save(update_fields=["question_text"])


class Migration(migrations.Migration):

    dependencies = [
        ("toxtempass", "0051_restore_toxtemp_v1_wording"),
    ]

    operations = [
        migrations.RunPython(withdraw, migrations.RunPython.noop),
    ]
