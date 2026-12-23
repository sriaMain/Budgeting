"""
Adds the web business types that the seeded list (0020) didn't have, so searching "web" in the
onboarding Tags section finds them. Only missing names are added (case-insensitive); existing
tags are left untouched. Reverse is a no-op: the tags may already be assigned to clients.
"""
from django.db import migrations

WEB_TAGS = ("Web Design", "Web Development")


def add_tags(apps, schema_editor):
    CompanyTag = apps.get_model("client", "CompanyTag")
    existing = {name.strip().lower() for name in CompanyTag.objects.values_list("name", flat=True)}
    CompanyTag.objects.bulk_create(CompanyTag(name=name) for name in WEB_TAGS if name.lower() not in existing)


class Migration(migrations.Migration):

    dependencies = [
        ("client", "0021_completed_onboarding_steps"),
    ]

    operations = [
        migrations.RunPython(add_tags, migrations.RunPython.noop),
    ]
