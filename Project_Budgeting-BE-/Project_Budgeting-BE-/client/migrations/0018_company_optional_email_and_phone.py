"""
Only a client's legal name is mandatory: email and phone become optional.

Both were `unique=True`, so two clients with a blank email (or phone) would collide. The
field-level uniqueness is replaced by conditional unique constraints that apply only when a value
is entered - existing data keeps the same guarantee, blanks may repeat.
"""
import phonenumber_field.modelfields
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("client", "0017_client_bank_unmasked_permission"),
    ]

    operations = [
        migrations.AlterField(
            model_name="company",
            name="email",
            field=models.EmailField(blank=True, max_length=254),
        ),
        migrations.AlterField(
            model_name="company",
            name="mobile_number",
            field=phonenumber_field.modelfields.PhoneNumberField(
                blank=True,
                help_text="Enter mobile number with country code (e.g. +919876543210)",
                max_length=128,
                region=None,
            ),
        ),
        migrations.AddConstraint(
            model_name="company",
            constraint=models.UniqueConstraint(
                condition=models.Q(("email", ""), _negated=True),
                fields=("email",),
                name="client_company_email_unique_when_set",
            ),
        ),
        migrations.AddConstraint(
            model_name="company",
            constraint=models.UniqueConstraint(
                condition=models.Q(("mobile_number", ""), _negated=True),
                fields=("mobile_number",),
                name="client_company_mobile_unique_when_set",
            ),
        ),
    ]
