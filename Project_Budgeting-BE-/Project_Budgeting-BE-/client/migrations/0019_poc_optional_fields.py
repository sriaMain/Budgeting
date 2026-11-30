"""
Point of contact: only the first name is mandatory (enforced by the serializer).

Designation, email and phone become optional. The phone was `unique=True`, so two contacts without
a phone would collide; that is replaced by a unique constraint that applies only when a number is
entered.
"""
import phonenumber_field.modelfields
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("client", "0018_company_optional_email_and_phone"),
    ]

    operations = [
        migrations.AlterField(
            model_name="poc",
            name="designation",
            field=models.CharField(blank=True, max_length=100),
        ),
        migrations.AlterField(
            model_name="poc",
            name="poc_email",
            field=models.EmailField(blank=True, max_length=254),
        ),
        migrations.AlterField(
            model_name="poc",
            name="poc_mobile",
            field=phonenumber_field.modelfields.PhoneNumberField(
                blank=True,
                help_text="Enter mobile number with country code (e.g. +919876543210)",
                max_length=128,
                region=None,
            ),
        ),
        migrations.AddConstraint(
            model_name="poc",
            constraint=models.UniqueConstraint(
                condition=models.Q(("poc_mobile", ""), _negated=True),
                fields=("poc_mobile",),
                name="client_poc_mobile_unique_when_set",
            ),
        ),
    ]
