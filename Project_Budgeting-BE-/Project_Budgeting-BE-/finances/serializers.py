# serializers.py
from rest_framework import serializers
from decimal import Decimal
from django.utils import timezone
from django.core.exceptions import ValidationError as DjangoValidationError
from datetime import datetime, date
from .models import Invoice, InvoiceItem, InvoicePayment, ProjectAttachment
from Project.models import Project
from .models import Expense, ExpensePayment, OutgoingPayment, FinancialAuditLog
from rest_framework.exceptions import ValidationError




class InvoiceItemSerializer(serializers.ModelSerializer):
    product_service_id = serializers.IntegerField(
        source='product_service.id', read_only=True
    )
    product_service = serializers.CharField(
        source='product_service.product_service_name', read_only=True
    )

    class Meta:
        model = InvoiceItem
        fields = [
            'id',
            'product_service_id',
            'product_service',
            'description',
            'quantity',
            'unit',
            'price_per_unit',
            'discount_percentage',
            'amount',
        ]
        read_only_fields = ['amount']


    def validate_quantity(self, value):
        if value <= 0:
            raise serializers.ValidationError("Quantity must be greater than 0")
        return value

    def validate_price_per_unit(self, value):
        if value < 0:
            raise serializers.ValidationError("Price cannot be negative")
        return value

    def validate_discount_percentage(self, value):
        if not 0 <= value <= 100:
            raise serializers.ValidationError(
                "Discount percentage must be between 0 and 100"
            )
        return value



class InvoiceItemCreateSerializer(serializers.Serializer):
    """Serializer for creating invoice items"""
    product_service_id = serializers.IntegerField()
    description = serializers.CharField(required=False, allow_blank=True)
    quantity = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal('0.01'))
    unit = serializers.CharField(max_length=20, default='Unit')
    price_per_unit = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal('0'))
    discount_percentage = serializers.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0'), min_value=Decimal('0'), max_value=Decimal('100'))

# from rest_framework import serializers
# from django.utils import timezone

# class InvoicePaymentSerializer(serializers.ModelSerializer):
#     payment_method_display = serializers.CharField(
#         source="get_payment_method_display",
#         read_only=True
#     )
#     created_by_name = serializers.SerializerMethodField()
#     invoice_no = serializers.CharField(source="invoice.invoice_no", read_only=True)

#     class Meta:
#         model = InvoicePayment
#         fields = [
#             "id",
#             "invoice",
#             "invoice_no",
#             # "entry_type",
#             "payment_date",
#             "amount",
#             "payment_method",
#             "payment_method_display",
#             "reference_no",
#             "notes",
#             "attachment",
#             "created_at",
#             "created_by",
#             "created_by_name",
#         ]
#         read_only_fields = ["invoice", "created_at", "created_by", "created_by_name"]

#     def get_created_by_name(self, obj):
#         return (
#             obj.created_by.get_full_name()
#             if obj.created_by and obj.created_by.get_full_name()
#             else getattr(obj.created_by, "username", None)
#         )

#     def validate_payment_date(self, value):
#         if value > timezone.now().date():
#             raise serializers.ValidationError(
#                 "Payment date cannot be in the future."
#             )
#         return value


class InvoicePaymentSerializer(serializers.ModelSerializer):
    payment_method_display = serializers.CharField(
        source="get_payment_method_display",
        read_only=True
    )
    created_by_name = serializers.SerializerMethodField()
    invoice_no = serializers.CharField(source="invoice.invoice_no", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    status_updated_by_name = serializers.SerializerMethodField()
    is_confirmed = serializers.SerializerMethodField()

    class Meta:
        model = InvoicePayment
        fields = [
            "id",
            "invoice",
            "invoice_no",
            "payment_date",
            "amount",
            "payment_method",
            "payment_method_display",
            "reference_no",
            "notes",
            "attachment",
            "status",
            "status_display",
            "status_note",
            "status_updated_at",
            "status_updated_by_name",
            "is_confirmed",
            "created_at",
            "created_by",
            "created_by_name",
        ]
        # Status is never set by recording a payment - it starts Pending and
        # only moves via InvoicePaymentStatusView (confirm / fail / cancel).
        read_only_fields = [
            "invoice", "created_at", "created_by", "created_by_name",
            "status", "status_note", "status_updated_at",
        ]

    def _user_name(self, user):
        if not user:
            return None
        return user.get_full_name() or getattr(user, "username", None)

    def get_created_by_name(self, obj):
        return self._user_name(obj.created_by)

    def get_status_updated_by_name(self, obj):
        return self._user_name(obj.status_updated_by)

    def get_is_confirmed(self, obj):
        return obj.status == InvoicePayment.STATUS_COMPLETED

    def validate_payment_date(self, value):
        if value > timezone.now().date():
            raise serializers.ValidationError(
                "Payment date cannot be in the future."
            )
        return value

    def validate(self, attrs):
        invoice = self.context.get("invoice")
        amount = attrs.get("amount")

      
        if invoice.status in ["Cancelled"]:
            raise serializers.ValidationError(
                 {"errors": "Payments are not allowed for cancelled invoices."}
            )

        if invoice.balance_amount <= 0:
            raise serializers.ValidationError(
                {"errors": "Invoice is already fully paid."}
            )

        # Payments already recorded but not yet confirmed still use up the
        # balance - otherwise the same money could be recorded twice.
        awaiting = invoice.unconfirmed_payment_amount
        available = max(invoice.balance_amount - awaiting, Decimal("0.00"))
        if amount > available:
            message = f"Payment amount exceeds remaining balance ({available})."
            if awaiting:
                message += f" {awaiting} is already recorded and awaiting confirmation."
            raise serializers.ValidationError({"errors": message})

        return attrs


# class InvoicePaymentSerializer(serializers.ModelSerializer):
#     """Serializer for payment records"""

#     payment_method_display = serializers.CharField(
#         source='get_payment_method_display',
#         read_only=True
#     )

   
#     created_by_name = serializers.SerializerMethodField()
#     invoice_no = serializers.CharField(source='invoice.invoice_no', read_only=True)

#     class Meta:
#         model = InvoicePayment
#         fields = [
#             'id',
#             'invoice',
#             'invoice_no',

#             'payment_date',
#             'amount',
#             'payment_method',
#             'payment_method_display',
#             'reference_no',
#             'notes',
#             'attachment',

#             'created_at',
#             'created_by',
#             'created_by_name'
#         ]
#         read_only_fields = ['invoice', 'created_at', 'created_by', 'created_by_name']

#     def get_created_by_name(self, obj):
#         if obj.created_by:
#             return obj.created_by.get_full_name() or obj.created_by.username
#         return None

#     def validate_amount(self, value):
#         if value <= 0:
#             raise serializers.ValidationError(
#                 "Payment amount must be greater than 0"
#             )
#         return value

#     def validate_payment_date(self, value):
#         if value > timezone.now().date():
#             raise serializers.ValidationError(
#                 "Payment date cannot be in the future"
#             )
#         return value

 
  


class RecordPaymentSerializer(serializers.Serializer):
    """Serializer for recording a payment"""
    invoice_id = serializers.IntegerField()
    amount = serializers.DecimalField(max_digits=15, decimal_places=2, min_value=Decimal('0.01'))
    payment_date = serializers.DateField()
    payment_method = serializers.ChoiceField(choices=InvoicePayment.PAYMENT_METHOD_CHOICES)
    reference_no = serializers.CharField(max_length=100, required=False, allow_blank=True)
    # milestone_id = serializers.IntegerField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True)
    attachment = serializers.FileField(required=False, allow_null=True)
    
    def validate_payment_date(self, value):
        """Validate payment date"""
        if isinstance(value, str):
            try:
                value = datetime.strptime(value, '%Y-%m-%d').date()
            except ValueError:
                raise serializers.ValidationError("Invalid date format. Use YYYY-MM-DD")
        
        if value > timezone.now().date():
            raise serializers.ValidationError("Payment date cannot be in the future")
        
        return value


class ProjectDetailSerializer(serializers.ModelSerializer):
    """Nested serializer for project details"""
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    project_manager_name = serializers.SerializerMethodField()
    
    class Meta:
        model = Project
        fields = ['project_no', 'project_name', 'project_type', 'status_display', 
                  'currency', 'start_date', 'end_date', 'project_manager_name']
        read_only_fields = ['project_no', 'project_name', 'project_type', 'status_display', 
                            'currency', 'start_date', 'end_date', 'project_manager_name']
    
    def get_project_manager_name(self, obj):
        return obj.project_manager.get_full_name() if obj.project_manager else None


class ProjectPaymentDetailSerializer(serializers.Serializer):
    """Serializer for project-related payments"""
    id = serializers.IntegerField()
    invoice_id = serializers.IntegerField()
    invoice_no = serializers.CharField()
    payment_date = serializers.DateField()
    amount = serializers.DecimalField(max_digits=15, decimal_places=2)
    payment_method = serializers.CharField()
    reference_no = serializers.CharField()
    created_by_name = serializers.CharField()


class ProjectPaymentSummarySerializer(serializers.Serializer):
    """Serializer for project payment summary"""
    project_no = serializers.IntegerField()
    project_name = serializers.CharField()
    total_payments = serializers.DecimalField(max_digits=15, decimal_places=2)
    payment_count = serializers.IntegerField()
    payments = ProjectPaymentDetailSerializer(many=True)

class InvoiceListSerializer(serializers.ModelSerializer):
    """Compact serializer for invoice list view"""
    client_id = serializers.IntegerField(source='client.id', read_only=True)
    client_name = serializers.CharField(source='client.name', read_only=True)
    client_email = serializers.SerializerMethodField()
    quote_no = serializers.SerializerMethodField()
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    payment_status = serializers.SerializerMethodField()
    payment_percentage = serializers.SerializerMethodField()
    days_until_due = serializers.SerializerMethodField()
    is_overdue = serializers.SerializerMethodField()
    project = ProjectDetailSerializer(read_only=True, allow_null=True)

    class Meta:
        model = Invoice
        fields = [
            'id',
            'invoice_no',
            'client_id',
            'client_name',
            'client_email',
            'quote_no',
            'status',
            'status_display',
            'issue_date',
            'due_date',
            'days_until_due',
            'is_overdue',
            'total_amount',
            'paid_amount',
            'balance_amount',
            'payment_status',
            'payment_percentage',
            'created_at',
            'project',
            # T&M month this invoice bills (Project.ProjectPeriod)
            'billing_period',
            'billing_period_start',
            'billing_period_end',
        ]

    def get_client_email(self, obj):
        """Get client email if available"""
        return getattr(obj.client, 'email', '')

    def get_quote_no(self, obj):
        """Quote is optional now (milestone/T&M invoices have none)."""
        return obj.quote.quote_no if obj.quote else None

    def get_payment_status(self, obj):
        """Get human-readable payment status"""
        if obj.balance_amount == 0:
            return 'Fully Paid'
        elif obj.paid_amount > 0:
            percentage = (obj.paid_amount / obj.total_amount) * 100
            return f'{percentage:.1f}% Paid'
        return 'Unpaid'
    
    def get_payment_percentage(self, obj):
        """Get payment percentage as number"""
        if obj.total_amount == 0:
            return 0
        return float((obj.paid_amount / obj.total_amount) * 100)
    
    def get_days_until_due(self, obj):
        """Calculate days until due date"""
        delta = obj.due_date - timezone.now().date()
        return delta.days
    
    def get_is_overdue(self, obj):
        """Check if invoice is overdue"""
        return obj.status == 'Overdue' or (
            obj.due_date < timezone.now().date() and 
            obj.balance_amount > 0 and 
            obj.status not in ['Paid', 'Cancelled']
        )






class InvoiceDetailSerializer(serializers.ModelSerializer):

    client_id = serializers.IntegerField(source='client.id', read_only=True)
    client_name = serializers.CharField(source='client.company_name', read_only=True)

    quote_id = serializers.SerializerMethodField()
    quote_no = serializers.SerializerMethodField()

    project = ProjectDetailSerializer(read_only=True, allow_null=True)

    status_display = serializers.CharField(source='get_status_display', read_only=True)

    items = InvoiceItemSerializer(many=True, read_only=True)
    payments = InvoicePaymentSerializer(many=True, read_only=True)

    created_by_name = serializers.SerializerMethodField()
    updated_by_name = serializers.SerializerMethodField()

    payment_status = serializers.SerializerMethodField()
    is_overdue = serializers.SerializerMethodField()
    days_until_due = serializers.SerializerMethodField()
    # Recorded payments still awaiting confirmation - not yet in paid_amount
    unconfirmed_payment_amount = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    can_confirm_payments = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = '__all__'
        # Status and money totals are always derived from items and confirmed
        # payments (Invoice.update_status) - never accepted from the client,
        # so an edit can't set Draft/Paid by hand.
        read_only_fields = (
            'invoice_no', 'status', 'sub_total', 'tax_amount', 'total_amount',
            'paid_amount', 'balance_amount', 'cancelled_at', 'cancelled_by',
        )

    def get_can_confirm_payments(self, obj):
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return False
        return bool(user.is_superuser or user.has_role_permission('finances.payment.confirm'))

    def get_quote_id(self, obj):
        """Quote is optional now (milestone/T&M invoices have none)."""
        return obj.quote_id

    def get_quote_no(self, obj):
        return obj.quote.quote_no if obj.quote else None

    def get_created_by_name(self, obj):
        return obj.created_by.get_full_name() if obj.created_by else None

    def get_updated_by_name(self, obj):
        return obj.updated_by.get_full_name() if obj.updated_by else None

    def get_payment_status(self, obj):
        if obj.balance_amount <= 0:
            return 'Fully Paid'
        if obj.paid_amount > 0:
            return 'Partially Paid'
        return 'Unpaid'

    def get_is_overdue(self, obj):
        return (
            obj.due_date < timezone.now().date()
            and obj.balance_amount > 0
            and obj.status not in ['Paid', 'Cancelled']
        )

    def get_days_until_due(self, obj):
        return (obj.due_date - timezone.now().date()).days

class GenerateInvoiceSerializer(serializers.Serializer):
    quote_id = serializers.IntegerField()
    due_days = serializers.IntegerField(default=30, min_value=1, max_value=365)

    product_service_id = serializers.IntegerField(required=False, allow_null=True)
    product_service_ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        allow_empty=True
    )

    # 🔥 SUPPORT BOTH
    product_group_id = serializers.IntegerField(required=False, allow_null=True)
    product_group_ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        allow_empty=True
    )

    # NEW: Select specific quote items by their IDs
    quote_item_ids = serializers.ListField(
        child=serializers.IntegerField(),
        required=False,
        allow_empty=True
    )

    notes = serializers.CharField(required=False, allow_blank=True)
    terms_conditions = serializers.CharField(required=False, allow_blank=True)

    def validate(self, data):
        provided = sum(bool(x) for x in [
            data.get('product_service_id'),
            data.get('product_service_ids'),
            data.get('product_group_id'),
            data.get('product_group_ids'),
            data.get('quote_item_ids'),
        ])

        if provided > 1:
            raise serializers.ValidationError(
                "Provide only ONE filter (service OR group OR quote_items)"
            )

        return data



class SendInvoiceEmailSerializer(serializers.Serializer):
    """Serializer for sending invoice via email"""
    recipient_emails = serializers.ListField(
        child=serializers.EmailField(),
        min_length=1
    )
    subject = serializers.CharField(max_length=200, required=False, allow_blank=True)
    message = serializers.CharField(required=False, allow_blank=True)
    include_pdf = serializers.BooleanField(default=True)
    cc_emails = serializers.ListField(
        child=serializers.EmailField(),
        required=False,
        allow_empty=True
    )
    
    def validate_recipient_emails(self, value):
        """Remove duplicates from recipient emails"""
        return list(set(value))
    
    def validate_cc_emails(self, value):
        """Remove duplicates from CC emails"""
        if value:
            return list(set(value))
        return []




class CancelInvoiceSerializer(serializers.Serializer):
    """Serializer for cancelling an invoice"""
    reason = serializers.CharField(required=True, min_length=10)
    
    def validate_reason(self, value):
        """Validate cancellation reason"""
        if not value.strip():
            raise serializers.ValidationError("Cancellation reason cannot be empty")
        
        if len(value.strip()) < 10:
            raise serializers.ValidationError("Cancellation reason must be at least 10 characters")
        
        return value.strip()




class InvoiceStatsSerializer(serializers.Serializer):
    """Serializer for invoice statistics"""
    total_invoices = serializers.IntegerField()
    total_amount = serializers.DecimalField(max_digits=15, decimal_places=2)
    paid_amount = serializers.DecimalField(max_digits=15, decimal_places=2)
    pending_amount = serializers.DecimalField(max_digits=15, decimal_places=2)
    overdue_amount = serializers.DecimalField(max_digits=15, decimal_places=2)
    
    status_breakdown = serializers.DictField()
    payment_method_breakdown = serializers.DictField()
    
    recent_invoices = InvoiceListSerializer(many=True)
    upcoming_due = InvoiceListSerializer(many=True)
    
    # Monthly stats (optional)
    monthly_revenue = serializers.DecimalField(max_digits=15, decimal_places=2, required=False)
    monthly_count = serializers.IntegerField(required=False)




class UpdateInvoiceSerializer(serializers.ModelSerializer):
    """Serializer for updating invoice details"""
    
    class Meta:
        model = Invoice
        fields = [
            'due_date',
            'notes',
            'terms_conditions',
            'discount_amount',
            'tax_percentage'
        ]
    
    def validate_due_date(self, value):
        """Validate due date"""
        if value < self.instance.issue_date:
            raise serializers.ValidationError("Due date cannot be before issue date")
        return value
    
    def validate_discount_amount(self, value):
        """Validate discount amount"""
        if value < 0:
            raise serializers.ValidationError("Discount amount cannot be negative")
        
        if self.instance and value > self.instance.sub_total:
            raise serializers.ValidationError("Discount cannot exceed subtotal")
        
        return value
    
    def validate_tax_percentage(self, value):
        """Validate tax percentage"""
        if value < 0 or value > 100:
            raise serializers.ValidationError("Tax percentage must be between 0 and 100")
        return value

from rest_framework import serializers
from .models import PurchaseOrder, PurchaseOrderItem
class PurchaseOrderItemSerializer(serializers.ModelSerializer):
    service_name = serializers.CharField(
        source='quote_item.product_service.product_service_name',
        read_only=True
    )

    class Meta:
        model = PurchaseOrderItem
        fields = [
            'id',
            'description',
            'quantity',
            'unit_rate',
            'amount',
            'purchase_order',
            'quote_item',
            'service_name',   # ✅ added
        ]


class PurchaseOrderSerializer(serializers.ModelSerializer):
    items = PurchaseOrderItemSerializer(many=True, read_only=True)
    vendor_email = serializers.EmailField(
        source='vendor.email',
        read_only=True
    )
    vendor_name = serializers.CharField(source='vendor.name', read_only=True)
    employee_name = serializers.CharField(
        source='created_by.get_full_name',
        read_only=True
    )

    class Meta:
        model = PurchaseOrder
        fields = [
            'id',
            'po_no',              # ✅ correct field
            'quote',
            'vendor',
            'vendor_email',
            'vendor_name',
            'project',
            'status',
            'issue_date',
            'sub_total',
            'total_amount',
            'created_by',
            'employee_name',
            
            'items',
        ]


class PurchaseOrderCreateSerializer(serializers.Serializer):
    quote_id = serializers.IntegerField()

    vendor_id = serializers.IntegerField(required=False, allow_null=True)
    employee_id = serializers.IntegerField(required=False, allow_null=True)

    items = serializers.ListField(
        child=serializers.DictField(),
        allow_empty=False
    )

    def validate(self, data):
        if not data.get('vendor_id') and not data.get('employee_id'):
            raise serializers.ValidationError(
                "Either vendor_id or employee_id is required."
            )

        if data.get('vendor_id') and data.get('employee_id'):
            raise serializers.ValidationError(
                "Select either vendor OR employee, not both."
            )

        return data


from rest_framework import serializers
from finances.models import VendorBill


class VendorBillSerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(source='vendor.name', read_only=True)
    po_no = serializers.CharField(source='purchase_order.po_no', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = VendorBill
        fields = [
            'id',
            'bill_no',
            'vendor',
            'vendor_name',
            'purchase_order',
            'po_no',
            'gl_account',
            'milestone',
            'bill_date',
            'due_date',
            'total_amount',
            'paid_amount',
            'balance_amount',
            'status',
            'status_display',
        ]
        read_only_fields = [
            'total_amount',
            'paid_amount',
            'balance_amount',
            'status'
        ]


class OutgoingPaymentSerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(
        source='vendor.name',
        read_only=True
    )
    bill_no = serializers.CharField(
        source='vendor_bill.bill_no',
        read_only=True
    )

    class Meta:
        model = OutgoingPayment
        fields = [
            'id',
            'vendor_bill',
            'bill_no',
            'vendor',
            'vendor_name',
            'payment_date',
            'amount',
            'payment_method',
            'reference_no',
            'created_at',
        ]
        read_only_fields = ['created_at']

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError(
                "Payment amount must be greater than zero."
            )
        return value

    def validate(self, attrs):
        bill = attrs.get("vendor_bill")
        amount = attrs.get("amount")

        if bill and amount and amount > bill.balance_amount:
            raise serializers.ValidationError({
                "amount": "Payment exceeds vendor bill balance."
            })

        return attrs

class InvoiceItemQuantityOverrideSerializer(serializers.Serializer):
    """Optional per-invoice quantity override for a quote item"""
    quote_item_id = serializers.IntegerField()
    quantity = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal('0.01')
    )

# serializers.py
from rest_framework import serializers
from .models import ProjectAttachment
from rest_framework import serializers
from .models import ProjectAttachment

class ProjectAttachmentSerializer(serializers.ModelSerializer):

    class Meta:
        model = ProjectAttachment
        fields = (
            "id",
            "project",
            "file",
            "file_name",
            "file_size",
            "file_type",
            "category",
            "uploaded_by",
            "uploaded_at",
        )
        read_only_fields = ("uploaded_by", "uploaded_at", "file_name", "file_size", "file_type")

    # In your serializer or view
    def create(self, validated_data):
        request = self.context.get("request")
        file = validated_data["file"]
        
        # DEBUG: Print upload details
        print(f"Uploading file: {file.name}")
        print(f"File size: {file.size}")
        print(f"Content type: {file.content_type}")
        
        validated_data["file_name"] = file.name
        validated_data["file_size"] = file.size
        validated_data["file_type"] = file.content_type

        if request and request.user.is_authenticated:
            validated_data["uploaded_by"] = request.user

        attachment = super().create(validated_data)
        
        # DEBUG: Print after upload
        print(f"Public ID after upload: {attachment.file.public_id}")
        print(f"URL after upload: {attachment.file.url}")
        
        return attachment



class ExpensePaymentSerializer(serializers.ModelSerializer):
    payment_method = serializers.ChoiceField(
        choices=ExpensePayment.PAYMENT_METHOD_CHOICES,
        error_messages={"invalid_choice": "\"{input}\" is not a valid payment method. Choose Cash, Bank Transfer, Check, UPI, Card or Other."},
    )
    payment_method_display = serializers.CharField(source='get_payment_method_display', read_only=True)

    class Meta:
        model = ExpensePayment
        fields = (
            'id',
            'payment_date',
            'amount',
            'payment_method',
            'payment_method_display',
            'reference_no',
            'created_at',
        )
    def validate(self, attrs):
        expense = self.context.get('expense')
        amount = attrs.get('amount')

        if expense.is_fully_paid():
            raise ValidationError({
                "amount": "This expense is already fully paid"
            })

        if amount > expense.balance_amount():
            raise ValidationError({
                "amount": "Payment exceeds expense balance"
            })

        return attrs


class ExpenseSerializer(serializers.ModelSerializer):
    total_paid = serializers.SerializerMethodField()
    balance_amount = serializers.SerializerMethodField()
    is_fully_paid = serializers.SerializerMethodField()
    payment_count = serializers.SerializerMethodField()
    payments = ExpensePaymentSerializer(many=True, read_only=True)
    freelancer_name = serializers.CharField(source='freelancer.full_name', read_only=True, default=None)
    employee_name = serializers.CharField(source='employee.get_full_name', read_only=True, default=None)
    vendor_name = serializers.CharField(source='vendor.name', read_only=True, default=None)
    milestone_name = serializers.CharField(source='milestone.name', read_only=True, default=None)
    vendor_bill_no = serializers.CharField(source='vendor_bill.bill_no', read_only=True, default=None)

    class Meta:
        model = Expense
        fields = '__all__'
        read_only_fields = (
            'expense_no',
            'created_by',
            'created_at',
            # Derived purely from payments via update_payment_status() - never
            # settable directly, or it could drift out of sync with them.
            'status',
        )

    def validate(self, attrs):
        # A linked bill / milestone must belong to the expense's own project,
        # otherwise its cost would roll up into the wrong project.
        project = attrs.get('project', getattr(self.instance, 'project', None))
        bill = attrs.get('vendor_bill')
        if bill and project:
            bill_project_id = bill.project_id or (bill.purchase_order.project_id if bill.purchase_order_id else None)
            if bill_project_id != project.pk:
                raise serializers.ValidationError({'vendor_bill': 'Linked bill must belong to the same project.'})
        milestone = attrs.get('milestone')
        if milestone and project and milestone.project_id != project.pk:
            raise serializers.ValidationError({'milestone': 'Milestone must belong to the same project.'})
        return attrs

    def get_total_paid(self, obj):
        return obj.total_paid()

    def get_balance_amount(self, obj):
        return obj.balance_amount()

    def get_is_fully_paid(self, obj):
        return obj.is_fully_paid()

    def get_payment_count(self, obj):
        return obj.payments.count()


class FinancialAuditLogSerializer(serializers.ModelSerializer):
    """Read-only - entries are written internally by the views that perform
    the actual mutation (see views._log_financial_audit), never via a
    client-facing create/update path."""

    entity_type_display = serializers.CharField(source="get_entity_type_display", read_only=True)
    action_display = serializers.CharField(source="get_action_display", read_only=True)
    performed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = FinancialAuditLog
        fields = (
            "id", "entity_type", "entity_type_display", "entity_id", "project",
            "action", "action_display", "field_name", "old_value", "new_value",
            "performed_by_name", "created_at",
        )
        read_only_fields = fields

    def get_performed_by_name(self, obj):
        user = obj.performed_by
        if not user:
            return "System"
        return getattr(user, "get_full_name", lambda: None)() or getattr(user, "username", None) or str(user)


class ProjectExpenseListSerializer(serializers.ModelSerializer):
    total_paid = serializers.SerializerMethodField()
    balance_amount = serializers.SerializerMethodField()
    is_fully_paid = serializers.SerializerMethodField()

    class Meta:
        model = Expense
        fields = (
            'id',
            'expense_no',
            'amount',
            'total_paid',
            'balance_amount',
            'is_fully_paid',
        )

    def get_total_paid(self, obj):
        return obj.total_paid()

    def get_balance_amount(self, obj):
        return obj.balance_amount()

    def get_is_fully_paid(self, obj):
        return obj.is_fully_paid()

