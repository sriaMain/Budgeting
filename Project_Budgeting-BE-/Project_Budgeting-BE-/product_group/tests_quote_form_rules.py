"""Quotation form rules: End Date must be in the future, Quote Name has no length limit."""
from datetime import timedelta

from django.utils import timezone

from finances.tests import WorkflowTestCase, make_quote, make_service
from product_group.models import Quote

FUTURE_MESSAGE = "End date must be a future date (tomorrow or later)."


class _QuoteApiTestCase(WorkflowTestCase):
    def payload(self, **extra):
        today = timezone.localdate()
        return {
            "quote_name": "Website",
            "date_of_issue": str(today),
            "due_date": str(today + timedelta(days=30)),
            "client": self.client_company.pk,
            "items": [{"product_service": make_service().pk, "quantity": 2, "unit": "hours", "price_per_unit": "50.00"}],
            **extra,
        }

    def create(self, **extra):
        return self.api.post("/api/quotes/", self.payload(**extra), format="json")


class QuoteEndDateTests(_QuoteApiTestCase):
    def test_tomorrow_and_later_accepted(self):
        today = timezone.localdate()
        for due in (today + timedelta(days=1), today + timedelta(days=400)):
            with self.subTest(due=due):
                self.assertEqual(self.create(due_date=str(due)).status_code, 201)

    def test_today_rejected(self):
        resp = self.create(due_date=str(timezone.localdate()))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.data["due_date"], [FUTURE_MESSAGE])

    def test_past_rejected(self):
        resp = self.create(due_date=str(timezone.localdate() - timedelta(days=5)))
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.data["due_date"], [FUTURE_MESSAGE])
        self.assertFalse(Quote.objects.exists())

    def test_edit_with_unchanged_past_end_date_still_saves(self):
        past = timezone.localdate() - timedelta(days=10)
        quote = make_quote(self.client_company, date_of_issue=past - timedelta(days=30), due_date=past)
        resp = self.api.put(f"/api/quotes/{quote.pk}/",
                            {"quote_name": "Renamed", "due_date": str(past)}, format="json")
        self.assertEqual(resp.status_code, 200, resp.content)
        quote.refresh_from_db()
        self.assertEqual(quote.quote_name, "Renamed")

    def test_edit_changing_end_date_to_past_rejected(self):
        quote = make_quote(self.client_company)
        resp = self.api.put(f"/api/quotes/{quote.pk}/",
                            {"due_date": str(timezone.localdate() - timedelta(days=1))}, format="json")
        self.assertEqual(resp.status_code, 400)
        # Edits go through the project's exception handler: {"error": ..., "errors": {field: [...]}}
        self.assertEqual(resp.data["errors"]["due_date"], [FUTURE_MESSAGE])
        self.assertEqual(resp.data["error"], FUTURE_MESSAGE)

    def test_edit_changing_end_date_to_future_accepted(self):
        quote = make_quote(self.client_company)
        new_due = timezone.localdate() + timedelta(days=90)
        resp = self.api.put(f"/api/quotes/{quote.pk}/", {"due_date": str(new_due)}, format="json")
        self.assertEqual(resp.status_code, 200, resp.content)
        quote.refresh_from_db()
        self.assertEqual(quote.due_date, new_due)


class QuoteNameLengthTests(_QuoteApiTestCase):
    def test_long_name_saved_and_returned_in_full(self):
        # ~530 chars, was capped at 100. (The API trims surrounding spaces, as before.)
        name = ("Enterprise Resource Planning Implementation " * 12).strip()
        resp = self.create(quote_name=name)
        self.assertEqual(resp.status_code, 201, resp.content)
        quote = Quote.objects.get()
        self.assertEqual(quote.quote_name, name)
        detail = self.api.get(f"/api/quotes/{quote.pk}/")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.data["quote_name"], name)

    def test_blank_name_still_required(self):
        self.assertEqual(self.create(quote_name="").status_code, 400)
