"""Freelancer equipment Issue/Return dates: ISO round-trip, DD-MM-YYYY accepted,
blank/null optional Return Date, create and edit through the real endpoint."""
from datetime import date

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import Account
from freelancer_onboarding.models import Freelancer, FreelancerEquipment


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class FreelancerEquipmentDateTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = Account.objects.create_superuser(username="eq-admin", email="eq-admin@example.com", password="x")
        self.api = APIClient()
        self.api.force_authenticate(self.admin)
        self.freelancer = Freelancer.objects.create(full_name="Test Freelancer", email="fl-eq@example.com")
        self.url = f"/api/freelancer-onboarding/freelancers/{self.freelancer.pk}/equipment/"

    def patch(self, payload, expected=200):
        resp = self.api.patch(self.url, payload, format="json")
        self.assertEqual(resp.status_code, expected, resp.data)
        return resp

    def base(self, **extra):
        return {"ownership": "company_provided", "brand": "Dell", "condition": "", **extra}

    def test_create_with_iso_issue_date_and_blank_return_date(self):
        # Exactly what the form used to send: a native date value plus an empty Return Date.
        resp = self.patch(self.base(issue_date="2026-12-21", return_date=""))
        self.assertEqual(resp.data["issue_date"], "2026-12-21")
        self.assertIsNone(resp.data["return_date"])
        eq = FreelancerEquipment.objects.get(freelancer=self.freelancer)
        self.assertEqual(eq.issue_date, date(2026, 12, 21))
        self.assertIsNone(eq.return_date)

    def test_create_with_null_dates(self):
        resp = self.patch(self.base(issue_date=None, return_date=None))
        self.assertIsNone(resp.data["issue_date"])
        self.assertIsNone(resp.data["return_date"])

    def test_dd_mm_yyyy_is_accepted_and_returned_as_iso(self):
        resp = self.patch(self.base(issue_date="21-12-2026", return_date="31/12/2026"))
        self.assertEqual(resp.data["issue_date"], "2026-12-21")
        self.assertEqual(resp.data["return_date"], "2026-12-31")

    def test_edit_existing_record_and_clear_return_date(self):
        self.patch(self.base(issue_date="2026-12-01", return_date="2026-12-20"))
        resp = self.patch({"issue_date": "2026-12-21", "return_date": ""})
        self.assertEqual(resp.data["issue_date"], "2026-12-21")
        self.assertIsNone(resp.data["return_date"])
        self.assertEqual(FreelancerEquipment.objects.filter(freelancer=self.freelancer).count(), 1)
        get = self.api.get(self.url)
        self.assertEqual(get.data["issue_date"], "2026-12-21")

    def test_invalid_dates_are_still_rejected(self):
        resp = self.patch(self.base(issue_date="2026-13-45"), expected=400)
        self.assertIn("issue_date", resp.data.get("errors", resp.data))
        resp = self.patch(self.base(issue_date="2026-12-21", return_date="2026-12-01"), expected=400)
        self.assertIn("return_date", resp.data.get("errors", resp.data))
