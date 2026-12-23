"""Record Payment on an expense: every payment method the forms offer is accepted and stored."""
from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Account
from finances.models import Expense, ExpensePayment
from Project.tests import make_tm_project

# What ExpenseDrawer / ExpenseDetailsPage send, with the labels they show.
FORM_METHODS = {
    "cash": "Cash",
    "bank_transfer": "Bank Transfer",
    "check": "Check",
    "upi": "UPI",
    "card": "Card",
    "other": "Other",
}


class ExpensePaymentMethodTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = Account.objects.create_superuser(username="fin", email="fin@example.com", password="x")
        self.api = APIClient()
        self.api.force_authenticate(self.user)
        today = timezone.localdate()
        self.project = make_tm_project(today - timedelta(days=30), today + timedelta(days=60))

    def make_expense(self, amount="600.00"):
        return Expense.objects.create(
            created_by=self.user, project=self.project, category="travel", description="Trip",
            amount=Decimal(amount), expense_date=timezone.localdate(),
        )

    def pay(self, expense, amount, method, **extra):
        return self.api.post(f"/api/expenses/{expense.pk}/payments/",
                             {"amount": amount, "payment_method": method, **extra}, format="json")

    def test_backend_choices_match_the_forms_exactly(self):
        self.assertEqual(dict(ExpensePayment.PAYMENT_METHOD_CHOICES), FORM_METHODS)

    def test_every_method_is_accepted_saved_and_returned(self):
        expense = self.make_expense("600.00")
        for i, (method, label) in enumerate(FORM_METHODS.items()):
            resp = self.pay(expense, "100.00", method, reference_no=f"REF-{i}")
            self.assertEqual(resp.status_code, 201, (method, resp.data))
            self.assertEqual(resp.data["payment"]["payment_method"], method)
            self.assertEqual(resp.data["payment"]["payment_method_display"], label)
        self.assertEqual(
            sorted(ExpensePayment.objects.filter(expense=expense).values_list("payment_method", flat=True)),
            sorted(FORM_METHODS),
        )
        # Six partial payments of 100 settle the 600 expense.
        expense.refresh_from_db()
        self.assertTrue(expense.is_fully_paid())
        self.assertEqual(expense.balance_amount(), Decimal("0.00"))

    def test_partial_then_full_balance_payment(self):
        expense = self.make_expense("1000.00")
        first = self.pay(expense, "250.00", "bank_transfer", reference_no="NEFT-1")
        self.assertEqual(first.status_code, 201, first.data)
        self.assertFalse(first.data["is_fully_paid"])
        self.assertEqual(Decimal(str(first.data["balance_amount"])), Decimal("750.00"))
        rest = self.pay(expense, "750.00", "check", reference_no="CHQ-1")
        self.assertEqual(rest.status_code, 201, rest.data)
        self.assertTrue(rest.data["is_fully_paid"])
        self.assertEqual(Decimal(str(rest.data["balance_amount"])), Decimal("0.00"))

    def test_payment_history_shows_the_method(self):
        expense = self.make_expense("500.00")
        self.pay(expense, "200.00", "upi", reference_no="UPI-1")
        self.pay(expense, "300.00", "card", reference_no="CARD-1")
        payments = self.api.get(f"/api/expenses/{expense.pk}/").data["payments"]
        self.assertEqual(sorted((p["payment_method"], p["payment_method_display"]) for p in payments),
                         [("card", "Card"), ("upi", "UPI")])

    def test_invalid_methods_are_rejected_with_a_clear_message(self):
        expense = self.make_expense()
        for bad in ("bank", "cheque", "UPI", "Card", "crypto", ""):
            resp = self.pay(expense, "100.00", bad)
            self.assertEqual(resp.status_code, 400, bad)
            # The app's exception handler puts field errors under "errors".
            self.assertIn("payment_method", resp.data["errors"], bad)
        resp = self.pay(expense, "100.00", "crypto")
        self.assertIn('"crypto" is not a valid payment method', str(resp.data["errors"]["payment_method"]))
        self.assertFalse(ExpensePayment.objects.filter(expense=expense).exists())
