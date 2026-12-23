from datetime import date, time as dt_time
from decimal import Decimal
from rest_framework import serializers
from .models import (Project, ProjectBudget, BudgetLine, Milestone, ResourceAssignment, Task, Timesheet,
                      TimesheetEntry, TaskTimerLog, TaskExtraHoursRequest)
from core.models import GLAccount
from django.core.exceptions import ObjectDoesNotExist
from accounts.models import Account
from hrms_integration.models import HrmsEmployee
from client.serializers import PointOfContactSerializer

# class ProjectBudgetSerializer(serializers.ModelSerializer):
#     forecasted_profit = serializers.DecimalField(
#         max_digits=12, decimal_places=2, read_only=True
#     )

#     class Meta:
#         model = ProjectBudget
#         fields = (
#             'use_quoted_amounts',
#             'total_hours',
#             'total_budget',
#             'bills_and_expenses',
#             'currency',
#             'forecasted_profit',
#         )

#     def validate(self, data):
#         project_type = self.context.get('project_type')

#         # Quoted amounts → model will fill values
#         if data.get('use_quoted_amounts'):
#             return data

#         # Manual budget
#         if project_type == 'external':
#             # STRICT for external
#             missing = []
#             if not data.get('total_hours'):
#                 missing.append("total hours")
#             if not data.get('total_budget'):
#                 missing.append("total budget")

#             if missing:
#                 raise serializers.ValidationError(
#                     f"{', '.join(missing)} is required"
#                 )

#         # Internal → manual budget is OPTIONAL
#         return data
from django.db.models import Sum
from rest_framework import serializers
from decimal import Decimal

class BudgetLineSerializer(serializers.ModelSerializer):
    """
    One GL-Account-tagged row of a project's budget. `gl_account` is a
    PrimaryKeyRelatedField into core.GLAccount (the same Chart-of-Accounts
    table used across the app) so the frontend renders it as a searchable
    dropdown rather than free text, while still keeping the account's own
    code/id available for later mapping to another accounting platform.
    """

    # Description / GL Account / Planned Amount are the three required
    # fields on a budget line -- explicit declarations here (instead of
    # relying on the plain model-derived fields) so every missing/invalid
    # value comes back as a clear, specific message the form can show
    # inline rather than a generic DRF default.
    description = serializers.CharField(
        max_length=255,
        error_messages={
            "required": "Description is required.",
            "blank": "Description is required.",
        },
    )
    gl_account = serializers.PrimaryKeyRelatedField(
        queryset=GLAccount.objects.all(),
        error_messages={
            "required": "GL Account is required.",
            "null": "GL Account is required.",
            "does_not_exist": "Selected GL Account does not exist.",
        },
    )
    planned_amount = serializers.DecimalField(
        max_digits=15,
        decimal_places=2,
        min_value=Decimal("0.01"),
        error_messages={
            "required": "Planned amount is required.",
            "min_value": "Planned amount must be greater than 0.",
            "invalid": "Enter a valid planned amount.",
        },
    )

    gl_account_code = serializers.CharField(source='gl_account.code', read_only=True)
    gl_account_name = serializers.CharField(source='gl_account.name', read_only=True)
    gl_account_type = serializers.CharField(source='gl_account.account_type', read_only=True)
    gl_account_is_active = serializers.BooleanField(source='gl_account.is_active', read_only=True)

    # Budget vs Actual (not surfaced in the simplified Budget Line UI yet,
    # but kept available for reporting/API consumers).
    actual_amount = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    remaining_amount = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    variance = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    is_over_budget = serializers.BooleanField(read_only=True)

    class Meta:
        model = BudgetLine
        fields = (
            'id',
            'budget',
            'description',
            'gl_account',
            'gl_account_code',
            'gl_account_name',
            'gl_account_type',
            'gl_account_is_active',
            'planned_amount',
            'actual_amount',
            'remaining_amount',
            'variance',
            'is_over_budget',
            'created_at',
            'updated_at',
        )
        read_only_fields = ('id', 'budget', 'created_at', 'updated_at')

    def validate_gl_account(self, value):
        if not value.is_active:
            raise serializers.ValidationError(
                "Selected GL Account is inactive. Choose an active GL Account."
            )
        return value


class ProjectBudgetSerializer(serializers.ModelSerializer):

    quoted_amount = serializers.SerializerMethodField()
    manual_budget = serializers.DecimalField(
        source="total_budget",
        max_digits=12,
        decimal_places=2,
        read_only=True
    )
    # The actual execution/cost budget - in_house + outsourced cost from the
    # linked quote(s), with tax and profit margin excluded (unlike
    # total_budget, which mirrors the client-facing quote total_amount,
    # sub_total + tax, and therefore still includes both). This is what the
    # UI's budget/"used" stat cards should be measured against.
    cost_budget = serializers.SerializerMethodField()
    difference_from_quote = serializers.SerializerMethodField()

    billable_hours = serializers.SerializerMethodField()
    remaining_billable_hours = serializers.SerializerMethodField()

    used_budget = serializers.SerializerMethodField()
    remaining_budget = serializers.SerializerMethodField()

    profit_or_loss = serializers.SerializerMethodField()

    # 🔹 GL Account budget lines (Description / GL Account / Planned / Actual
    # / Variance) plus roll-up totals so Finance can answer "how much was
    # budgeted / spent / remaining per GL Account" without opening each line.
    lines = serializers.SerializerMethodField()
    total_planned_by_gl = serializers.SerializerMethodField()
    total_actual_by_gl = serializers.SerializerMethodField()
    total_variance_by_gl = serializers.SerializerMethodField()
    gl_accounts_over_budget = serializers.SerializerMethodField()

    class Meta:
        model = ProjectBudget
        fields = (
            "use_quoted_amounts",
            "quoted_amount",
            "manual_budget",
            "total_budget",
            "cost_budget",
            "actual_expenses",
            "forecasted_profit",
            "difference_from_quote",
            "billable_hours",
            "remaining_billable_hours",
            "used_budget",
            "remaining_budget",
            "profit_or_loss",
            "total_hours",
            "bills_and_expenses",
            "currency",
            "lines",
            "total_planned_by_gl",
            "total_actual_by_gl",
            "total_variance_by_gl",
            "gl_accounts_over_budget",
        )

    # ---------------------------
    # 🔹 Per-serialization memo. Several fields need the same lines, tasks,
    # consumed hours and timer state; without this each field re-queried
    # them (≈100 queries per project on the projects list). Uses
    # prefetched data when the caller prefetched (ProjectAPIView list).
    # ---------------------------
    def _memo(self, key, compute):
        cache = self.__dict__.setdefault("_budget_memo", {})
        if key not in cache:
            cache[key] = compute()
        return cache[key]

    @staticmethod
    def _is_prefetched(instance, name):
        return name in getattr(instance, "_prefetched_objects_cache", {})

    def _lines(self, obj):
        def load():
            if self._is_prefetched(obj, "lines"):
                lines = list(obj.lines.all())
            else:
                lines = list(obj.lines.select_related("gl_account"))
            self._attach_line_actuals(obj, lines)
            return lines
        return self._memo(("lines", obj.pk), load)

    def _project_spend(self, budget):
        """The project's cost-bearing expenses and paid vendor-bill amounts per
        GL Account (None = untagged): two grouped queries that serve both the
        line actuals and ProjectBudget.actual_expenses."""
        def load():
            from finances.models import project_vendor_bills

            project = budget.project
            expenses = dict(
                project.expenses.cost_bearing().order_by()
                .values_list("gl_account").annotate(total=Sum("amount"))
            )
            bills_paid = dict(
                project_vendor_bills(project).order_by()
                .values_list("gl_account").annotate(total=Sum("paid_amount"))
            )
            return expenses, bills_paid
        return self._memo(("spend", budget.pk), load)

    def to_representation(self, instance):
        # actual_expenses is read by three fields (directly, via forecasted_profit and via
        # the used/remaining/profit figures) - work it out once, same rules as the model.
        if instance.project_id and getattr(instance, "_actual_expenses_override", None) is None:
            expenses, bills_paid = self._project_spend(instance)
            logged = (sum((v for v in expenses.values() if v), Decimal("0")) or 0) +                 (sum((v for v in bills_paid.values() if v), Decimal("0")) or Decimal("0.00"))
            instance._actual_expenses_override = logged if logged else (instance.bills_and_expenses or 0)
        return super().to_representation(instance)

    def _attach_line_actuals(self, budget, lines):
        """Every line's actual spend (BudgetLine.actual_amount) from the grouped
        project spend instead of two queries per line."""
        if not lines or not budget.project_id:
            return
        expenses, bills_paid = self._project_spend(budget)
        for line in lines:
            line._actual_amount_override = (
                (expenses.get(line.gl_account_id) or Decimal("0.00"))
                + (bills_paid.get(line.gl_account_id) or Decimal("0.00"))
            )

    def _tasks(self, project):
        def load():
            if self._is_prefetched(project, "tasks"):
                return list(project.tasks.all())
            return list(project.tasks.select_related("assigned_to"))
        return self._memo(("tasks", project.pk), load)

    def get_lines(self, obj):
        return BudgetLineSerializer(self._lines(obj), many=True).data

    # ---------------------------
    # 🔹 GL Account budget lines — roll-ups
    # ---------------------------
    def get_total_planned_by_gl(self, obj):
        planned = [line.planned_amount for line in self._lines(obj) if line.planned_amount is not None]
        return sum(planned, Decimal("0.00")) if planned else Decimal("0.00")

    def get_total_actual_by_gl(self, obj):
        total = Decimal("0.00")
        for line in self._lines(obj):
            total += line.actual_amount
        return total

    def get_total_variance_by_gl(self, obj):
        return self.get_total_planned_by_gl(obj) - self.get_total_actual_by_gl(obj)

    def get_gl_accounts_over_budget(self, obj):
        return [
            {
                "gl_account": line.gl_account_id,
                "gl_account_code": line.gl_account.code,
                "gl_account_name": line.gl_account.name,
                "planned_amount": line.planned_amount,
                "actual_amount": line.actual_amount,
                "variance": line.variance,
            }
            for line in self._lines(obj)
            if line.is_over_budget
        ]

    # ---------------------------
    # 🔹 Quoted Revenue
    # ---------------------------
    def get_quoted_amount(self, obj):
        project = obj.project
        if project and project.created_from_quotation:
            return project.created_from_quotation.total_amount
        return None

    # ---------------------------
    # 🔹 Difference (Quoted vs Manual Budget)
    # ---------------------------
    def get_difference_from_quote(self, obj):
        project = obj.project
        if (
            project
            and project.created_from_quotation
            and obj.total_budget is not None
        ):
            return (
                project.created_from_quotation.total_amount
                - obj.total_budget
            )
        return None

    # ---------------------------
    # 🔹 Total Billable Hours
    # ---------------------------
    def get_billable_hours(self, obj):
        project = obj.project

        # obj.total_hours is kept in sync (see Quote.save()/apply_quoted_amounts)
        # with every Confirmed quote linked to this project — the quote it was
        # created from AND any follow-up/phase quotes added later — so it's
        # the authoritative figure whenever it's set.
        if obj.total_hours:
            return obj.total_hours

        if obj.use_quoted_amounts and project.created_from_quotation:
            quoted_hours = sum(
                item.quantity
                for item in project.created_from_quotation.items.all()
                if item.unit == "hours"
            )
            if quoted_hours:
                return quoted_hours

        # Neither the quote(s) nor the manual budget has hours set — fall back
        # to the sum of each task's own allocated hours so this figure isn't
        # falsely zero when the project's tasks clearly have hours allocated.
        if project:
            return sum(
                (task.allocated_hours or Decimal("0")) for task in self._tasks(project)
            )

        return Decimal("0")

    # ---------------------------
    # 🔹 Remaining Billable Hours
    # -------------------------

    # 🔹 Consumed hours for a task, including the elapsed time of a timer
    # that is actively running right now (not yet committed to a TaskTimerLog
    # row), so budget/hours figures update live while someone is tracking time.
    def _consumed_hours(self, task):
        """Task.consumed_hours, from prefetched timer logs when available."""
        if not self._is_prefetched(task, "timer_logs"):
            return task.consumed_hours
        total_seconds = 0
        for log in task.timer_logs.all():
            if not log.is_active and log.end_time is not None and log.start_time is not None:
                total_seconds += (log.end_time - log.start_time).total_seconds()
        return Decimal(total_seconds) / Decimal(3600)

    def _live_consumed_hours(self, task):
        return self._memo(("consumed", task.pk), lambda: self._compute_live_consumed_hours(task))

    def _compute_live_consumed_hours(self, task):
        consumed = self._consumed_hours(task) or Decimal("0")

        if not task.assigned_to_id:
            return consumed

        from .utils.timer import get_active_timer
        redis_task, redis_start = self._memo(("timer", task.assigned_to_id), lambda: get_active_timer(task.assigned_to_id))
        if redis_task and redis_start and int(redis_task) == task.id:
            from django.utils import timezone
            start_time = timezone.datetime.fromisoformat(
                redis_start.decode() if isinstance(redis_start, bytes) else redis_start
            )
            elapsed_seconds = (timezone.now() - start_time).total_seconds()
            consumed += Decimal(elapsed_seconds) / Decimal(3600)

        return consumed

    def get_remaining_billable_hours(self, obj):
        project = obj.project
        if not project:
            return "00:00:00"

        # 🔹 Total billable hours (manual or quoted)
        total_hours = self.get_billable_hours(obj) or Decimal("0")

        # 🔹 Sum consumed hours from tasks (including any live-running timer)
        used_hours = Decimal("0")
        for task in self._tasks(project):
            used_hours += self._live_consumed_hours(task)

        remaining_hours = total_hours - used_hours

        if remaining_hours < 0:
            remaining_hours = Decimal("0")

        # 🔥 Convert hours → total seconds
        total_seconds = int(remaining_hours * Decimal("3600"))

        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60

        return f"{hours:02}:{minutes:02}:{seconds:02}"


    # ---------------------------
    # 🔹 Cost Budget (execution budget, tax/profit excluded)
    # ---------------------------
    def get_cost_budget(self, obj):
        return obj.cost_budget

    # ---------------------------
    # 🔹 Used Budget (Actual Cost) — labor cost (live hours × rate) plus any
    # real logged expenses, so this, Remaining Budget and Profit/Loss all
    # agree on what "actual cost" means instead of each using a different
    # basis (which made Total ≠ Used + Remaining in the UI).
    # ---------------------------
    def _total_actual_cost(self, obj):
        return self._memo(("actual_cost", obj.pk), lambda: self._compute_total_actual_cost(obj))

    def _compute_total_actual_cost(self, obj):
        project = obj.project
        labor_cost = Decimal("0.00")

        if project:
            for task in self._tasks(project):
                if not task.assigned_to:
                    continue

                hourly_rate = task.assigned_to.charges_per_hour or Decimal("0")
                labor_cost += self._live_consumed_hours(task) * hourly_rate

        real_expenses = Decimal(obj.actual_expenses or 0)
        return (labor_cost + real_expenses).quantize(Decimal("0.01"))

    def get_used_budget(self, obj):
        if not obj.project:
            return Decimal("0.00")
        return self._total_actual_cost(obj)


    # ---------------------------
    # 🔹 Remaining Budget - measured against cost_budget (tax/profit
    # excluded), the same basis _total_actual_cost() is on, rather than
    # total_budget (which still includes both) so this isn't an
    # apples-to-oranges subtraction.
    # ---------------------------
    def get_remaining_budget(self, obj):
        return self.get_cost_budget(obj) - self._total_actual_cost(obj)

    # ---------------------------
    # 🔹 Profit or Loss (REAL LOGIC)
    # Revenue - Actual Cost
    # ---------------------------
    def get_profit_or_loss(self, obj):
        project = obj.project

        if not project or not project.created_from_quotation:
            return None

        quoted_amount = project.created_from_quotation.total_amount
        used_budget = self._total_actual_cost(obj)

        return quoted_amount - used_budget


    
from django.core.exceptions import ObjectDoesNotExist, ValidationError as DjangoValidationError


class MilestoneSerializer(serializers.ModelSerializer):
    """
    A Fixed Budget project's phase. Actual cost / billing / payment status
    are read-only, derived properties on the model (from finances.Expense
    and finances.Invoice linked to this milestone) - never stored, per the
    "derive, do not store calculated values" requirement.
    """

    status_display = serializers.CharField(source='get_status_display', read_only=True)

    # Actual cost = resource_cost (assigned cost of the milestone's resources) + expenses_amount + bills_amount.
    resource_cost = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    expenses_amount = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    bills_amount = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    expense_cost = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    actual_cost = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    # Profit (billing amount - actual cost) and its % of the billing amount.
    margin = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    margin_percent = serializers.DecimalField(max_digits=9, decimal_places=2, read_only=True, allow_null=True)
    quotation_amount = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    billed_amount = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    billed_base_amount = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    budget_utilization_percent = serializers.DecimalField(max_digits=9, decimal_places=2, read_only=True)
    billing_percent = serializers.DecimalField(max_digits=9, decimal_places=2, read_only=True)
    remaining_budget = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    remaining_billable_amount = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)

    # Entered as percentages; budget_amount / billing_amount are derived from them.
    budget_percent = serializers.DecimalField(
        max_digits=6, decimal_places=2, required=False,
        min_value=Decimal("0"), max_value=Decimal("100")
    )
    bill_percent = serializers.DecimalField(
        max_digits=6, decimal_places=2, required=False,
        min_value=Decimal("0"), max_value=Decimal("100")
    )
    project_budget_base = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    quotation_base = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    tax_percentage = serializers.DecimalField(max_digits=5, decimal_places=2, read_only=True)
    received_amount = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    outstanding_amount = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    billing_status = serializers.CharField(read_only=True)
    payment_status = serializers.CharField(read_only=True)

    created_by_name = serializers.SerializerMethodField()
    updated_by_name = serializers.SerializerMethodField()
    # Who works on it (Resources tab, removed ones left out): [{name, type}].
    assigned_resources = serializers.SerializerMethodField()

    # Write-only escape hatch for Section 11's "unless explicitly allowed" -
    # never persisted, just relaxes the contract-value cap for this save.
    override_budget_check = serializers.BooleanField(write_only=True, required=False, default=False)

    class Meta:
        model = Milestone
        fields = (
            'id',
            'project',
            'name',
            'description',
            'sequence',
            'planned_start_date',
            'planned_end_date',
            'completion_percent',
            'budget_amount',
            'billing_amount',
            'status',
            'status_display',
            'is_active',
            'resource_cost',
            'expenses_amount',
            'bills_amount',
            'expense_cost',
            'actual_cost',
            'margin',
            'margin_percent',
            'quotation_amount',
            'billed_amount',
            'billed_base_amount',
            'budget_utilization_percent',
            'billing_percent',
            'remaining_budget',
            'remaining_billable_amount',
            'budget_percent',
            'bill_percent',
            'project_budget_base',
            'quotation_base',
            'tax_percentage',
            'received_amount',
            'outstanding_amount',
            'billing_status',
            'payment_status',
            'created_at',
            'updated_at',
            'created_by_name',
            'updated_by_name',
            'assigned_resources',
            'override_budget_check',
        )
        read_only_fields = ('id', 'project', 'created_at', 'updated_at')

    def get_assigned_resources(self, obj):
        if not obj.pk:
            return []
        from hrms_integration.external_api import resource_identities, resource_identity
        rows = list(obj.resource_assignments.filter(is_active=True).exclude(status='removed').order_by('start_date', 'id'))
        identities = resource_identities(rows)
        return [
            {"name": resource_identity(a, identities)[1] or a.get_resource_type_display(),
             "type": a.resource_type, "status": a.status}
            for a in rows
        ]

    def get_created_by_name(self, obj):
        return obj.created_by.get_full_name() if obj.created_by else None

    def get_updated_by_name(self, obj):
        return obj.updated_by.get_full_name() if obj.updated_by else None

    def _apply_percentages(self, validated_data, project, exclude_pk=None):
        """Turn budget_percent / bill_percent into amounts, and keep the
        milestones of a project within 100% of the budget and quotation."""
        budget_percent = validated_data.pop('budget_percent', None)
        bill_percent = validated_data.pop('bill_percent', None)
        others = project.milestones.filter(is_active=True).exclude(pk=exclude_pk)
        errors = {}

        # 0% needs no base: a project without a user budget / quotation can still have milestones
        # (the form always sends both percentages, blank = 0). The stored amount is then left as it
        # is (0 on a new milestone), so editing never wipes an older milestone's amount.
        if budget_percent is not None:
            base = Milestone.project_budget_base_for(project)
            if not base and not budget_percent:
                pass
            elif not base:
                errors['budget_percent'] = "Project has no user budget to take a percentage of."
            else:
                amount = (base * budget_percent / Decimal("100")).quantize(Decimal("0.01"))
                used = others.aggregate(total=Sum('budget_amount'))['total'] or Decimal("0.00")
                if used + amount > base:
                    errors['budget_percent'] = (
                        f"Milestone budgets would total {((used + amount) / base * 100):.2f}% "
                        f"of the user budget (max 100%)."
                    )
                validated_data['budget_amount'] = amount

        if bill_percent is not None:
            base = Milestone.quotation_base_for(project)
            if not base and not bill_percent:
                pass
            elif not base:
                errors['bill_percent'] = "Project has no quotation amount to take a percentage of."
            else:
                amount = (base * bill_percent / Decimal("100")).quantize(Decimal("0.01"))
                used = others.aggregate(total=Sum('billing_amount'))['total'] or Decimal("0.00")
                if used + amount > base:
                    errors['bill_percent'] = (
                        f"Milestone bill amounts would total {((used + amount) / base * 100):.2f}% "
                        f"of the quotation (max 100%)."
                    )
                validated_data['billing_amount'] = amount

        if errors:
            raise serializers.ValidationError(errors)
        return validated_data

    def _check_sequence(self, validated_data, project, exclude_pk=None):
        """Each active milestone of a project needs its own sequence number."""
        sequence = validated_data.get('sequence')
        if sequence is None:
            return
        clash = project.milestones.filter(is_active=True, sequence=sequence).exclude(pk=exclude_pk).first()
        if clash:
            raise serializers.ValidationError(
                {'sequence': f"Sequence {sequence} is already used by \"{clash.name}\"."}
            )

    def create(self, validated_data):
        override = validated_data.pop('override_budget_check', False)
        self._check_sequence(validated_data, validated_data['project'])
        self._apply_percentages(validated_data, validated_data['project'])
        instance = Milestone(**validated_data)
        instance._allow_budget_override = override
        instance.save()
        return instance

    def update(self, instance, validated_data):
        override = validated_data.pop('override_budget_check', False)
        # Only when it changes, so older duplicates can still be edited (and renumbered)
        if validated_data.get('sequence', instance.sequence) != instance.sequence:
            self._check_sequence(validated_data, instance.project, exclude_pk=instance.pk)
        self._apply_percentages(validated_data, instance.project, exclude_pk=instance.pk)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance._allow_budget_override = override
        instance.save()
        return instance


class ResourceAssignmentSerializer(serializers.ModelSerializer):
    """
    A resource (employee, freelancer or vendor) staffed on a T&M project, or
    on a Fixed Budget milestone (`milestone` set). Monthly Cost / Monthly
    Billing are derived (cost_rate/billing_rate x working_hours); for a
    milestone, `assigned_cost` (cost_amount, else cost_rate x working_hours)
    is the resource cost. Nothing here reads timers or timesheets.
    """

    resource_type_display = serializers.CharField(source='get_resource_type_display', read_only=True)
    status_display = serializers.CharField(source='get_status_display', read_only=True)
    resource_name = serializers.CharField(read_only=True)
    monthly_cost = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    monthly_billing = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    assigned_cost = serializers.DecimalField(max_digits=15, decimal_places=2, read_only=True)
    is_cost_overridden = serializers.BooleanField(read_only=True)
    milestone_name = serializers.CharField(source='milestone.name', read_only=True, default=None)
    # Defaults to the milestone's planned start (or today) when omitted - see validate().
    start_date = serializers.DateField(required=False)

    created_by_name = serializers.SerializerMethodField()
    updated_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ResourceAssignment
        fields = (
            'id',
            'project',
            'milestone',
            'milestone_name',
            'resource_type',
            'resource_type_display',
            'resource_id',
            'external_name',
            'resource_name',
            'role',
            'start_date',
            'end_date',
            'cost_rate',
            'billing_rate',
            'cost_amount',
            'assigned_cost',
            'is_cost_overridden',
            'allocation_percent',
            'working_hours',
            'status',
            'status_display',
            'is_active',
            'monthly_cost',
            'monthly_billing',
            'created_at',
            'updated_at',
            'created_by_name',
            'updated_by_name',
        )
        read_only_fields = ('id', 'project', 'created_at', 'updated_at')

    def get_created_by_name(self, obj):
        return obj.created_by.get_full_name() if obj.created_by else None

    def get_updated_by_name(self, obj):
        return obj.updated_by.get_full_name() if obj.updated_by else None

    def validate(self, data):
        resource_type = data.get('resource_type', getattr(self.instance, 'resource_type', None))
        resource_id = data.get('resource_id', getattr(self.instance, 'resource_id', None))

        project = self.context.get('project') or getattr(self.instance, 'project', None)
        milestone = data.get('milestone', getattr(self.instance, 'milestone', None))
        if milestone and project and milestone.project_id != project.pk:
            raise serializers.ValidationError({"milestone": "Milestone must belong to this project."})
        # Fixed Budget client projects cost each resource in its milestone's Actual Cost, so each one
        # needs a milestone. Internal projects may also staff the project itself (no milestone) -
        # still counted in the project's Actual Cost.
        if project and project.engagement_type == 'fixed' and not project.is_internal and not milestone:
            raise serializers.ValidationError({"milestone": "Select the milestone this resource works on."})
        if resource_type == 'external':
            name = data.get('external_name', getattr(self.instance, 'external_name', ''))
            if not (name or '').strip():
                raise serializers.ValidationError({"external_name": "Enter the external resource's name."})
            data['resource_id'] = None
        elif not resource_id:
            raise serializers.ValidationError({"resource_id": "Select a resource."})
        if not self.instance and not data.get('start_date'):
            data['start_date'] = (milestone.planned_start_date if milestone else None) or date.today()
        # New assignments need an end date (older ones without one can still be edited).
        if not self.instance and not data.get('end_date'):
            raise serializers.ValidationError({"end_date": "End date is required."})

        if resource_type and resource_id:
            if resource_type == 'employee':
                if not Account.objects.filter(pk=resource_id).exists():
                    raise serializers.ValidationError({"resource_id": "No employee found with this ID."})
                # New assignments only for employees still active in AIRA HRMS; an existing one can
                # still be edited (e.g. marked Completed) after the person has left.
                person_changed = (
                    not self.instance or self.instance.resource_type != 'employee'
                    or self.instance.resource_id != resource_id
                )
                from .resource_service import employee_can_be_assigned
                if person_changed and not employee_can_be_assigned(resource_id):
                    raise serializers.ValidationError(
                        {"resource_id": "This employee isn't active in AIRA HRMS, so they can't get new assignments."})
            elif resource_type == 'vendor':
                from accounts.models import Vendor
                if not Vendor.objects.filter(pk=resource_id).exists():
                    raise serializers.ValidationError({"resource_id": "No vendor found with this ID."})
            else:
                # Freelancers are their own model (freelancer_onboarding.Freelancer),
                # not an accounts.Vendor row - matches ProjectPOCOptionsAPIView,
                # which already sources its freelancer picker options from there.
                from freelancer_onboarding.models import Freelancer
                if not Freelancer.objects.filter(pk=resource_id).exists():
                    raise serializers.ValidationError({"resource_id": "No freelancer found with this ID."})

        # An assignment whose period is over is Completed (Project/status_automation.py).
        from .status_automation import assignment_has_ended
        if assignment_has_ended(data.get('end_date', getattr(self.instance, 'end_date', None)),
                                data.get('status', getattr(self.instance, 'status', 'active'))):
            data['status'] = 'completed'

        # One open assignment per person per milestone (or project level) for any period.
        status_value = data.get('status', getattr(self.instance, 'status', 'active'))
        if project and resource_type and status_value in ('active', 'on_hold'):
            from .resource_service import fmt_date, overlapping_assignment
            existing = overlapping_assignment(
                project, resource_type, data.get('resource_id', resource_id),
                data.get('external_name', getattr(self.instance, 'external_name', '')),
                milestone.pk if milestone else None,
                data.get('start_date', getattr(self.instance, 'start_date', None)),
                data.get('end_date', getattr(self.instance, 'end_date', None)),
                exclude_id=self.instance.pk if self.instance else None,
            )
            if existing:
                where = f"milestone {existing.milestone.name}" if existing.milestone_id else "this project"
                raise serializers.ValidationError({"non_field_errors": [
                    f"This resource is already assigned to {where} from {fmt_date(existing.start_date)} to "
                    f"{fmt_date(existing.end_date) or 'ongoing'}. Edit that assignment, or pick dates that "
                    "don't overlap."
                ]})

        return data


class ProjectCreateSerializer(serializers.ModelSerializer):
    budget = ProjectBudgetSerializer(required=False)
    # Internal projects only: the Approved Internal Budget (stored as ProjectBudget.total_budget).
    approved_budget = serializers.DecimalField(
        max_digits=12, decimal_places=2, required=False, write_only=True, min_value=Decimal("0"),
    )

    class Meta:
        model = Project
        fields = (
            'status',
            'project_no',
            'project_code',
            'project_name',
            'project_type',
            # Client project (from a quotation) or Internal project (no quotation) - see Project.
            'project_category',
            'department',
            'description',
            'currency',
            'approved_budget',
            'client',
            'start_date',
            'end_date',
            'project_manager',
            'call_center',
            'profit_center',
            'gl_account',
            'poc_type',
            'poc_id',
            'client_poc',
            'created_from_quotation',
            'budget',
            # Project Financial Management: engagement/billing model.
            # engagement_type is a DIFFERENT axis from project_type
            # (internal/external) above.
            'engagement_type',
            'contract_value',
            'payment_terms',
            'billing_frequency',
            'monthly_billing_amount',
            'monthly_budget',
            # Project Contract: a slice of the Contract Value for this
            # project. remaining_amount is read-only - it's always derived,
            # never accepted as input (see validate() below).
            'project_percentage',
            'project_amount',
            'remaining_amount',
        )
        extra_kwargs = {
            'client': {'required': False},
            'remaining_amount': {'read_only': True},
            # Optional on input: a project created from a quote takes the
            # quote's dates when none are sent (see validate()).
            'start_date': {'required': False},
            'end_date': {'required': False},
        }
    def get_fields(self):
        fields = super().get_fields()

        # Safely determine project_type
        project_type = None

        if hasattr(self, 'initial_data'):
            project_type = self.initial_data.get('project_type')
        elif self.instance:
            project_type = getattr(self.instance, 'project_type', None)

        fields['budget'] = ProjectBudgetSerializer(
            required=False,
            context={'project_type': project_type}
        )
        return fields


    def validate(self, data):
        project_type = data.get('project_type')
        quotation = data.get('created_from_quotation')
        budget = data.get('budget')

        # 🔹 Dates from the quote: Date of Issue -> Start Date, End Date
        # (Quote.due_date) -> End Date. Only fills what wasn't sent, and only
        # on create - after that the project keeps its own dates, so editing
        # the quote later never overwrites them.
        if not self.instance and quotation:
            if not data.get('start_date') and quotation.date_of_issue:
                data['start_date'] = quotation.date_of_issue
            if not data.get('end_date') and quotation.due_date:
                data['end_date'] = quotation.due_date

        start_date = data.get('start_date') or getattr(self.instance, 'start_date', None)
        end_date = data.get('end_date') or getattr(self.instance, 'end_date', None)

        if not self.instance:
            missing = {
                field: "This field is required."
                for field in ('start_date', 'end_date') if not data.get(field)
            }
            if missing:
                raise serializers.ValidationError(missing)

        # 🔒 Common date validation
        if start_date and end_date and end_date < start_date:
            raise serializers.ValidationError(
                "End date cannot be before start date."
            )

        # 🔒 Clients & KYC: a project can only be created for a client whose KYC/onboarding
        # is fully approved. This is the one real enforcement point - the frontend's
        # ?ready_only=1 client-dropdown filter is just UX around this, not the gate itself.
        client = data.get('client')
        if client is not None and not client.is_project_ready:
            raise serializers.ValidationError({
                "client": "This client is not yet approved for project creation."
            })

        # 🔹 Client POC must be a contact of the project's client. Changing the client without
        # choosing a new contact clears the old one (it belongs to the previous client).
        if 'client' in data or 'client_poc' in data:
            project_client = data['client'] if 'client' in data else getattr(self.instance, 'client', None)
            poc = data['client_poc'] if 'client_poc' in data else getattr(self.instance, 'client_poc', None)
            if poc is not None and (project_client is None or poc.company_id != project_client.pk):
                if 'client_poc' in data:
                    raise serializers.ValidationError({"client_poc": "Choose a contact of the selected client."})
                data['client_poc'] = None

        # =============================
        # 🔹 INTERNAL PROJECT (project_category='internal') - its own rules; the client /
        # quotation rules below are for client projects and are not changed.
        # =============================
        category = data.get('project_category') or getattr(self.instance, 'project_category', None) or 'client'
        if self.instance is not None and 'project_category' in data and data['project_category'] != self.instance.project_category:
            raise serializers.ValidationError({"project_category": "A project's category can't be changed."})
        if category == 'internal':
            return self._validate_internal(data)

        # =============================
        # 🔹 PROJECT FINANCIAL MANAGEMENT: engagement type
        # =============================
        engagement_type = data.get('engagement_type') or getattr(self.instance, 'engagement_type', 'fixed')

        if engagement_type == 'fixed':
            contract_value = data.get('contract_value', getattr(self.instance, 'contract_value', None))
            if contract_value is None:
                raise serializers.ValidationError({
                    "contract_value": "Contract value is required for Fixed Budget / Milestone-Based projects."
                })

            # =============================
            # 🔹 PROJECT CONTRACT: Project % / Project Amount / Remaining Amount
            # Exactly one of Project %/Project Amount drives the calculation
            # per request - whichever the client actually sent. Project
            # Amount wins if both arrive together, since it's the more
            # precise (rupee) figure; Project % is then re-derived from it so
            # the two never disagree. Remaining Amount is always derived,
            # never accepted as input.
            # =============================
            project_amount = data.get('project_amount', None)
            project_percentage = data.get('project_percentage', None)
            has_amount = project_amount is not None
            has_percentage = project_percentage is not None

            if not has_amount and not has_percentage and self.instance is not None:
                # Neither sent in this request (e.g. a PATCH that only
                # changes contract_value) - re-derive from whatever the
                # project already had, so the three fields stay in sync.
                project_amount = self.instance.project_amount
                project_percentage = self.instance.project_percentage
                has_amount = project_amount is not None
                has_percentage = project_percentage is not None

            if has_amount or has_percentage:
                contract_value = Decimal(contract_value)
                if contract_value <= 0:
                    raise serializers.ValidationError({
                        "project_amount": "Contract Value must be greater than 0 before setting Project % or Project Amount."
                    })

                if has_amount:
                    project_amount = Decimal(str(project_amount))
                    if project_amount < 0:
                        raise serializers.ValidationError({
                            "project_amount": "Project Amount cannot be negative."
                        })
                    if project_amount > contract_value:
                        raise serializers.ValidationError({
                            "project_amount": "Project Amount cannot be greater than Contract Value."
                        })
                    project_percentage = (project_amount / contract_value * Decimal('100')).quantize(Decimal('0.01'))
                else:
                    project_percentage = Decimal(str(project_percentage))
                    if project_percentage < 0 or project_percentage > 100:
                        raise serializers.ValidationError({
                            "project_percentage": "Project % must be between 0 and 100."
                        })
                    project_amount = (contract_value * project_percentage / Decimal('100')).quantize(Decimal('0.01'))

                remaining_amount = (contract_value - project_amount).quantize(Decimal('0.01'))
                if remaining_amount < 0:
                    raise serializers.ValidationError({
                        "project_amount": "Remaining Amount cannot be negative."
                    })

                data['project_amount'] = project_amount
                data['project_percentage'] = project_percentage
                data['remaining_amount'] = remaining_amount
        elif engagement_type == 'time_and_material':
            monthly_billing_amount = data.get(
                'monthly_billing_amount', getattr(self.instance, 'monthly_billing_amount', None)
            )
            if monthly_billing_amount is None:
                raise serializers.ValidationError({
                    "monthly_billing_amount": "Monthly billing amount is required for Time & Material projects."
                })

        # =============================
        # 🔹 INTERNAL PROJECT
        # =============================
        if project_type == 'internal':

            # Quotation should not be used
            if quotation:
                raise serializers.ValidationError({
                    "created_from_quotation": (
                        "Quotation is not applicable for internal projects."
                    )
                })

            # Budget is OPTIONAL, but must be MANUAL if provided
            if budget and budget.get('use_quoted_amounts'):
                raise serializers.ValidationError({
                    "budget": {
                        "use_quoted_amounts": (
                            "Internal projects cannot use quoted amounts."
                        )
                    }
                })

            return data

        # =============================
        # 🔹 EXTERNAL PROJECT
        # =============================
        if project_type == 'external':

            # 1️⃣ Quotation is mandatory
            if not quotation:
                raise serializers.ValidationError({
                    "created_from_quotation": (
                        "Quotation is required for external projects."
                    )
                })

            # 2️⃣ Budget is mandatory
            if not budget:
                raise serializers.ValidationError({
                    "budget": "Budget is required for external projects."
                })

            # 3️⃣ Quotation status validation
            invalid_statuses = ['Rejected', 'Cancelled', 'Closed']
            if quotation.status in invalid_statuses:
                raise serializers.ValidationError({
                    "created_from_quotation": (
                        f"Project cannot be created because the quotation is {quotation.status}."
                    )
                })

            if quotation.status != 'Confirmed':
                raise serializers.ValidationError({
                    "created_from_quotation": (
                        "Project can only be created from a Confirmed quotation."
                    )
                })

            # 4️⃣ Prevent duplicate project creation
            if Project.objects.filter(created_from_quotation=quotation).exists():
                raise serializers.ValidationError({
                    "created_from_quotation": (
                        "A project already exists for this quotation."
                    )
                })

        return data

    def to_internal_value(self, data):
        # An internal project's type is always 'internal' - the form needn't send it.
        if self.instance is None and hasattr(data, 'get') and data.get('project_category') == 'internal' \
                and not data.get('project_type'):
            data = data.copy() if hasattr(data, 'copy') else dict(data)
            data['project_type'] = 'internal'
        return super().to_internal_value(data)

    def _validate_internal(self, data):
        """Internal project: no quotation, contract value or client billing; milestone-based
        (engagement 'fixed'); needs a department, a project manager and an approved budget."""
        creating = self.instance is None
        errors = {}
        if data.get('created_from_quotation') or getattr(self.instance, 'created_from_quotation_id', None):
            errors['created_from_quotation'] = "Internal projects are not created from a quotation."
        engagement = data.get('engagement_type')
        if engagement and engagement != 'fixed':
            errors['engagement_type'] = "Internal projects are milestone-based - Time & Material billing doesn't apply."
        if 'department' in data:
            data['department'] = (data.get('department') or '').strip()
        if ('department' in data or creating) and not data.get('department'):
            errors['department'] = "Enter the department."
        if ('project_manager' in data or creating) and not data.get('project_manager'):
            errors['project_manager'] = "Select the project manager."
        if 'approved_budget' in data or creating:
            budget = data.get('approved_budget')
            if budget is None or budget <= 0:
                errors['approved_budget'] = "Enter the approved internal budget (more than 0)."
        if errors:
            raise serializers.ValidationError(errors)

        if creating:
            data['project_type'] = 'internal'
            data['engagement_type'] = 'fixed'
        data.pop('budget', None)  # the budget comes from approved_budget
        return data

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if instance.is_internal:
            budget = getattr(instance, 'budget', None) if instance.pk else None
            data['approved_budget'] = budget.total_budget if budget else None
        return data

    def update(self, instance, validated_data):
        approved_budget = validated_data.pop('approved_budget', None)
        project = super().update(instance, validated_data)
        if project.is_internal:
            budget, _ = ProjectBudget.objects.get_or_create(project=project)
            if approved_budget is not None:
                budget.total_budget = approved_budget
            budget.use_quoted_amounts = False
            budget.currency = project.currency
            budget.save()
        return project

    def create(self, validated_data):
        approved_budget = validated_data.pop('approved_budget', None)
        if validated_data.get('project_category') == 'internal':
            validated_data.pop('budget', None)
            project = Project.objects.create(**validated_data)
            ProjectBudget.objects.create(
                project=project, use_quoted_amounts=False, total_budget=approved_budget,
                currency=project.currency,
            )
            return project

        budget_data = validated_data.pop('budget', None)

        project = Project.objects.create(**validated_data)

        # 🔹 Create budget only if provided
        if budget_data:
            # Section (Project Types / Financial Management): when the
            # Budget Settings tab isn't used to set an explicit total_budget
            # (e.g. the admin Projects page hides that tab entirely), fall
            # back to the engagement-type figure the user DID enter on the
            # Project Settings tab - contract_value for Fixed, monthly
            # billing amount for T&M - so ProjectBudget.total_budget (which
            # the Projects list card and Budget health tab both read from)
            # isn't silently left at 0.
            if not budget_data.get('total_budget'):
                if project.engagement_type == 'fixed' and project.contract_value:
                    budget_data['total_budget'] = project.contract_value
                elif project.engagement_type == 'time_and_material' and project.monthly_billing_amount:
                    budget_data['total_budget'] = project.monthly_billing_amount

            budget = ProjectBudget.objects.create(
                project=project,
                **budget_data
            )

            # Apply quoted amounts if selected
            if budget.use_quoted_amounts:
                try:
                    budget.apply_quoted_amounts()
                    budget.save()
                except DjangoValidationError as e:
                    raise serializers.ValidationError({"budget": e.messages})

        return project



from finances.serializers import InvoiceListSerializer
class ProjectListSerializer(serializers.ModelSerializer):
    budget = serializers.SerializerMethodField()
    invoices = serializers.SerializerMethodField()
    company_name = serializers.CharField(
        source='client.company_name',
        read_only=True
    )
    contacts=serializers.SerializerMethodField()
    client_poc_name = serializers.CharField(source='client_poc.poc_name', read_only=True, default=None)
    call_center_name = serializers.CharField(source='call_center.name', read_only=True, default=None)
    profit_center_name = serializers.CharField(source='profit_center.name', read_only=True, default=None)
    gl_account_name = serializers.CharField(source='gl_account.name', read_only=True, default=None)
    gl_account_code = serializers.CharField(source='gl_account.code', read_only=True, default=None)
    project_manager_name = serializers.SerializerMethodField()
    approved_budget = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = (
            'project_no',
            'project_code',
            'project_name',
            'project_type',
            'project_category',
            'department',
            'description',
            'currency',
            'project_manager',
            'project_manager_name',
            'approved_budget',
            'status',
            'start_date',
            'end_date',
            'budget',
            'invoices',
            'client',
            'company_name',
            'client_poc',
            'client_poc_name',
            'contacts',
            'call_center',
            'call_center_name',
            'profit_center',
            'profit_center_name',
            'gl_account',
            'gl_account_name',
            'gl_account_code',
            'created_from_quotation',
            'engagement_type',
            'contract_value',
            'payment_terms',
            'billing_frequency',
            'monthly_billing_amount',
            'monthly_budget',
            'project_percentage',
            'project_amount',
            'remaining_amount',
        )

    def get_project_manager_name(self, obj):
        pm = obj.project_manager
        if not pm:
            return None
        return getattr(pm, 'display_name', None) or pm.get_full_name() or pm.username

    def get_approved_budget(self, obj):
        """Internal projects' Approved Internal Budget (None for client projects)."""
        if not obj.is_internal:
            return None
        try:
            return obj.budget.total_budget
        except ObjectDoesNotExist:
            return None

    def get_budget(self, obj):
        try:
            return ProjectBudgetSerializer(obj.budget).data
        except ObjectDoesNotExist:
            return None
    def get_invoices(self, obj):
        invoices = list(obj.invoice_set.all())  # uses the list view's prefetch

        if not invoices:
            return []

        return InvoiceListSerializer(invoices, many=True).data
    def get_contacts(self, obj):
        """Get all POCs (contacts) for the project's client company"""
        if not obj.client:
            return []
        
        pocs = obj.client.pocs.all()
        return PointOfContactSerializer(pocs, many=True).data
    

# Due time given to a task created or edited without one: the end of its due date.
DEFAULT_TASK_DUE_TIME = dt_time(23, 59)


class OptionalTimeField(serializers.TimeField):
    """Optional time: blank ('' / spaces) means "not given" (None) instead of a format error."""

    def validate_empty_values(self, data):
        if isinstance(data, str) and not data.strip():
            data = None
        return super().validate_empty_values(data)


class TaskSerializer(serializers.ModelSerializer):
    # End date maps to the existing due_date column for backwards-compatible data.
    end_date = serializers.DateField(source="due_date", required=False, allow_null=True)
    # due_date = serializers.DateField(required=True)
    created_by = serializers.SerializerMethodField(read_only=True)
    modified_by = serializers.SerializerMethodField(read_only=True)
    assigned_to = serializers.PrimaryKeyRelatedField(
        queryset=Account.objects.all(),
        required=False,
        allow_null=True
    )
    # Assign by the user's registered email instead of `assigned_to` (resolved in validate);
    # read back as the assignee's stored email.
    assigned_to_email = serializers.EmailField(required=False, allow_blank=True)
    # Optional: empty / null gets DEFAULT_TASK_DUE_TIME in validate().
    due_time = OptionalTimeField(required=False, allow_null=True)
    assigned_by = serializers.SerializerMethodField(read_only=True)
    # Overdue state set by the scheduler (Project/overdue.py) - read only.
    is_overdue = serializers.SerializerMethodField(read_only=True)
    deadline = serializers.SerializerMethodField(read_only=True)
    overdue_at = serializers.DateTimeField(read_only=True)
    overdue_notified_at = serializers.DateTimeField(read_only=True)
    overdue_email_status = serializers.CharField(read_only=True)
    overdue_email_sent_at = serializers.DateTimeField(read_only=True)
    hrms_employee = serializers.PrimaryKeyRelatedField(
        source='assigned_hrms_employee',
        queryset=HrmsEmployee.objects.filter(is_active_in_hrms=True),
        required=False,
        allow_null=True
    )
    project = serializers.PrimaryKeyRelatedField(
        queryset=Project.objects.all(),
        required=True
    )
    project_name = serializers.SerializerMethodField(read_only=True)
    milestone = serializers.PrimaryKeyRelatedField(
        queryset=Milestone.objects.filter(is_active=True),
        required=False,
        allow_null=True
    )
    milestone_name = serializers.SerializerMethodField(read_only=True)
    # Assign a freelancer instead of an employee (freelancer_onboarding.Freelancer id).
    # Stored as a FreelancerTaskAssignment - Task.assigned_to stays employee-only.
    # Omit to leave unchanged, null to unassign.
    freelancer = serializers.IntegerField(write_only=True, required=False, allow_null=True)
    assigned_freelancer = serializers.SerializerMethodField(read_only=True)
    consumed_hours = serializers.SerializerMethodField(read_only=True)
    remaining_hours = serializers.SerializerMethodField(read_only=True)
    allocated_formatted = serializers.SerializerMethodField(read_only=True)
    consumed_formatted = serializers.SerializerMethodField(read_only=True)
    remaining_formatted_hms = serializers.SerializerMethodField(read_only=True)
    needs_extra_hours = serializers.SerializerMethodField(read_only=True)
    total_seconds = serializers.SerializerMethodField(read_only=True)
    running = serializers.SerializerMethodField(read_only=True)
    started_at = serializers.SerializerMethodField(read_only=True)
    is_stopped = serializers.SerializerMethodField(read_only=True)
    stop_reason = serializers.SerializerMethodField(read_only=True)
    stopped_at = serializers.SerializerMethodField(read_only=True)
    remaining_seconds = serializers.SerializerMethodField(read_only=True)
    remaining_formatted = serializers.SerializerMethodField(read_only=True)
    exceeded_by_seconds = serializers.SerializerMethodField(read_only=True)
    exceeded_formatted = serializers.SerializerMethodField(read_only=True)
    has_extra_hours_request = serializers.SerializerMethodField(read_only=True)
    # has_pending_extra_hours_request = serializers.SerializerMethodField(read_only=True)
    # has_approved_extra_hours_request = serializers.SerializerMethodField(read_only=True)
    # Who it's assigned to, for lists: the AIRA HRMS name / employee ID when known, else the
    # account or freelancer name.
    assignee_name = serializers.SerializerMethodField(read_only=True)
    assignee_code = serializers.SerializerMethodField(read_only=True)
    # Time & Material tasks: allocated hours (required), timers, consumed time. Milestone-based
    # (Fixed Budget / internal) tasks: no time tracking - allocated hours stay 0 (see validate).
    allocated_hours = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, min_value=Decimal("0"))
    time_tracked = serializers.SerializerMethodField(read_only=True)
    project_engagement_type = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = Task
        fields = [
            "id",
            "title",
            "description",
            "assignee_name",
            "assignee_code",
            "time_tracked",
            "project_engagement_type",
            "status",
            "allocated_hours",
            "allocated_formatted",
            "consumed_hours",
            "remaining_hours",
            "consumed_formatted",
            "remaining_formatted_hms",
            "assigned_to",
            "hrms_employee",
            "freelancer",
            "assigned_freelancer",
            "project",
            "project_name",
            "milestone",
            "milestone_name",
            "created_by",
            "modified_by",
            "start_date",
            "end_date",
            "due_date",
            "due_time",
            "deadline",
            "assigned_to_email",
            "assigned_by",
            "is_overdue",
            "overdue_at",
            "overdue_notified_at",
            "overdue_email_status",
            "overdue_email_sent_at",
            "needs_extra_hours",
            "total_seconds",
            "running",
            "started_at",
            "is_stopped",
            "stop_reason",
            "stopped_at",
            "remaining_seconds",
            "remaining_formatted",
            "exceeded_by_seconds",
            "exceeded_formatted",
            "has_extra_hours_request",
           
            # "is_extra_hours_requested"
        ]
        read_only_fields = [
            "created_by",
            "modified_by",
            "consumed_hours",
            "remaining_hours",
            "allocated_formatted",
            "has_extra_hours_request",
            "needs_extra_hours",
            "total_seconds",
            "running",
            "started_at",
            "is_stopped",
            "stop_reason",
            "stopped_at",
            "remaining_seconds",
            "remaining_formatted",
            "exceeded_by_seconds",
            "exceeded_formatted",
        ]

    def get_project_name(self, obj):
        return obj.project.project_name if obj.project else None

    def get_milestone_name(self, obj):
        return obj.milestone.name if obj.milestone else None

    def get_assigned_by(self, obj):
        account = obj.assigned_by
        if account is None:
            return None
        return {"id": account.id, "name": account.display_name or account.get_full_name() or account.username}

    def get_is_overdue(self, obj):
        return obj.is_overdue

    def get_deadline(self, obj):
        from Project.overdue import task_deadline
        deadline = task_deadline(obj)
        return deadline.isoformat() if deadline else None

    def _resolve_assignee_email(self, attrs):
        """`assigned_to_email` -> the registered, active account with that email."""
        email = (attrs.pop("assigned_to_email", "") or "").strip()
        if not email:
            return
        matches = list(Account.objects.filter(email__iexact=email, is_active=True)[:2])
        if not matches:
            raise serializers.ValidationError({"assigned_to_email": "No registered user has this email address."})
        if len(matches) > 1:
            raise serializers.ValidationError({"assigned_to_email": "More than one user has this email address - assign by user instead."})
        account = matches[0]
        if attrs.get("assigned_to") and attrs["assigned_to"].pk != account.pk:
            raise serializers.ValidationError({"assigned_to_email": "This email belongs to a different user than assigned_to."})
        attrs["assigned_to"] = account

    def validate(self, attrs):
        attrs = super().validate(attrs)
        self._resolve_assignee_email(attrs)
        milestone = attrs.get("milestone", getattr(self.instance, "milestone", None))
        project = attrs.get("project", getattr(self.instance, "project", None))
        # Project's primary key is project_no (no `id` field), so compare on pk
        # Description, start date and end date are required: on create, and an edit can't clear them.
        # (Partial updates that don't send them - e.g. a status change - are left alone.)
        required = {
            "description": ("description", "Enter a description."),
            "start_date": ("start_date", "Select a start date."),
            "due_date": ("end_date", "Select an end date."),
        }
        missing = {}
        for attr, (field, message) in required.items():
            if self.instance is None or attr in attrs:
                value = attrs.get(attr)
                if value is None or (isinstance(value, str) and not value.strip()):
                    missing[field] = message
        if missing:
            raise serializers.ValidationError(missing)
        if isinstance(attrs.get("description"), str):
            attrs["description"] = attrs["description"].strip()
        # Every task has a due time: one not given (API clients that predate it) or cleared
        # means the end of the due date.
        if (self.instance is None or "due_time" in attrs) and attrs.get("due_time") is None:
            attrs["due_time"] = DEFAULT_TASK_DUE_TIME

        start_date = attrs.get("start_date", getattr(self.instance, "start_date", None))
        end_date = attrs.get("due_date", getattr(self.instance, "due_date", None))
        if start_date and end_date and end_date < start_date:
            raise serializers.ValidationError({"end_date": "End date cannot be before start date."})

        if milestone and project and milestone.project_id != project.pk:
            raise serializers.ValidationError(
                {"milestone": "Milestone does not belong to this task's project."}
            )

        # Allocated hours: required on Time & Material tasks; milestone-based tasks track no time.
        tracked = project is None or project.engagement_type != 'fixed'
        if self.instance is None:
            if not tracked:
                attrs["allocated_hours"] = Decimal("0.00")
            elif attrs.get("allocated_hours") is None:
                raise serializers.ValidationError({"allocated_hours": "Enter the allocated hours."})
        elif not tracked and "allocated_hours" in attrs:
            attrs.pop("allocated_hours")  # left as it is on an existing milestone-project task

        if "assigned_hrms_employee" in attrs:
            hrms_employee = attrs.get("assigned_hrms_employee")
            if hrms_employee and attrs.get("assigned_to"):
                raise serializers.ValidationError({"hrms_employee": "Choose either a Budgeting account or an HRMS employee, not both."})
            if hrms_employee and hrms_employee.account_id:
                attrs["assigned_to"] = hrms_employee.account
        if attrs.get("freelancer") is not None:
            from freelancer_onboarding.models import Freelancer
            if attrs.get("assigned_to"):
                raise serializers.ValidationError(
                    {"freelancer": "Assign the task to either an employee or a freelancer, not both."}
                )
            freelancer = Freelancer.objects.filter(pk=attrs["freelancer"], is_archived=False).first()
            if freelancer is None:
                raise serializers.ValidationError({"freelancer": "Freelancer not found."})
            # Freelancers already staffed on the task's milestone (or project) are fine;
            # anyone else must be onboarded, and gets staffed there on save (_set_freelancer).
            if not self._freelancer_resource(project, milestone, freelancer) and freelancer.status not in ('completed', 'active'):
                raise serializers.ValidationError(
                    {"freelancer": f"{freelancer.full_name} hasn't finished freelancer onboarding yet."}
                )
            attrs["freelancer"] = freelancer
        return attrs

    def _request_user(self):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        return user if user is not None and user.is_authenticated else None

    def create(self, validated_data):
        from django.db import transaction
        freelancer = validated_data.pop("freelancer", None)
        if validated_data.get("assigned_to") and self._request_user():
            validated_data["assigned_by"] = self._request_user()
        with transaction.atomic():
            task = super().create(validated_data)
            if freelancer is not None:
                self._set_freelancer(task, freelancer)
        return task

    def update(self, instance, validated_data):
        from django.db import transaction
        has_freelancer = "freelancer" in validated_data
        freelancer = validated_data.pop("freelancer", None)
        if has_freelancer and freelancer is not None:
            validated_data["assigned_to"] = None
            validated_data["assigned_hrms_employee"] = None
        elif "assigned_to" in validated_data and "assigned_hrms_employee" not in validated_data:
            # Reassigned by account: keep the AIRA link in step so the old name isn't shown.
            account = validated_data["assigned_to"]
            validated_data["assigned_hrms_employee"] = getattr(account, "hrms_employee", None) if account else None
        new_assignee = validated_data.get("assigned_to")
        if new_assignee is not None and new_assignee.pk != instance.assigned_to_id and self._request_user():
            validated_data["assigned_by"] = self._request_user()
        with transaction.atomic():
            task = super().update(instance, validated_data)
            if has_freelancer:
                self._set_freelancer(task, freelancer)
            elif task.assigned_to_id and "assigned_to" in validated_data:
                self._set_freelancer(task, None)  # assigned to an employee instead
            else:
                self._active_freelancer_assignments(task).update(allocated_hours=task.allocated_hours)
        return task

    @staticmethod
    def _active_freelancer_assignments(task):
        return task.freelancer_assignments.exclude(status='cancelled')

    @staticmethod
    def _freelancer_resource(project, milestone, freelancer):
        """The freelancer's Resources-tab row on this milestone (or project-level, without one)."""
        return ResourceAssignment.objects.filter(
            project=project, milestone=milestone, resource_type='freelancer',
            resource_id=freelancer.pk, is_active=True,
        ).exclude(status='removed').first()

    @staticmethod
    def _freelancer_hourly_rates(freelancer):
        """(cost, billing) per hour from the freelancer's current rate card - daily rates are
        divided by their hours per day (default 8); other pricing models have no hourly rate."""
        from django.db.models import Q
        from django.utils import timezone
        today = timezone.localdate()
        card = (
            freelancer.rate_cards.filter(is_active=True, effective_from__lte=today)
            .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=today))
            .order_by('-effective_from').first()
        )
        if card is None or card.pricing_model not in ('hourly', 'daily'):
            return Decimal("0.00"), Decimal("0.00")
        per = Decimal("1")
        if card.pricing_model == 'daily':
            per = Decimal(str(freelancer.hours_per_day or 8)) or Decimal("8")
        q = Decimal("0.01")
        return (card.cost_rate / per).quantize(q), (card.billing_rate / per).quantize(q)

    def _staff_freelancer(self, task, freelancer):
        """Add the freelancer to the task's milestone (or project) in the Resources tab."""
        milestone = task.milestone
        cost_rate, billing_rate = self._freelancer_hourly_rates(freelancer)
        request = self.context.get("request")
        user = request.user if request else None
        return ResourceAssignment.objects.create(
            project=task.project,
            milestone=milestone,
            resource_type='freelancer',
            resource_id=freelancer.pk,
            role=freelancer.professional_title or '',
            start_date=(milestone.planned_start_date if milestone else None) or date.today(),
            end_date=milestone.planned_end_date if milestone else None,
            cost_rate=cost_rate,
            billing_rate=billing_rate,
            status='active',
            created_by=user,
            updated_by=user,
        )

    def _set_freelancer(self, task, freelancer):
        """Make `freelancer` (or nobody, when None) the task's only active freelancer.
        Replaced assignments are cancelled, not deleted - they may carry time entries."""
        from freelancer_onboarding.models import FreelancerProjectAssignment, FreelancerTaskAssignment

        self._active_freelancer_assignments(task).exclude(
            freelancer=freelancer
        ).update(status='cancelled')
        if freelancer is None:
            return

        resource = self._freelancer_resource(task.project, task.milestone, freelancer)
        if resource is None:
            resource = self._staff_freelancer(task, freelancer)

        project_assignment = (
            FreelancerProjectAssignment.objects
            .filter(freelancer=freelancer, project=task.project)
            .exclude(status='cancelled')
            .order_by('-created_at')
            .first()
        )
        if project_assignment is None:
            # Staffed via the Resources tab only - create the project link the
            # freelancer module needs, snapshotting the resource's rates.
            request = self.context.get("request")
            project_assignment = FreelancerProjectAssignment.objects.create(
                freelancer=freelancer,
                project=task.project,
                role=resource.role,
                start_date=resource.start_date,
                end_date=resource.end_date,
                allocated_hours=task.allocated_hours,
                pricing_model_snapshot='hourly',
                cost_rate_snapshot=resource.cost_rate,
                billing_rate_snapshot=resource.billing_rate,
                currency_snapshot=freelancer.currency or '',
                status='active',
                created_by=request.user if request else None,
            )

        assignment, created = FreelancerTaskAssignment.objects.get_or_create(
            freelancer=freelancer, task=task,
            defaults={
                "project_assignment": project_assignment,
                "allocated_hours": task.allocated_hours,
            },
        )
        if not created:
            assignment.allocated_hours = task.allocated_hours
            if assignment.status == 'cancelled':
                assignment.status = 'planned'
            assignment.save(update_fields=["allocated_hours", "status", "updated_at"])

    def get_assigned_freelancer(self, obj):
        assignment = self._active_freelancer_assignments(obj).select_related('freelancer').first()
        if assignment is None:
            return None
        return {"id": assignment.freelancer_id, "name": assignment.freelancer.full_name}

    def _hrms_for(self, obj):
        hrms = getattr(obj, 'assigned_hrms_employee', None)
        if hrms is None and obj.assigned_to_id:
            hrms = getattr(obj.assigned_to, 'hrms_employee', None)
        return hrms

    def get_assignee_name(self, obj):
        hrms = self._hrms_for(obj)
        if hrms is not None and (hrms.full_name or '').strip():
            return hrms.full_name.strip()
        if obj.assigned_to_id:
            user = obj.assigned_to
            return getattr(user, 'display_name', None) or user.get_full_name() or user.username
        freelancer = self.get_assigned_freelancer(obj)
        return freelancer['name'] if freelancer else None

    def get_assignee_code(self, obj):
        hrms = self._hrms_for(obj)
        return hrms.employee_id if hrms is not None else None

    def get_time_tracked(self, obj):
        from .models import task_time_tracked
        return task_time_tracked(obj)

    def get_project_engagement_type(self, obj):
        return obj.project.engagement_type if obj.project_id else None


    def get_created_by(self, obj):
        return obj.created_by.username if obj.created_by else None

    def get_modified_by(self, obj):
        return obj.modified_by.username if obj.modified_by else None

    def get_consumed_hours(self, obj):
        return obj.consumed_hours

    def get_remaining_hours(self, obj):
        return obj.remaining_hours

    def get_allocated_formatted(self, obj):
        try:
            from .utils.timer import format_seconds
            seconds = int(float(obj.allocated_hours) * 3600)
            return format_seconds(seconds)["formatted"]
        except Exception:
            return None

    def get_consumed_formatted(self, obj):
        try:
            from .utils.timer import format_seconds
            seconds = int(float(obj.consumed_hours) * 3600)
            return format_seconds(seconds)["formatted"]
        except Exception:
            return None

    def get_remaining_formatted_hms(self, obj):
        try:
            from .utils.timer import format_seconds
            seconds = int(float(obj.remaining_hours) * 3600)
            return format_seconds(seconds)["formatted"]
        except Exception:
            return None

    def get_has_extra_hours_request(self, obj):
        """Backward-compatible: true only if a pending request exists"""
        from .models import TaskExtraHoursRequest
        return TaskExtraHoursRequest.objects.filter(
            task=obj,
            status='pending'
        ).exists()

    def get_has_pending_extra_hours_request(self, obj):
        from .models import TaskExtraHoursRequest
        return TaskExtraHoursRequest.objects.filter(task=obj, status='pending').exists()

    def get_has_approved_extra_hours_request(self, obj):
        from .models import TaskExtraHoursRequest
        return TaskExtraHoursRequest.objects.filter(task=obj, status='approved').exists()

    def get_needs_extra_hours(self, obj):
        if not self.get_time_tracked(obj):
            return False  # milestone-based projects: no hours to exceed
        try:
            allocated = float(obj.allocated_hours)
            consumed = float(obj.consumed_hours)
            return consumed > allocated
        except Exception:
            return False

    def get_total_seconds(self, obj):
        request = self.context.get('request')
        if not request or not hasattr(request, 'user'):
            return None
        from Project.utils.timer import get_active_timer
        from Project.models import TaskTimerLog
        user = request.user
        # Sum all previous logs for this user and task
        previous_logs = TaskTimerLog.objects.filter(task=obj, user=user, is_active=False)
        prev_seconds = sum([(log.end_time - log.start_time).total_seconds() for log in previous_logs if log.end_time and log.start_time])
        prev_seconds = int(prev_seconds)
        # If running, add current session
        redis_task, redis_start = get_active_timer(user.id)
        if redis_task and int(redis_task) == obj.id and redis_start:
            from django.utils import timezone
            start_time = timezone.datetime.fromisoformat(redis_start.decode())
            elapsed_seconds = int((timezone.now() - start_time).total_seconds())
            return prev_seconds + elapsed_seconds
        return prev_seconds

    def get_running(self, obj):
        request = self.context.get('request')
        if not request or not hasattr(request, 'user'):
            return False
        from Project.utils.timer import get_active_timer
        redis_task, _ = get_active_timer(request.user.id)
        return bool(redis_task and int(redis_task) == obj.id)

    def get_started_at(self, obj):
        request = self.context.get('request')
        if not request or not hasattr(request, 'user'):
            return None
        from Project.utils.timer import get_active_timer
        redis_task, redis_start = get_active_timer(request.user.id)
        if redis_task and int(redis_task) == obj.id and redis_start:
            return redis_start.decode()
        return None

    def get_is_stopped(self, obj):
        """Check if task is currently stopped (has a timesheet entry for today and is not actively running)"""
        request = self.context.get('request')
        if not request or not hasattr(request, 'user'):
            return False
        # A task that has an active timer session right now is not "stopped",
        # even if an earlier pause/stop today already logged a timesheet entry.
        if self.get_running(obj):
            return False
        from django.utils import timezone
        from Project.models import TimesheetEntry
        today = timezone.now().date()
        return TimesheetEntry.objects.filter(
            timesheet__user=request.user,
            task=obj,
            date=today
        ).exists()

    def _get_time_stats(self, obj):
        """Compute stop metadata for serializer consumers"""
        # Always use the task's assigned user, not the current request user
        # This ensures PMs see the assigned employee's stats, not the PM's own (empty) stats
        user = obj.assigned_to
        
        if not user:
            return None

        from Project.models import TaskTimerLog
        from .utils.timer import format_seconds

        logs = TaskTimerLog.objects.filter(
            task=obj,
            user=user,
            is_active=False,
            end_time__isnull=False,
            start_time__isnull=False
        )

        if not logs.exists():
            return {
                "total_seconds": 0,
                "stopped_at": None,
                "stop_reason": None,
                "remaining_seconds": int(float(obj.allocated_hours) * 3600),
                "remaining_formatted": format_seconds(float(obj.allocated_hours) * 3600)["formatted"],
                "exceeded_by_seconds": 0,
                "exceeded_formatted": "00:00:00",
            }

        total_seconds = int(sum((log.end_time - log.start_time).total_seconds() for log in logs))
        last_log = logs.order_by("-end_time").first()
        allocated_seconds = int(float(obj.allocated_hours) * 3600)
        remaining_seconds = max(allocated_seconds - total_seconds, 0)
        exceeded_by_seconds = max(total_seconds - allocated_seconds, 0)

        stop_reason = None
        if not self.get_running(obj):
            stop_reason = "AUTO" if exceeded_by_seconds > 0 else "COMPLETED"

        return {
            "total_seconds": total_seconds,
            "stopped_at": last_log.end_time.isoformat() if last_log and last_log.end_time else None,
            "stop_reason": stop_reason,
            "remaining_seconds": remaining_seconds,
            "remaining_formatted": format_seconds(remaining_seconds)["formatted"],
            "exceeded_by_seconds": exceeded_by_seconds,
            "exceeded_formatted": format_seconds(exceeded_by_seconds)["formatted"],
        }

    def get_stop_reason(self, obj):
        stats = self._get_time_stats(obj)
        return stats.get("stop_reason") if stats else None

    def get_stopped_at(self, obj):
        stats = self._get_time_stats(obj)
        return stats.get("stopped_at") if stats else None

    def get_remaining_seconds(self, obj):
        stats = self._get_time_stats(obj)
        return stats.get("remaining_seconds") if stats else None

    def get_remaining_formatted(self, obj):
        stats = self._get_time_stats(obj)
        return stats.get("remaining_formatted") if stats else None

    def get_exceeded_by_seconds(self, obj):
        stats = self._get_time_stats(obj)
        return stats.get("exceeded_by_seconds") if stats else None

    def get_exceeded_formatted(self, obj):
        stats = self._get_time_stats(obj)
        return stats.get("exceeded_formatted") if stats else None

    def to_representation(self, instance):
        rep = super().to_representation(instance)
        # Replace assigned_to with user object if present
        if instance.assigned_to:
            rep["assigned_to"] = {
                "id": instance.assigned_to.id,
                "username": instance.assigned_to.username
            }
        else:
            rep["assigned_to"] = None
        return rep
class TimesheetEntrySerializer(serializers.ModelSerializer):

    def validate(self, attrs):
        entry_date = attrs['date']

        # ❌ Sunday restricted
        if entry_date.weekday() == 6:
            raise serializers.ValidationError(
                "Sunday time entry is not allowed."
            )

        # ✅ Monday–Friday normal
        # ✅ Saturday optional
        return attrs

    class Meta:
        model = TimesheetEntry
        fields = ['id', 'task', 'date', 'hours']


class TimesheetSerializer(serializers.ModelSerializer):
    entries = TimesheetEntrySerializer(many=True)

    class Meta:
        model = Timesheet
        fields = [
            'id',
            'user',
            'week_start',
            'week_end',
            'status',
            'entries'
        ]
        read_only_fields = ['user', 'status']

    def create(self, validated_data):
        entries_data = validated_data.pop('entries')
        timesheet = Timesheet.objects.create(**validated_data)

        for entry in entries_data:
            TimesheetEntry.objects.create(
                timesheet=timesheet,
                **entry
            )

        return timesheet

class TimesheetEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = TimesheetEntry
        fields = ['id', 'task', 'date', 'hours']


class TimesheetSerializer(serializers.ModelSerializer):
    entries = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = Timesheet
        fields = [
            'id', 'week_start', 'week_end',
            'status', 'entries'
        ]

    def get_entries(self, obj):
        """Populate entries with a unified logic that matches weekly summary.

        If `week_start` and `week_end` are provided in context, return entries
        for the object's user within that date range (task not null). Otherwise,
        fall back to entries attached to this timesheet.
        """
        from .models import TimesheetEntry

        week_start = self.context.get('week_start')
        week_end = self.context.get('week_end')
        include_orphans = bool(self.context.get('include_orphans'))

        if week_start and week_end:
            qs = TimesheetEntry.objects.filter(
                timesheet__user=obj.user,
                date__gte=week_start,
                date__lte=week_end,
            ).select_related('task')
        else:
            qs = TimesheetEntry.objects.filter(
                timesheet=obj,
            ).select_related('task')
        if not include_orphans:
            qs = qs.filter(task__isnull=False)

        # Local import to avoid circulars
        from .utils.timer import format_seconds

        out = []
        for e in qs:
            out.append({
                'id': e.id,
                'task': e.task.id if e.task else None,
                'date': e.date,
                'hours': float(e.hours),
                'hours_formatted': format_seconds(int(round(float(e.hours) * 3600)))['formatted'],
            })
        return out



class TaskTimerLogSerializer(serializers.ModelSerializer):
    task_title = serializers.CharField(source="task.title", read_only=True)

    class Meta:
        model = TaskTimerLog
        fields = [
            "id",
            "task",
            "task_title",
            "start_time",
            "end_time",
            "duration_minutes",
            "is_active",
            "created_at",
        ]
        read_only_fields = fields



# from rest_framework import serializers

class TaskExtraHoursRequestSerializer(serializers.ModelSerializer):
    class Meta:
        model = TaskExtraHoursRequest
        fields = [
            "id",
            # "task",
            "requested_hours",
            "reason",
            "status",
            "created_at"

        ]
        read_only_fields = ["status", "created_at", "previous_allocated_hours", "approved_allocated_hours"]

class TaskExtraHoursReviewSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=["approve", "reject"])


class TimesheetWeeklySummarySerializer(serializers.Serializer):
    """Serializer for weekly timesheet summary"""
    week = serializers.SerializerMethodField()
    summary = serializers.SerializerMethodField()
    data = serializers.SerializerMethodField()

    def get_week(self, obj):
        """Extract week info from obj dict"""
        return obj.get('week')

    def get_summary(self, obj):
        """Extract summary from obj dict"""
        return obj.get('summary')

    def get_data(self, obj):
        """Extract data from obj dict"""
        return obj.get('data', [])