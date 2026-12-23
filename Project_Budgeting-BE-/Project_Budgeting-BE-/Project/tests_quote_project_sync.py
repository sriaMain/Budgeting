"""Quotation -> Project amount sync, and the Edit Project form's Client / POC / Status."""
from decimal import Decimal

from client.models import POC
from finances.tests import WorkflowTestCase, make_client, make_quote, make_service
from product_group.models import Quote, QuoteItem
from Project.models import Project


def make_poc(company, first_name):
    return POC.objects.create(company=company, first_name=first_name, last_name="Contact")


class _ProjectFromQuoteTestCase(WorkflowTestCase):
    def setUp(self):
        super().setUp()
        self.service = make_service()
        # 10 x 100 = 1000.00, no tax / discount
        self.quote = make_quote(self.client_company)

    def create_project(self, quote=None, **extra):
        quote = quote or self.quote
        payload = {
            "project_name": "Website build",
            "project_type": "external",
            "engagement_type": "fixed",
            # What CreateProjectModal sends: the quote's pre-tax amount (sub_total - discount).
            "contract_value": str(quote.pre_tax_amount),
            "created_from_quotation": quote.pk,
            "budget": {"use_quoted_amounts": True},
            **extra,
        }
        resp = self.api.post("/api/projects/", payload, format="json")
        self.assertEqual(resp.status_code, 201, resp.data)
        return Project.objects.get(created_from_quotation=quote)

    def edit_quote(self, quantity, price, tax="0", discount="0", quote=None):
        """PUT the quote the way the Edit Quotation page does (items replaced, totals re-calculated)."""
        quote = quote or self.quote
        payload = {
            "quote_name": quote.quote_name,
            "date_of_issue": str(quote.date_of_issue),
            "due_date": str(quote.due_date),
            "client": quote.client_id,
            "tax_percentage": tax,
            "discount_percentage": discount,
            "items": [{"product_service": self.service.pk, "quantity": quantity, "unit": "hours",
                       "price_per_unit": price}],
        }
        resp = self.api.put(f"/api/quotes/{quote.pk}/", payload, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        return resp

    def project_detail(self, project):
        resp = self.api.get(f"/api/projects/{project.pk}/")
        self.assertEqual(resp.status_code, 200)
        return resp.data


class QuoteProjectAmountSyncTests(_ProjectFromQuoteTestCase):
    def test_new_project_shows_quote_amount(self):
        project = self.create_project()
        data = self.project_detail(project)
        self.assertEqual(Decimal(data["contract_value"]), Decimal("1000.00"))
        self.assertEqual(Decimal(data["budget"]["quoted_amount"]), Decimal("1000.00"))

    def test_quantity_and_price_edit_updates_project(self):
        project = self.create_project()
        self.edit_quote(quantity=20, price="150.00")  # 3000.00
        data = self.project_detail(project)
        self.assertEqual(Decimal(data["contract_value"]), Decimal("3000.00"))
        self.assertEqual(Decimal(data["budget"]["quoted_amount"]), Decimal("3000.00"))
        self.assertEqual(Decimal(data["budget"]["total_budget"]), Decimal("3000.00"))

    def test_discount_and_tax_use_quote_calculation(self):
        project = self.create_project()
        self.edit_quote(quantity=10, price="200.00", tax="18", discount="10")
        self.quote.refresh_from_db()
        # Quote.calculate_totals: sub 2000, discount 200, tax 18% of 1800 = 324, total 2124.
        self.assertEqual(self.quote.sub_total, Decimal("2000.00"))
        self.assertEqual(self.quote.discount_amount, Decimal("200.00"))
        self.assertEqual(self.quote.total_amount, Decimal("2124.00"))
        data = self.project_detail(project)
        # Contract Value is pre-tax (sub_total - discount); the budget mirrors the full total.
        self.assertEqual(Decimal(data["contract_value"]), Decimal("1800.00"))
        self.assertEqual(Decimal(data["budget"]["quoted_amount"]), Decimal("2124.00"))
        self.assertEqual(Decimal(data["budget"]["total_budget"]), Decimal("2124.00"))

    def test_repeated_edits_keep_latest_without_duplicates(self):
        project = self.create_project()
        for qty, price, expected in ((5, "100.00", "500.00"), (12, "100.00", "1200.00"), (7, "300.00", "2100.00")):
            self.edit_quote(quantity=qty, price=price)
            self.assertEqual(Decimal(self.project_detail(project)["contract_value"]), Decimal(expected))
        self.assertEqual(Quote.objects.count(), 1)
        self.assertEqual(Project.objects.count(), 1)
        self.assertEqual(QuoteItem.objects.filter(quote=self.quote).count(), 1)

    def test_project_percentage_is_reapplied(self):
        project = self.create_project(project_percentage="20")
        self.assertEqual((project.project_amount, project.remaining_amount), (Decimal("200.00"), Decimal("800.00")))
        self.edit_quote(quantity=20, price="100.00")  # 2000.00
        project.refresh_from_db()
        self.assertEqual(project.contract_value, Decimal("2000.00"))
        self.assertEqual(project.project_percentage, Decimal("20.00"))
        self.assertEqual((project.project_amount, project.remaining_amount), (Decimal("400.00"), Decimal("1600.00")))

    def test_manually_changed_contract_value_is_kept(self):
        project = self.create_project()
        resp = self.api.put(f"/api/projects/{project.pk}/", {"contract_value": "5000.00"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.edit_quote(quantity=20, price="100.00")
        project.refresh_from_db()
        self.assertEqual(project.contract_value, Decimal("5000.00"))

    def test_rejected_quote_does_not_change_project(self):
        project = self.create_project()
        Quote.objects.filter(pk=self.quote.pk).update(status="Rejected")
        quote = Quote.objects.get(pk=self.quote.pk)
        QuoteItem.objects.create(quote=quote, product_service=self.service, quantity=5, price_per_unit=Decimal("100.00"))
        project.refresh_from_db()
        self.assertEqual(project.contract_value, Decimal("1000.00"))

    def test_draft_follow_up_quote_does_not_change_project(self):
        project = self.create_project()
        draft = Quote.objects.create(quote_name="Phase two", client=self.client_company, status="Draft",
                                     linked_project=project)
        QuoteItem.objects.create(quote=draft, product_service=self.service, quantity=50, price_per_unit=Decimal("100.00"))
        data = self.project_detail(project)
        self.assertEqual(Decimal(data["contract_value"]), Decimal("1000.00"))
        self.assertEqual(Decimal(data["budget"]["total_budget"]), Decimal("1000.00"))


class EditProjectClientPocStatusTests(_ProjectFromQuoteTestCase):
    def setUp(self):
        super().setUp()
        self.poc = make_poc(self.client_company, "Asha")
        self.other_poc = make_poc(self.client_company, "Ravi")
        Quote.objects.filter(pk=self.quote.pk).update(poc=self.poc)
        self.quote.refresh_from_db()

    def test_detail_returns_saved_client_poc_and_status(self):
        project = self.create_project()
        data = self.project_detail(project)
        self.assertEqual(data["client"], self.client_company.pk)
        self.assertEqual(data["company_name"], self.client_company.company_name)
        self.assertEqual(data["client_poc"], self.poc.pk)
        self.assertEqual(data["client_poc_name"], self.poc.poc_name)
        self.assertEqual(data["status"], "planning")

    def test_update_and_reopen(self):
        project = self.create_project()
        resp = self.api.put(f"/api/projects/{project.pk}/", {
            "project_name": "Website build", "client": self.client_company.pk,
            "client_poc": self.other_poc.pk, "status": "development",
        }, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        data = self.project_detail(project)
        self.assertEqual((data["client"], data["client_poc"], data["status"]),
                         (self.client_company.pk, self.other_poc.pk, "development"))

    def test_unrelated_edit_keeps_client_poc_and_status(self):
        project = self.create_project()
        Project.objects.filter(pk=project.pk).update(status="testing")
        resp = self.api.put(f"/api/projects/{project.pk}/", {"project_name": "Renamed"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        data = self.project_detail(project)
        self.assertEqual((data["project_name"], data["client"], data["client_poc"], data["status"]),
                         ("Renamed", self.client_company.pk, self.poc.pk, "testing"))

    def test_poc_of_another_client_rejected(self):
        project = self.create_project()
        stranger = make_poc(make_client(), "Other")
        resp = self.api.put(f"/api/projects/{project.pk}/", {"client_poc": stranger.pk}, format="json")
        self.assertEqual(resp.status_code, 400)
        project.refresh_from_db()
        self.assertEqual(project.client_poc_id, self.poc.pk)

    def test_changing_client_takes_its_poc(self):
        project = self.create_project()
        new_client = make_client()
        new_poc = make_poc(new_client, "Meera")
        resp = self.api.put(f"/api/projects/{project.pk}/", {"client": new_client.pk, "client_poc": new_poc.pk}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        project.refresh_from_db()
        self.assertEqual((project.client_id, project.client_poc_id), (new_client.pk, new_poc.pk))

    def test_changing_client_without_poc_clears_old_poc(self):
        project = self.create_project()
        resp = self.api.put(f"/api/projects/{project.pk}/", {"client": make_client().pk}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        project.refresh_from_db()
        self.assertIsNone(project.client_poc_id)
