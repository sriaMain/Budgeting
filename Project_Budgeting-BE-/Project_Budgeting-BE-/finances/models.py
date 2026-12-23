
from django.db import models
from django.utils import timezone
from django.core.validators import MinValueValidator, MaxValueValidator
from decimal import Decimal
from django.db.models import Sum
from Project.models import Project
from product_group.models import Quote, Product_Services
from django.core.exceptions import ValidationError
from datetime import timedelta
from django.conf import settings
from django.utils.crypto import get_random_string
from django.urls import reverse
from django.db import models, transaction
from django.core.exceptions import ValidationError
from django.db.models import F
from django.utils import timezone
from decimal import Decimal
from accounts.models import Vendor




class Invoice(models.Model):
    STATUS_CHOICES = [
        ('Draft', 'Draft'),
        ('Issued', 'Issued'),
        ('Partially Paid', 'Partially Paid'),
        ('Paid', 'Paid'),
        ('Overdue', 'Overdue'),
        ('Cancelled', 'Cancelled'),
    ]

    id = models.BigAutoField(primary_key=True)

    invoice_no = models.CharField(
        max_length=30,
        unique=True,
        editable=False,
        db_index=True
    )

    # Nullable so milestone (Fixed Budget) and T&M period invoices can be
    # created without a Quote - every existing quote-based invoice creation
    # path still always supplies one, this only loosens the constraint to
    # allow the new paths below.
    quote = models.ForeignKey(
        Quote,
        on_delete=models.PROTECT,
        related_name='invoices',
        null=True,
        blank=True
    )

    client = models.ForeignKey(
        'client.Company',
        on_delete=models.PROTECT
    )

    project = models.ForeignKey(
        Project,
        on_delete=models.PROTECT,
        null=True,
        blank=True
    )

    # Fixed Budget / Milestone-Based billing: which milestone this invoice
    # bills (Project.Milestone derives its billing_status/payment_status
    # from the invoices linked here). Null for T&M/period invoices.
    milestone = models.ForeignKey(
        'Project.Milestone',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='invoices'
    )
    # Time & Material billing: the period this invoice covers. Null for
    # milestone invoices.
    billing_period_start = models.DateField(null=True, blank=True)
    billing_period_end = models.DateField(null=True, blank=True)
    # The T&M month this invoice bills (Project.ProjectPeriod). At most one
    # non-cancelled invoice per period - see Meta.constraints.
    billing_period = models.ForeignKey(
        'Project.ProjectPeriod',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='invoices'
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='Issued'
    )

    issue_date = models.DateField()
    due_date = models.DateField()

    sub_total = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal("0.00"))
    tax_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(0), MaxValueValidator(100)]
    )
    tax_amount = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal("0.00"))
    discount_amount = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal("0.00"))
    total_amount = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal("0.00"))

    paid_amount = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal("0.00"))
    balance_amount = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal("0.00"))

    notes = models.TextField(blank=True)
    terms_conditions = models.TextField(blank=True)

    pdf_file = models.FileField(upload_to='invoices/pdfs/', null=True, blank=True)
    sent_date = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    created_by = models.ForeignKey(
        'accounts.Account',
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_invoices'
    )
    updated_by = models.ForeignKey(
        'accounts.Account',
        on_delete=models.SET_NULL,
        null=True,
        related_name='updated_invoices'
    )

    # Soft-delete metadata
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(
        'accounts.Account',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cancelled_invoices'
    )

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(total_amount__gte=0),
                name='invoice_total_non_negative'
            ),
            models.CheckConstraint(
                condition=models.Q(balance_amount__gte=0),
                name='invoice_balance_non_negative'
            ),
            # One open invoice per T&M month; a cancelled one can be re-issued.
            models.UniqueConstraint(
                fields=['billing_period'],
                condition=~models.Q(status='Cancelled'),
                name='one_open_invoice_per_billing_period'
            ),
        ]

    def __str__(self):
        return self.invoice_no
    
    def calculate_totals(self):
        self.sub_total = (
            self.items.aggregate(total=Sum('amount'))['total']
            or Decimal("0.00")
        )

        taxable = self.sub_total - self.discount_amount
        self.tax_amount = taxable * (self.tax_percentage / Decimal("100"))
        self.total_amount = taxable + self.tax_amount

        # Only confirmed (Completed) payments count as received - pending,
        # processing, failed and cancelled ones never reduce the balance.
        self.paid_amount = (
            self.payments.confirmed().aggregate(total=Sum('amount'))['total']
            or Decimal("0.00")
        )

        # Never negative (invoice_balance_non_negative) - an over-payment
        # shows as a zero balance, not a credit.
        self.balance_amount = max(self.total_amount - self.paid_amount, Decimal("0.00"))

    @property
    def unconfirmed_payment_amount(self):
        """Recorded payments still awaiting confirmation (Pending/Processing)."""
        return (
            self.payments.filter(status__in=InvoicePayment.OPEN_STATUSES)
            .aggregate(total=Sum('amount'))['total']
            or Decimal("0.00")
        )

    def update_status(self, save=True):
        if self.status == 'Cancelled':
            return

        self.calculate_totals()

        # Issued = generated and awaiting payment. 'Draft' is never derived:
        # every saved invoice is active, so a legacy Draft row moves to its
        # real payment status the next time it is recalculated.
        if self.balance_amount <= Decimal("0.00"):
            self.status = 'Paid'
        elif self.paid_amount > Decimal("0.00"):
            # Partially paid but past due still needs chasing
            self.status = 'Overdue' if self.due_date < timezone.now().date() else 'Partially Paid'
        elif self.due_date < timezone.now().date():
            self.status = 'Overdue'
        else:
            self.status = 'Issued'

        if save:
            super().save(update_fields=[
                'status',
                'sub_total',
                'tax_amount',
                'total_amount',
                'paid_amount',
                'balance_amount'
            ])

    

class InvoiceItem(models.Model):
    invoice = models.ForeignKey(
        Invoice,
        related_name='items',
        on_delete=models.CASCADE
    )

    # Nullable so a milestone/T&M billing line (which has no product/service
    # - just a description and amount) can be created; every existing
    # quote-item-based invoice line still always supplies one.
    product_service = models.ForeignKey(
        Product_Services,
        on_delete=models.PROTECT,
        null=True,
        blank=True
    )

    description = models.TextField(blank=True)

    quantity = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))]
    )

    unit = models.CharField(max_length=20, default='Unit')

    price_per_unit = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.00'))]
    )

    discount_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(0), MaxValueValidator(100)]
    )

    amount = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal("0.00"))

    def save(self, *args, **kwargs):
        base = self.quantity * self.price_per_unit
        discount = base * (self.discount_percentage / Decimal("100"))
        self.amount = base - discount
        super().save(*args, **kwargs)



class InvoicePaymentQuerySet(models.QuerySet):
    def confirmed(self):
        """Payments that count as money received (Completed only)."""
        return self.filter(status=InvoicePayment.STATUS_COMPLETED)


class InvoicePayment(models.Model):
    PAYMENT_METHOD_CHOICES = [
        ('Cash', 'Cash'),
        ('Bank Transfer', 'Bank Transfer'),
        ('Credit Card', 'Credit Card'),
        ('Debit Card', 'Debit Card'),
        ('UPI', 'UPI'),
        ('Cheque', 'Cheque'),
        ('Other', 'Other'),
    ]

    # Payments are recorded manually (bank transfer, cheque, cash...), not via
    # a gateway, so recording one never means the money has arrived: it starts
    # Pending and someone with finances.payment.confirm marks it Completed once
    # it shows up in the bank. Only Completed payments count towards the
    # invoice's paid amount (see Invoice.calculate_totals).
    STATUS_PENDING = 'Pending'
    STATUS_PROCESSING = 'Processing'
    STATUS_COMPLETED = 'Completed'
    STATUS_FAILED = 'Failed'
    STATUS_CANCELLED = 'Cancelled'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending Confirmation'),
        # e.g. a cheque deposited but not yet cleared
        (STATUS_PROCESSING, 'Processing'),
        (STATUS_COMPLETED, 'Completed'),
        (STATUS_FAILED, 'Failed'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]
    OPEN_STATUSES = (STATUS_PENDING, STATUS_PROCESSING)
    # Completed/Failed/Cancelled are final
    ALLOWED_TRANSITIONS = {
        STATUS_PENDING: {STATUS_PROCESSING, STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED},
        STATUS_PROCESSING: {STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED},
        STATUS_COMPLETED: set(),
        STATUS_FAILED: set(),
        STATUS_CANCELLED: set(),
    }

    invoice = models.ForeignKey(
        Invoice,
        related_name='payments',
        on_delete=models.PROTECT
    )

    payment_date = models.DateField()

    amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))]
    )

    payment_method = models.CharField(max_length=50, choices=PAYMENT_METHOD_CHOICES)
    reference_no = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
        db_index=True
    )
    status_note = models.TextField(blank=True)
    status_updated_at = models.DateTimeField(null=True, blank=True)
    status_updated_by = models.ForeignKey(
        'accounts.Account',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='invoice_payment_status_updates'
    )

    attachment = models.FileField(
        upload_to='invoices/payments/',
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        'accounts.Account',
        on_delete=models.SET_NULL,
        null=True
    )

    objects = InvoicePaymentQuerySet.as_manager()

    class Meta:
        ordering = ['-payment_date', '-created_at']

    def clean(self):
        super().clean()

        if not self.invoice_id or self.amount is None:
            return

        creating = self._state.adding
        previous_status = None if creating else (
            InvoicePayment.objects.filter(pk=self.pk).values_list('status', flat=True).first()
        )
        status_changed = creating or previous_status != self.status

        # 1️⃣ Only the allowed status moves (Completed/Failed/Cancelled are final)
        if not creating and status_changed and self.status not in self.ALLOWED_TRANSITIONS.get(previous_status, set()):
            raise ValidationError({
                "status": f"A {previous_status} payment cannot be changed to {self.status}."
            })

        # 2️⃣ Cancelled invoice → no new or newly-confirmed payments
        if self.invoice.status == 'Cancelled' and (creating or (status_changed and self.status == self.STATUS_COMPLETED)):
            raise ValidationError({
                "invoice": "Payments are not allowed for cancelled invoices."
            })

        # 3️⃣ Amount must be positive
        if self.amount <= Decimal("0.00"):
            raise ValidationError({
                "amount": "Payment amount must be greater than zero."
            })

        others = self.invoice.payments.exclude(pk=self.pk)
        confirmed_others = others.confirmed().aggregate(total=Sum('amount'))['total'] or Decimal("0.00")
        remaining = self.invoice.total_amount - confirmed_others

        # 4️⃣ Prevent overpayment: confirming can't take the paid total past
        # the invoice amount, and a new entry can't exceed what's left after
        # the payments already awaiting confirmation (so the same money
        # recorded twice can never be counted twice).
        if status_changed and self.status == self.STATUS_COMPLETED and self.amount > remaining:
            raise ValidationError({
                "amount": f"Payment amount cannot exceed balance {max(remaining, Decimal('0.00'))}."
            })
        if creating and self.status in self.OPEN_STATUSES:
            awaiting = others.filter(status__in=self.OPEN_STATUSES).aggregate(total=Sum('amount'))['total'] or Decimal("0.00")
            if self.amount > remaining - awaiting:
                available = max(remaining - awaiting, Decimal('0.00'))
                raise ValidationError({
                    "amount": (
                        f"Payment amount cannot exceed balance {available}"
                        + (f" ({awaiting} is already recorded and awaiting confirmation)." if awaiting else ".")
                    )
                })

        live = others.exclude(status__in=[self.STATUS_FAILED, self.STATUS_CANCELLED])

        # 5️⃣ Duplicate reference numbers (a failed/cancelled one may be retried)
        if self.reference_no and live.filter(reference_no=self.reference_no).exists():
            raise ValidationError({
                "reference_no": "Payment with this reference already exists."
            })

        # 6️⃣ The exact same entry submitted twice
        if creating and live.filter(
            amount=self.amount,
            payment_date=self.payment_date,
            payment_method=self.payment_method,
            reference_no=self.reference_no,
        ).exists():
            raise ValidationError({
                "amount": (
                    "An identical payment (same amount, date and method) is already recorded "
                    "for this invoice. Add a reference number if this is a separate payment."
                )
            })

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

        # 🔁 Update invoice totals & status AFTER payment
        self.invoice.update_status()

    def set_status(self, new_status, user=None, note=''):
        """Move this payment through its lifecycle (confirm / mark failed /
        cancel...) and recalculate the invoice. The invoice row is locked so
        two confirmations on the same invoice can't both pass the balance check."""
        with transaction.atomic():
            Invoice.objects.select_for_update().get(pk=self.invoice_id)
            locked = InvoicePayment.objects.select_for_update().get(pk=self.pk)
            locked.status = new_status
            locked.status_note = note or ''
            locked.status_updated_at = timezone.now()
            locked.status_updated_by = user
            locked.save()
        self.refresh_from_db()
        return self


class PurchaseOrder(models.Model):
    STATUS_CHOICES = [
        ('draft', 'Draft'),
        ('issued', 'Issued'),
        ('completed', 'Completed'),
        ('cancelled', 'Cancelled'),
    ]

    po_no = models.CharField(max_length=30, unique=True)
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT)
    quote = models.ForeignKey('product_group.Quote', on_delete=models.PROTECT)
    project = models.ForeignKey('Project.Project', on_delete=models.PROTECT)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft')
    issue_date = models.DateField(default=timezone.now)

    sub_total = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    total_amount = models.DecimalField(max_digits=15, decimal_places=2, default=0)

    created_by = models.ForeignKey(
        'accounts.Account',
        on_delete=models.SET_NULL,
        null=True
    )

    def calculate_totals(self):
        self.sub_total = self.items.aggregate(
            total=models.Sum('amount')
        )['total'] or Decimal('0.00')
        self.total_amount = self.sub_total

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        
class PurchaseOrderItem(models.Model):
    purchase_order = models.ForeignKey(
        PurchaseOrder,
        related_name='items',
        on_delete=models.CASCADE
    )

    quote_item = models.ForeignKey(
        'product_group.QuoteItem',
        on_delete=models.PROTECT
    )

    description = models.TextField()
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    unit_rate = models.DecimalField(max_digits=10, decimal_places=2)

    amount = models.DecimalField(max_digits=15, decimal_places=2)

    def save(self, *args, **kwargs):
        self.amount = self.quantity * self.unit_rate
        super().save(*args, **kwargs)


class VendorBill(models.Model):
    STATUS_CHOICES = [
        ('unpaid', 'Unpaid'),
        ('partially_paid', 'Partially Paid'),
        ('paid', 'Paid'),
    ]

    bill_no = models.CharField(max_length=50, unique=True)
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT)
    # Optional: a bill is either raised from a PO (amount = PO total) or
    # created standalone from the project's Finances tab with its own amount.
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.PROTECT, null=True, blank=True)
    # Always set (copied from the PO for PO bills) so a project's bills can
    # be found without going through the PO.
    project = models.ForeignKey(
        Project, on_delete=models.PROTECT, null=True, blank=True, related_name='vendor_bills'
    )
    description = models.TextField(blank=True, default='')

    # Same optional tagging as Expense.gl_account / Expense.milestone, so a
    # bill's paid amount rolls up into the matching Project Budget Line and
    # Milestone actual cost (Project.BudgetLine / Project.Milestone).
    gl_account = models.ForeignKey(
        'core.GLAccount', on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_bills'
    )
    milestone = models.ForeignKey(
        'Project.Milestone', on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_bills'
    )

    bill_date = models.DateField()
    due_date = models.DateField()

    total_amount = models.DecimalField(max_digits=15, decimal_places=2)
    paid_amount = models.DecimalField(max_digits=15, decimal_places=2, default=0)
    balance_amount = models.DecimalField(max_digits=15, decimal_places=2)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='unpaid')

    def save(self, *args, **kwargs):
        if not self.pk:
            if self.purchase_order_id:
                self.total_amount = self.purchase_order.total_amount
                if not self.project_id:
                    self.project_id = self.purchase_order.project_id
            self.balance_amount = self.total_amount
        super().save(*args, **kwargs)

    def update_status(self):
        self.balance_amount = self.total_amount - self.paid_amount
        if self.balance_amount <= 0:
            self.status = 'paid'
        elif self.paid_amount > 0:
            self.status = 'partially_paid'
        else:
            self.status = 'unpaid'


def project_vendor_bills(project):
    """All vendor bills belonging to a project - standalone bills carry
    `project` directly, older PO bills may only reach it via the PO."""
    return VendorBill.objects.filter(
        models.Q(project=project) | models.Q(purchase_order__project=project)
    )


def vendor_bills_paid_for_project(project):
    """Amount actually paid against this project's vendor bills - counted
    as used budget (unpaid bill balances are not)."""
    return project_vendor_bills(project).aggregate(total=Sum('paid_amount'))['total'] or Decimal('0.00')


class OutgoingPayment(models.Model):
    PAYMENT_METHOD_CHOICES = [
        ('bank', 'Bank Transfer'),
        ('upi', 'UPI'),
        ('cash', 'Cash'),
    ]

    vendor_bill = models.ForeignKey(
        VendorBill,
        related_name='payments',
        on_delete=models.PROTECT
    )
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT)

    payment_date = models.DateField()
    amount = models.DecimalField(max_digits=15, decimal_places=2)

    payment_method = models.CharField(
        max_length=20,
        choices=PAYMENT_METHOD_CHOICES
    )
    reference_no = models.CharField(max_length=100, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    @transaction.atomic
    def save(self, *args, **kwargs):
        # Ensure Decimal
        self.amount = Decimal(self.amount)

        if self.amount <= 0:
            raise ValidationError("Payment amount must be greater than zero")

        if self.amount > self.vendor_bill.balance_amount:
            raise ValidationError("Payment cannot exceed the bill's outstanding balance")

        if self.reference_no and OutgoingPayment.objects.filter(
            vendor_bill=self.vendor_bill, reference_no=self.reference_no
        ).exclude(pk=self.pk).exists():
            raise ValidationError("A payment with this reference number already exists for this bill")

        super().save(*args, **kwargs)

        # Update paid amount atomically
        VendorBill.objects.filter(id=self.vendor_bill_id).update(
            paid_amount=F('paid_amount') + self.amount
        )

        # Update bill status
        self.vendor_bill.refresh_from_db()
        self.vendor_bill.update_status()
        self.vendor_bill.save(update_fields=["status", "balance_amount"])
# models.py
from django.db import models
from cloudinary.models import CloudinaryField

class ProjectAttachment(models.Model):

    CATEGORY_CHOICES = (
        ("contract", "Contract"),
        ("quote", "Quote"),
        ("invoice", "Invoice"),
        ("bill", "Bill"),
        ("design", "Design"),
        ("other", "Other"),
    )

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="attachments"
    )

    file = CloudinaryField(
        "attachment",
        folder="project_attachments",
        resource_type="raw",
        type="upload"   # 🔥 PUBLIC FILE
)


    file_name = models.CharField(max_length=255)
    file_size = models.PositiveIntegerField()
    file_type = models.CharField(max_length=100)

    category = models.CharField(
        max_length=30,
        choices=CATEGORY_CHOICES,
        default="other"
    )

    uploaded_by = models.ForeignKey(
        "accounts.Account",
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    uploaded_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.file_name





from django.db import models, transaction
from django.core.exceptions import ValidationError
from django.utils import timezone
from decimal import Decimal
from django.db.models import Sum
from django.core.validators import MinValueValidator
import uuid


class ExpenseQuerySet(models.QuerySet):
    def cost_bearing(self):
        """Expenses that count toward a project's actual cost. An expense
        linked to a vendor bill (Expense.vendor_bill) records the same spend
        as that bill, and the bill is what's counted (its paid amount, see
        vendor_bills_paid_for_project) - so the expense is left out here to
        keep each real cost counted exactly once."""
        return self.filter(vendor_bill__isnull=True)


class Expense(models.Model):

    objects = ExpenseQuerySet.as_manager()

    CATEGORY_CHOICES = [
        ('rent', 'Rent'),
        ('travel', 'Travel'),
        ('food', 'Food'),
        ('internet', 'Internet'),
        ('electricity', 'Electricity'),
        ('software', 'Software'),
        ('maintenance', 'Maintenance'),
        ('equipment', 'Equipment'),
        ('vendor', 'Vendor'),
        ('employee_cost', 'Employee Cost'),
        ('freelancer', 'Freelancer Cost'),
        ('other', 'Other'),
    ]

    STATUS_CHOICES = [
        ('unpaid', 'Unpaid'),
        ('partially_paid', 'Partially Paid'),
        ('paid', 'Paid'),
    ]

    expense_no = models.CharField(
        max_length=40,
        unique=True,
        editable=False,
        db_index=True
    )

    category = models.CharField(max_length=30, choices=CATEGORY_CHOICES)

    project = models.ForeignKey(
        'Project.Project',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='expenses'
    )

    vendor = models.ForeignKey(
        'accounts.Vendor',
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    # Mirrors `vendor` above, for expenses paid to a freelancer_onboarding.
    # Freelancer instead of an accounts.Vendor - a separate FK rather than
    # overloading `vendor`, since the two are distinct models in this
    # codebase (see freelancer_onboarding.Freelancer's own docstring).
    freelancer = models.ForeignKey(
        'freelancer_onboarding.Freelancer',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='expenses'
    )

    # Mirrors `vendor`/`freelancer` above, for an internal employee's
    # project-related expense (e.g. reimbursed travel) - accounts.Account is
    # this codebase's employee/user record (see charges_per_hour on it).
    employee = models.ForeignKey(
        'accounts.Account',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='expenses_as_employee'
    )

    # GL Account this expense should count as "actual" spend against, so
    # Project Budget lines (Project.BudgetLine) can total real spend per GL
    # Account instead of relying on the free-text `category` above. Optional
    # and nullable to stay backward compatible with existing expenses.
    gl_account = models.ForeignKey(
        'core.GLAccount',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='expenses'
    )

    # Which Fixed Budget milestone this expense counts against, so
    # Milestone.actual_cost (Project app) can total real spend per
    # milestone. Optional/nullable - T&M projects and general project
    # expenses leave this unset.
    milestone = models.ForeignKey(
        'Project.Milestone',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='expenses'
    )

    # Set when this expense records the same spend as a vendor bill. One
    # expense per bill (OneToOne), and linked expenses are excluded from cost
    # totals (ExpenseQuerySet.cost_bearing) so the spend is never counted twice.
    vendor_bill = models.OneToOneField(
        'finances.VendorBill',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='linked_expense'
    )

    expense_date = models.DateField(default=timezone.localdate)

    # Optional - an expense can be saved with just its category and amount
    description = models.TextField(blank=True, default='')

    amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))]
    )

    notes = models.TextField(blank=True)

    # Recomputed by update_payment_status() whenever a payment is recorded -
    # mirrors VendorBill.status, kept as a real stored field (not purely
    # derived) so it can be filtered/displayed the same way Invoice/VendorBill
    # status already are.
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='unpaid')

    created_by = models.ForeignKey(
        'accounts.Account',
        on_delete=models.SET_NULL,
        null=True,
        related_name='expenses_created'
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-expense_date', '-created_at']

    def __str__(self):
        return self.expense_no

    # 🔐 MODEL VALIDATION
    def clean(self):
        if self.expense_date > timezone.localdate():
            raise ValidationError("Expense date cannot be in the future")

        if self.pk and self.total_paid() > self.amount:
            raise ValidationError("Expense amount cannot be less than already paid amount")

        if self.vendor_bill_id and self.project_id:
            bill = self.vendor_bill
            bill_project_id = bill.project_id or (bill.purchase_order.project_id if bill.purchase_order_id else None)
            if bill_project_id != self.project_id:
                raise ValidationError({"vendor_bill": "Linked bill must belong to the same project."})

    def save(self, *args, **kwargs):
        self.full_clean()

        if not self.expense_no:
            self.expense_no = f"EXP-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"

        super().save(*args, **kwargs)

    # 🔥 DERIVED FINANCIAL STATE
    def total_paid(self):
        return self.payments.aggregate(
            total=Sum('amount')
        )['total'] or Decimal('0.00')

    def balance_amount(self):
        balance = self.amount - self.total_paid()
        return max(balance, Decimal('0.00'))

    def is_fully_paid(self):
        return self.balance_amount() == Decimal('0.00')

    def update_payment_status(self):
        """Recomputes `status` from total_paid()/amount - same pattern as
        VendorBill.update_status(). Called from ExpensePayment.save()."""
        paid = self.total_paid()
        if paid <= Decimal('0.00'):
            self.status = 'unpaid'
        elif paid >= self.amount:
            self.status = 'paid'
        else:
            self.status = 'partially_paid'
        self.save(update_fields=['status'])


class ExpensePayment(models.Model):

    # The values the Record Payment forms send (ExpenseDrawer / ExpenseDetailsPage) - keep in step.
    PAYMENT_METHOD_CHOICES = [
        ('cash', 'Cash'),
        ('bank_transfer', 'Bank Transfer'),
        ('check', 'Check'),
        ('upi', 'UPI'),
        ('card', 'Card'),
        ('other', 'Other'),
    ]

    expense = models.ForeignKey(
        Expense,
        related_name='payments',
        on_delete=models.PROTECT
    )

    payment_date = models.DateField(default=timezone.localdate)

    amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))]
    )

    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHOD_CHOICES)
    reference_no = models.CharField(max_length=100, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    @transaction.atomic
    def save(self, *args, **kwargs):
        if self.expense.is_fully_paid():
            raise ValidationError("Expense is already fully paid")

        if self.amount > self.expense.balance_amount():
            raise ValidationError("Payment exceeds expense balance")

        if self.reference_no and ExpensePayment.objects.filter(
            expense=self.expense, reference_no=self.reference_no
        ).exclude(pk=self.pk).exists():
            raise ValidationError("A payment with this reference number already exists for this expense")

        super().save(*args, **kwargs)
        self.expense.update_payment_status()


class FinancialAuditLog(models.Model):
    """Tracks financial actions (expense/invoice/payment) for the audit
    trail. Same scoped-model approach as freelancer_onboarding.
    FreelancerAuditLog - no generic audit framework exists elsewhere in this
    codebase to extend. Never store a raw sensitive value (e.g. full bank
    details) in old_value/new_value; callers pass only what's safe to show
    broadly (amounts, statuses, references)."""

    ENTITY_CHOICES = [
        ('expense', 'Expense'),
        ('invoice', 'Invoice'),
        ('payment', 'Payment'),
    ]
    ACTION_CHOICES = [
        ('created', 'Created'),
        ('updated', 'Updated'),
        ('payment_recorded', 'Payment Recorded'),
        ('status_changed', 'Status Changed'),
        ('archived', 'Archived'),
    ]

    entity_type = models.CharField(max_length=20, choices=ENTITY_CHOICES)
    entity_id = models.PositiveIntegerField()
    project = models.ForeignKey(
        'Project.Project', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='financial_audit_logs',
    )
    action = models.CharField(max_length=30, choices=ACTION_CHOICES)
    field_name = models.CharField(max_length=100, blank=True)
    old_value = models.CharField(max_length=255, blank=True)
    new_value = models.CharField(max_length=255, blank=True)

    performed_by = models.ForeignKey(
        'accounts.Account', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='financial_audit_logs',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.entity_type}#{self.entity_id} {self.action}"
