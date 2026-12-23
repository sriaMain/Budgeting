"""Draft quotations: save incomplete, edit without duplicates, delete, submit to Opportunity,
kept out of the pipeline and private to their creator (admins see all)."""
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Account
from finances.tests import WorkflowTestCase, make_quote, make_service
from product_group.models import Quote


class DraftTestCase(WorkflowTestCase):
    def full_payload(self, **extra):
        today = timezone.localdate()
        return {
            "quote_name": "Website",
            "date_of_issue": str(today),
            "due_date": str(today + timedelta(days=30)),
            "client": self.client_company.pk,
            "items": [{"product_service": make_service().pk, "quantity": 2, "unit": "hours", "price_per_unit": "50.00"}],
            **extra,
        }

    def save_draft(self, payload):
        return self.api.post("/api/quotes/", {**payload, "status": "Draft"}, format="json")

    def other_user_client(self):
        other = Account.objects.create_user(username="other", email="other@example.com", password="x")
        api = APIClient()
        api.force_authenticate(other)
        return api


class SaveDraftTests(DraftTestCase):
    def test_full_draft_saved_as_draft(self):
        resp = self.save_draft(self.full_payload())
        self.assertEqual(resp.status_code, 201, resp.content)
        quote = Quote.objects.get()
        self.assertEqual(quote.status, "Draft")
        self.assertEqual(quote.items.count(), 1)
        self.assertEqual(quote.total_amount, Decimal("100.00"))

    def test_incomplete_draft_saved(self):
        resp = self.save_draft({"quote_name": "", "date_of_issue": None, "due_date": None, "client": None, "items": []})
        self.assertEqual(resp.status_code, 201, resp.content)
        quote = Quote.objects.get()
        self.assertEqual((quote.status, quote.quote_name, quote.client, quote.due_date), ("Draft", "", None, None))

    def test_draft_with_only_a_name(self):
        self.assertEqual(self.save_draft({"quote_name": "Idea"}).status_code, 201)

    def test_draft_still_rejects_invalid_values(self):
        past = str(timezone.localdate() - timedelta(days=1))
        self.assertEqual(self.save_draft({"due_date": past}).status_code, 400)
        bad_line = {"items": [{"product_service": make_service().pk, "quantity": 1, "price_per_unit": "-5"}]}
        self.assertEqual(self.save_draft(bad_line).status_code, 400)
        self.assertFalse(Quote.objects.exists())

    def test_save_quotation_unchanged(self):
        resp = self.api.post("/api/quotes/", self.full_payload(), format="json")
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(Quote.objects.get().status, "Confirmed")
        missing = self.api.post("/api/quotes/", {**self.full_payload(), "client": None, "items": []}, format="json")
        self.assertEqual(missing.status_code, 400)
        self.assertIn("client", missing.data)

    def test_unknown_status_on_create_still_confirmed(self):
        self.api.post("/api/quotes/", self.full_payload(status="Scoping"), format="json")
        self.assertEqual(Quote.objects.get().status, "Confirmed")


class EditDraftTests(DraftTestCase):
    def setUp(self):
        super().setUp()
        self.draft = Quote.objects.get(pk=self.save_draft({"quote_name": "First"}).data["quote_no"])

    def test_edit_updates_same_record(self):
        payload = self.full_payload(quote_name="Second")
        for _ in range(2):  # saving twice must not create a second quote
            resp = self.api.put(f"/api/quotes/{self.draft.pk}/", payload, format="json")
            self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(Quote.objects.count(), 1)
        self.draft.refresh_from_db()
        self.assertEqual((self.draft.status, self.draft.quote_name, self.draft.items.count()), ("Draft", "Second", 1))

    def test_edit_can_remove_every_line(self):
        self.api.put(f"/api/quotes/{self.draft.pk}/", self.full_payload(), format="json")
        resp = self.api.put(f"/api/quotes/{self.draft.pk}/", {"items": []}, format="json")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(self.draft.items.count(), 0)

    def test_reopen_shows_draft(self):
        resp = self.api.get(f"/api/quotes/{self.draft.pk}/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["status"], "Draft")

    def test_cannot_jump_to_another_stage(self):
        resp = self.api.put(f"/api/quotes/{self.draft.pk}/", {"status": "Confirmed"}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_pipeline_quote_cannot_become_draft(self):
        quote = make_quote(self.client_company)
        resp = self.api.put(f"/api/quotes/{quote.pk}/", {"status": "Draft"}, format="json")
        self.assertEqual(resp.status_code, 400)
        quote.refresh_from_db()
        self.assertEqual(quote.status, "Confirmed")


class SubmitDraftTests(DraftTestCase):
    def test_submit_complete_draft_moves_to_opportunity(self):
        draft_no = self.save_draft(self.full_payload()).data["quote_no"]
        resp = self.api.post(f"/api/quotes/{draft_no}/submit/")
        self.assertEqual(resp.status_code, 200, resp.content)
        quote = Quote.objects.get(pk=draft_no)
        self.assertEqual(quote.status, "Oppurtunity")
        self.assertEqual((quote.quote_name, quote.items.count(), quote.total_amount), ("Website", 1, Decimal("100.00")))
        self.assertEqual(Quote.objects.count(), 1)

    def test_submit_incomplete_draft_lists_missing_fields(self):
        draft_no = self.save_draft({"quote_name": "Half done"}).data["quote_no"]
        resp = self.api.post(f"/api/quotes/{draft_no}/submit/")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(set(resp.data["errors"]), {"date_of_issue", "due_date", "client", "items"})
        self.assertEqual(Quote.objects.get(pk=draft_no).status, "Draft")

    def test_submit_rechecks_end_date_that_has_passed(self):
        draft_no = self.save_draft(self.full_payload()).data["quote_no"]
        Quote.objects.filter(pk=draft_no).update(due_date=timezone.localdate())
        resp = self.api.post(f"/api/quotes/{draft_no}/submit/")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("due_date", resp.data["errors"])

    def test_submit_from_form_with_status(self):
        draft_no = self.save_draft({"quote_name": "x"}).data["quote_no"]
        resp = self.api.put(f"/api/quotes/{draft_no}/", self.full_payload(status="Oppurtunity"), format="json")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(Quote.objects.get(pk=draft_no).status, "Oppurtunity")

    def test_submit_non_draft_rejected(self):
        quote = make_quote(self.client_company)
        self.assertEqual(self.api.post(f"/api/quotes/{quote.pk}/submit/").status_code, 400)


class DeleteDraftTests(DraftTestCase):
    def test_delete_draft(self):
        draft_no = self.save_draft(self.full_payload()).data["quote_no"]
        self.assertEqual(self.api.delete(f"/api/quotes/{draft_no}/").status_code, 204)
        self.assertFalse(Quote.objects.exists())

    def test_pipeline_quote_cannot_be_deleted(self):
        quote = make_quote(self.client_company)
        self.assertEqual(self.api.delete(f"/api/quotes/{quote.pk}/").status_code, 400)
        self.assertTrue(Quote.objects.filter(pk=quote.pk).exists())


class DraftPrivacyTests(DraftTestCase):
    def test_other_users_cannot_see_or_change_my_draft(self):
        draft_no = self.save_draft(self.full_payload()).data["quote_no"]
        other = self.other_user_client()
        self.assertEqual(other.get(f"/api/quotes/{draft_no}/").status_code, 404)
        self.assertEqual(other.put(f"/api/quotes/{draft_no}/", {"quote_name": "x"}, format="json").status_code, 404)
        self.assertEqual(other.delete(f"/api/quotes/{draft_no}/").status_code, 404)
        self.assertEqual(other.post(f"/api/quotes/{draft_no}/submit/").status_code, 404)
        self.assertEqual(other.get("/api/quotes/drafts/").data, [])
        self.assertEqual(other.get(f"/api/quotes/{draft_no}/pdf/").status_code, 404)

    def test_admin_sees_every_draft(self):
        other = self.other_user_client()
        other.post("/api/quotes/", {"quote_name": "Theirs", "status": "Draft"}, format="json")
        names = [d["quote_name"] for d in self.api.get("/api/quotes/drafts/").data]  # self.user holds Admin
        self.assertEqual(names, ["Theirs"])


class PipelineExclusionTests(DraftTestCase):
    def test_drafts_not_in_pipeline_stats_or_stages(self):
        make_quote(self.client_company)  # Confirmed, 1000.00
        self.save_draft(self.full_payload())
        self.save_draft({"quote_name": "Bare"})
        data = self.api.get("/api/pipeline-data/").data
        self.assertEqual(data["stats"]["total_quotes"], 1)
        self.assertEqual(data["stats"]["revenue"], 1000.0)
        self.assertEqual(sum(stage["count"] for stage in data["stages"]), 1)
        self.assertNotIn("Draft", [stage["title"] for stage in data["stages"]])
        self.assertEqual(data["draft_count"], 2)

    def test_drafts_list_and_quote_list(self):
        make_quote(self.client_company)
        self.save_draft({"quote_name": "Bare"})
        drafts = self.api.get("/api/quotes/drafts/").data
        self.assertEqual([d["quote_name"] for d in drafts], ["Bare"])
        self.assertTrue(all(q["status"] != "Draft" for q in self.api.get("/api/quotes/").data))

    def test_draft_not_a_status_choice(self):
        values = [c["value"] for c in self.api.get("/api/quote-status-choices/").data]
        self.assertNotIn("Draft", values)
        self.assertIn("Oppurtunity", values)

    def test_draft_cannot_be_emailed(self):
        draft_no = self.save_draft(self.full_payload()).data["quote_no"]
        self.assertEqual(self.api.post(f"/api/quotes/{draft_no}/send/", {}, format="json").status_code, 400)


class EditFormSubmitTests(DraftTestCase):
    """Pipeline > Drafts offers View / Edit / Delete; a draft is submitted from the edit form,
    which saves the form and moves the draft to Opportunity in one PUT (status Oppurtunity)."""

    def test_edit_opens_with_saved_data(self):
        draft_no = self.save_draft(self.full_payload(quote_name="Keep me")).data["quote_no"]
        data = self.api.get(f"/api/quotes/{draft_no}/").data
        self.assertEqual((data["status"], data["quote_name"]), ("Draft", "Keep me"))
        self.assertEqual(len(data["items"]), 1)

    def test_incomplete_form_submit_is_rejected_and_draft_kept(self):
        draft_no = self.save_draft({"quote_name": "Half done"}).data["quote_no"]
        resp = self.api.put(f"/api/quotes/{draft_no}/", {"quote_name": "Half done", "status": "Oppurtunity"},
                            format="json")
        self.assertEqual(resp.status_code, 400, resp.content)
        quote = Quote.objects.get(pk=draft_no)
        self.assertEqual((quote.status, quote.quote_name), ("Draft", "Half done"))
        self.assertEqual([d["quote_no"] for d in self.api.get("/api/quotes/drafts/").data], [draft_no])

    def test_submitted_draft_leaves_drafts_and_joins_pipeline_once(self):
        draft_no = self.save_draft({"quote_name": "x"}).data["quote_no"]
        payload = self.full_payload(quote_name="Finished", status="Oppurtunity")
        first = self.api.put(f"/api/quotes/{draft_no}/", payload, format="json")
        self.assertEqual(first.status_code, 200, first.content)
        # A repeated click sends the same request again: no second quote, no status change.
        again = self.api.put(f"/api/quotes/{draft_no}/", payload, format="json")
        self.assertIn(again.status_code, (200, 400))
        self.assertEqual(Quote.objects.count(), 1)
        quote = Quote.objects.get(pk=draft_no)
        self.assertEqual((quote.status, quote.quote_name, quote.items.count()), ("Oppurtunity", "Finished", 1))
        self.assertEqual(self.api.get("/api/quotes/drafts/").data, [])
        pipeline = self.api.get("/api/pipeline-data/").data
        self.assertEqual(pipeline["draft_count"], 0)
        self.assertEqual(sum(stage["count"] for stage in pipeline["stages"]), 1)
