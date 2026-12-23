from django.apps import AppConfig


class VendorOnboardingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "vendor_onboarding"

    def ready(self):
        from . import checks  # noqa: F401  (registers the invitation-link system checks)
