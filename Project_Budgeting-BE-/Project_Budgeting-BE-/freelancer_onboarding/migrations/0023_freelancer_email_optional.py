from django.db import migrations, models


class Migration(migrations.Migration):
    """Freelancer email becomes optional (only the first name is mandatory).

    `blank` is a validation-only option, so this changes no database column."""

    dependencies = [
        ("freelancer_onboarding", "0022_kyc_review_permissions"),
    ]

    operations = [
        migrations.AlterField(
            model_name="freelancer",
            name="email",
            field=models.EmailField(blank=True, max_length=254),
        ),
    ]
