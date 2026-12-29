"""Carry forward email evidence, never infer a social login from an identifier."""

from django.db import migrations, models


def backfill(apps, schema_editor):
    db = schema_editor.connection.alias
    people = apps.get_model("toxtempass", "Person").objects.using(db)
    addresses = apps.get_model("account", "EmailAddress").objects.using(db)
    seen = set()
    for person in people.exclude(email="").iterator():
        email = person.email.strip().lower()
        if not email or email in seen:
            raise ValueError(f"Resolve ambiguous email for Person {person.pk} before upgrading")
        seen.add(email)
        if person.orcid_id:
            people.filter(pk=person.pk).update(legacy_orcid_pending=person.orcid_id)
        addresses.update_or_create(
            user_id=person.pk, primary=True,
            defaults={"email": email, "verified": person.email_confirmed_at is not None},
        )


class Migration(migrations.Migration):
    dependencies = [
        ("toxtempass", "0056_mcp_sync_batches"),
        ("account", "0009_emailaddress_unique_primary_email"),
    ]
    operations = [
        migrations.AddField(
            model_name="person",
            name="legacy_orcid_pending",
            field=models.CharField(max_length=19, blank=True, default="", editable=False),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]