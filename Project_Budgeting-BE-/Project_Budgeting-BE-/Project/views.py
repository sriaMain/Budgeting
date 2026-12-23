import logging

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status, permissions
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework.permissions import IsAuthenticated
from urllib3 import request
from .permissions import CanManageResources, is_resource_manager
from .models import (Project, ProjectBudget, BudgetLine, Milestone, ResourceAssignment, Task, Timesheet,
                      TimesheetEntry, TaskTimerLog, TaskExtraHoursRequest, NO_TIME_TRACKING_MESSAGE,
                      task_time_tracked)
from .serializers import (ProjectCreateSerializer, ProjectBudgetSerializer, BudgetLineSerializer,
 MilestoneSerializer, ResourceAssignmentSerializer, TaskSerializer,
 TimesheetEntrySerializer, TimesheetSerializer, TaskTimerLogSerializer,
 TaskExtraHoursRequestSerializer, TaskExtraHoursReviewSerializer, ProjectListSerializer)
from accounts.models import Account
from accounts.permissions import IsAdminOrProjectManager, user_has_any_role
from django.utils import timezone
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from django.db.models import Sum
from django.db.models import F
from django.shortcuts import get_object_or_404
from .tasks import send_task_assignment_email
from core.notifications import notify
from .utils.timer import format_seconds
from django.db.models import Q
from datetime import timedelta, datetime

logger = logging.getLogger(__name__)


class ProjectAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    # CREATE PROJECT
    # @transaction.atomic
    def post(self, request):
        # Internal projects (no quotation): Admin / Manager / Project Manager only. Client
        # projects (from a quotation) keep their existing rules.
        from .internal_projects import can_manage_internal_projects
        if request.data.get('project_category') == 'internal' and not can_manage_internal_projects(request.user):
            return Response(
                {"error": "Only Admins, Managers and Project Managers can create internal projects."},
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = ProjectCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        project = serializer.save()
        # T&M: one monthly period per month of the project
        from .utils.tm_periods import sync_tm_periods
        sync_tm_periods(project)
        from core import activity
        activity.project_created(project, request.user)

        return Response(
            {
                "message": "Project created successfully",
                "project": ProjectCreateSerializer(project).data
            },
            status=status.HTTP_201_CREATED
        )
    
    def get(self, request, project_id=None):

        # 🔹 Single project
        if project_id:
            try:
                project = (
                    Project.objects
                    .select_related("client", "budget")
                    .get(project_no=project_id)
                )
            except Project.DoesNotExist:
                return Response(
                    {"error": "Project not found"},
                    status=status.HTTP_404_NOT_FOUND
                )

            # Open invoices past their due date become Overdue (same refresh as
            # the invoice list) so the Invoices tab never shows a stale status.
            from finances.models import Invoice
            for invoice in Invoice.objects.filter(
                project=project,
                status__in=['Draft', 'Issued', 'Partially Paid'],
                due_date__lt=timezone.now().date(),
            ):
                invoice.update_status()

            return Response(
                ProjectListSerializer(project).data,
                status=status.HTTP_200_OK
            )

        # 🔹 Query params
        search = request.query_params.get("search", "").strip()
        status_param = request.query_params.get("status", "").strip()
        
        project_name_filter = request.query_params.get("project_name", "").strip()
        min_budget = request.query_params.get("min_budget", "").strip()
        max_budget = request.query_params.get("max_budget", "").strip()
        start_date = request.query_params.get("start_date", "").strip()
        end_date = request.query_params.get("end_date", "").strip()

        # 🔹 Base queryset (IMPORTANT) - everything ProjectListSerializer reads is
        # loaded here in bulk; without it the list ran ~100 queries per project
        # and timed out against the remote database.
        from django.db.models import Prefetch
        from finances.models import Invoice

        projects = (
            Project.objects
            .select_related("client", "budget", "call_center", "profit_center", "gl_account", "created_from_quotation", "project_manager")
            .prefetch_related(
                "client__pocs",
                "created_from_quotation__items",
                "budget__lines__gl_account",
                Prefetch("invoice_set", queryset=Invoice.objects.select_related("client", "quote", "project__project_manager")),
                Prefetch("tasks", queryset=Task.objects.select_related("assigned_to").prefetch_related("timer_logs")),
            )
        )

        # 🔹 Filters
        if search:
            projects = projects.filter(project_name__icontains=search)

        if status_param:
            projects = projects.filter(status__icontains=status_param)

        if project_name_filter:
            projects = projects.filter(project_name__iexact=project_name_filter)
            
        if min_budget:
            try:
                projects = projects.filter(budget__total_budget__gte=float(min_budget))
            except ValueError:
                pass
                
        if max_budget:
            try:
                projects = projects.filter(budget__total_budget__lte=float(max_budget))
            except ValueError:
                pass
                
        if start_date:
            projects = projects.filter(start_date__gte=start_date)
            
        if end_date:
            projects = projects.filter(end_date__lte=end_date)

        # 🔹 Group by company
        company_map = {}

        for project in projects:
            client = project.client
            if client:
                company_name = client.company_name
            elif project.is_internal:
                company_name = "Internal Projects"
            else:
                company_name = "No Client"

            if company_name not in company_map:
                company_map[company_name] = {
                    "company_name": company_name,
                    "total_projects": 0,
                    "project_details": []
                }

            company_map[company_name]["project_details"].append(
                ProjectListSerializer(project).data
            )
            company_map[company_name]["total_projects"] += 1

        return Response(
            {"Projects": list(company_map.values())},
            status=status.HTTP_200_OK
        )



    # def get(self, request, project_id=None):
    #     if project_id:
    #         try:
    #             project = Project.objects.get(project_no=project_id)
    #         except Project.DoesNotExist:
    #             return Response(
    #                 {"error": "Project not found"},
    #                 status=status.HTTP_404_NOT_FOUND
    #             )

    #         return Response(
    #             ProjectListSerializer(project).data,
    #             status=status.HTTP_200_OK
    #         )

    #     # Accept both 'search' and common typo 'serach' as query param
    #     search = request.GET.get('search', '').strip()
    #     if not search:
    #         search = request.GET.get('serach', '').strip()
    #     status_param = request.GET.get('status', '').strip()
    #     budget_param = request.GET.get('budget', '').strip()
    #     projects = Project.objects.select_related('client', 'budget').all()
    #     # If only status is provided, filter only by status
    #     if status_param and not search and not budget_param:
    #         projects = projects.filter(status__icontains=status_param)
    #     else:
    #         # Filter by project_name (search)
    #         if search:
    #             projects = projects.filter(project_name__icontains=search)
    #         # Filter by status
    #         if status_param:
    #             projects = projects.filter(status__icontains=status_param)
    #         # Filter by budget fields (total_budget or currency)
    #         if budget_param:
    #             from django.db.models import Q
    #             # Always filter by string match on total_budget and currency
    #             projects = projects.filter(
    #                 Q(budget__total_budget__isnull=False) & Q(budget__total_budget__icontains=budget_param)
    #                 | Q(budget__currency__icontains=budget_param)
    #             )
    #     # from .serializers import ProjectListSerializer  # Already imported at the top
    #     company_map = {}
    #     for project in projects:
    #         client_name = project.client.company_name if project.client else "No Client"
    #         if client_name not in company_map:
    #             company_map[client_name] = {
    #                 "company_name": client_name,
    #                 "total_projects": 0,
    #                 "project_details": []
    #             }
    #         company_map[client_name]["project_details"].append(ProjectListSerializer(project).data)
    #         company_map[client_name]["total_projects"] += 1
    #     # Return as a list under the key 'Projects'
    #     result = {"Projects": list(company_map.values())}
    #     return Response(result, status=status.HTTP_200_OK)
    # UPDATE PROJECT

    def put(self, request, project_id):
        """Update the existing project in place (partial: only the fields sent change).

        Editing never touches the quotation the project was created from, so a Confirmed quote
        stays Confirmed; the project's own `status` changes only when it is sent explicitly."""
        try:
            project = Project.objects.get(project_no=project_id)
        except Project.DoesNotExist:
            return Response(
                {"error": "Project not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        # The same people the frontend shows Edit Project / the Projects pages to: Admin, Manager
        # and Project Manager roles, and superusers (internal and client projects alike).
        from .internal_projects import can_manage_internal_projects
        if not can_manage_internal_projects(request.user):
            return Response(
                {"error": "Only Admins, Managers and Project Managers can edit projects."},
                status=status.HTTP_403_FORBIDDEN,
            )

        serializer = ProjectCreateSerializer(
            project,
            data=request.data,
            partial=True
        )
        serializer.is_valid(raise_exception=True)
        from core import activity
        before = activity.project_snapshot(project)
        project = serializer.save()
        # T&M: follow date / monthly amount changes (history is kept - see sync_tm_periods)
        from .utils.tm_periods import sync_tm_periods
        sync_tm_periods(project)
        activity.project_updated(project, request.user, before)

        return Response(
            {
                "message": "Project updated successfully",
                "project": ProjectCreateSerializer(project).data
            },
            status=status.HTTP_200_OK
        )

    def patch(self, request, project_id):
        # PUT is already partial; PATCH is the same update.
        return self.put(request, project_id)

    # DELETE PROJECT
    # @transaction.atomic
    def delete(self, request, project_id):
        try:
            project = Project.objects.get(project_no=project_id)
        except Project.DoesNotExist:
            return Response(
                {"error": "Project not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        project.delete()
        return Response(
            {"message": "Project deleted successfully"},
            status=status.HTTP_204_NO_CONTENT
        )


class ProjectBudgetCRUDAPIView(APIView):
    permission_classes = [IsAuthenticated]

    # CREATE / UPDATE BUDGET
    # @transaction.atomic
    def post(self, request, project_id):
        try:
            project = Project.objects.get(project_no=project_id)
        except Project.DoesNotExist:
            return Response(
                {"error": "Project not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        budget, created = ProjectBudget.objects.get_or_create(project=project)

        serializer = ProjectBudgetSerializer(
            budget,
            data=request.data,
            partial=True
        )
        serializer.is_valid(raise_exception=True)
        budget = serializer.save()

        if budget.use_quoted_amounts:
            budget.apply_quoted_amounts()
            budget.save()

        return Response(
            {
                "message": "Project budget saved successfully",
                "budget": ProjectBudgetSerializer(budget).data
            },
            status=status.HTTP_200_OK
        )

    # READ BUDGET
    def get(self, request, project_id):
        try:
            budget = ProjectBudget.objects.get(project__project_no=project_id)
        except ProjectBudget.DoesNotExist:
            return Response(
                {"error": "Budget not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        return Response(
            ProjectBudgetSerializer(budget).data,
            status=status.HTTP_200_OK
        )

    # DELETE BUDGET
    # @transaction.atomic
    def delete(self, request, project_id):
        try:
            budget = ProjectBudget.objects.get(project__project_no=project_id)
        except ProjectBudget.DoesNotExist:
            return Response(
                {"error": "Budget not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        budget.delete()
        return Response(
            {"message": "Budget deleted successfully"},
            status=status.HTTP_204_NO_CONTENT
        )


class ProjectManagerOptionsAPIView(APIView):
    """Employees eligible to be assigned as a project's Project Manager -
    matched on their job title/designation (Account.position), which is
    what's actually populated for people today; also matches the
    'Project Manager' RBAC role for anyone set up that way instead."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        accounts = (
            Account.objects.filter(
                Q(position__iexact="Project Manager") | Q(roles__role_name="Project Manager"),
                is_active=True,
            )
            .distinct()
            .order_by("first_name", "last_name")
        )
        data = [
            {
                "id": account.id,
                "name": account.display_name,
                "designation": account.position,
            }
            for account in accounts
        ]
        return Response(data)


class ProjectPOCOptionsAPIView(APIView):
    """Combined list of possible Points of Contact for a project - active
    employees, approved vendors, and freelancers who have finished (or been
    manually marked ready in) the Freelancer Onboarding module. Freelancers
    are their own model now (freelancer_onboarding.Freelancer) - no longer a
    Vendor row with vendor_type='freelancer'."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        from accounts.models import Vendor
        from freelancer_onboarding.models import Freelancer
        from hrms_integration.selectors import employee_accounts, employees_from_hrms

        options = []

        employees = employee_accounts().prefetch_related("modules").order_by("first_name", "last_name")
        if employees_from_hrms():
            employees = employees.select_related("hrms_employee")
        employee_options = []
        for account in employees:
            hrms = getattr(account, "hrms_employee", None) if employees_from_hrms() else None
            modules = ", ".join(m.product_service_name for m in account.modules.all())
            employee_options.append({
                "id": account.id,
                "type": "employee",
                # The AIRA name, as Administration > HRMS Employees shows it.
                "name": (hrms.full_name if hrms and hrms.full_name else account.display_name) or account.username,
                # AIRA designation when known, else the Budgeting modules as before.
                "subtitle": (hrms.designation if hrms and hrms.designation else modules),
                # AIRA HRMS department / designation - lets resource pickers filter employees.
                "department": (hrms.department if hrms else "") or "",
                "designation": (hrms.designation if hrms else "") or "",
                # Resource pickers: AIRA employee ID, HRMS status and the default cost rate.
                "code": hrms.employee_id if hrms else None,
                "active": hrms.is_active_in_hrms if hrms else account.is_active,
                "default_cost_rate": account.charges_per_hour,
                "rate_unit": "hourly" if account.charges_per_hour is not None else None,
            })
        options += sorted(employee_options, key=lambda o: o["name"].lower())

        vendors = Vendor.objects.filter(status="approved").order_by("name")
        for vendor in vendors:
            options.append({
                "id": vendor.id,
                "type": "vendor",
                "name": vendor.name,
                "subtitle": vendor.get_vendor_type_display(),
                "code": vendor.vendor_reference_no,
                "active": not vendor.is_archived,
            })

        from django.db.models import Prefetch
        from freelancer_onboarding.models import FreelancerRateCard
        today = timezone.localdate()
        current_cards = Prefetch(
            "rate_cards",
            queryset=FreelancerRateCard.objects.filter(is_active=True, effective_from__lte=today)
            .filter(Q(effective_to__isnull=True) | Q(effective_to__gte=today)).order_by("-effective_from"),
            to_attr="current_rate_cards",
        )
        freelancers = (
            Freelancer.objects.filter(status__in=["completed", "active"])
            .prefetch_related(current_cards).order_by("full_name")
        )
        for freelancer in freelancers:
            card = freelancer.current_rate_cards[0] if freelancer.current_rate_cards else None
            options.append({
                "id": freelancer.id,
                "type": "freelancer",
                "name": freelancer.full_name,
                "subtitle": freelancer.professional_title or "Freelancer",
                "code": freelancer.freelancer_code,
                "skills": (freelancer.skills or "")[:120],
                "active": True,
                "default_cost_rate": card.cost_rate if card else None,
                "rate_unit": card.pricing_model if card else None,
            })

        return Response(options)


class ProjectBudgetAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    # CREATE / UPDATE BUDGET
    # @transaction.atomic
    def post(self, request, project_no):
        try:
            project = Project.objects.get(project_no=project_no)
        except Project.DoesNotExist:
            return Response(
                {"error": "Project not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        budget, created = ProjectBudget.objects.get_or_create(project=project)

        serializer = ProjectBudgetSerializer(
            budget,
            data=request.data,
            partial=True
        )
        serializer.is_valid(raise_exception=True)

        budget = serializer.save()

        if budget.use_quoted_amounts:
            budget.apply_quoted_amounts()
            budget.save()

        return Response(
            {
                "message": "Project budget saved successfully",
                "budget": ProjectBudgetSerializer(budget).data
            },
            status=status.HTTP_200_OK
        )

    # READ BUDGET
    def get(self, request, project_no):
        try:
            budget = ProjectBudget.objects.get(project__project_no=project_no)
        except ProjectBudget.DoesNotExist:
            return Response(
                {"error": "Budget not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        return Response(
            ProjectBudgetSerializer(budget).data,
            status=status.HTTP_200_OK
        )

    # DELETE BUDGET
    # @transaction.atomic
    def delete(self, request, project_no):
        try:
            budget = ProjectBudget.objects.get(project__project_no=project_no)
        except ProjectBudget.DoesNotExist:
            return Response(
                {"error": "Budget not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        budget.delete()
        return Response(
            {"message": "Budget deleted successfully"},
            status=status.HTTP_204_NO_CONTENT
        )


class BudgetLineListCreateAPIView(APIView):
    """
    GL-Account-tagged budget lines (Description / GL Account / Planned
    Amount) that make up a single project's budget.

    GET  /projects/<project_no>/budget/lines/  -> list this project's lines
    POST /projects/<project_no>/budget/lines/  -> add a new line
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no):
        project = get_object_or_404(Project, project_no=project_no)
        budget = getattr(project, 'budget', None)
        if budget is None:
            return Response([], status=status.HTTP_200_OK)

        lines = budget.lines.select_related('gl_account').all()
        return Response(
            BudgetLineSerializer(lines, many=True).data,
            status=status.HTTP_200_OK
        )

    def post(self, request, project_no):
        project = get_object_or_404(Project, project_no=project_no)
        # Same get_or_create behaviour as ProjectBudgetAPIView.post, so a
        # budget line can be added even before a full budget has been saved.
        budget, _ = ProjectBudget.objects.get_or_create(project=project)

        serializer = BudgetLineSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        line = serializer.save(budget=budget)

        return Response(
            BudgetLineSerializer(line).data,
            status=status.HTTP_201_CREATED
        )


class BudgetLineDetailAPIView(APIView):
    """Retrieve / update / delete a single budget line under a project."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def _get_line(self, project_no, line_id):
        return get_object_or_404(
            BudgetLine, id=line_id, budget__project__project_no=project_no
        )

    def get(self, request, project_no, line_id):
        line = self._get_line(project_no, line_id)
        return Response(BudgetLineSerializer(line).data, status=status.HTTP_200_OK)

    def put(self, request, project_no, line_id):
        line = self._get_line(project_no, line_id)
        serializer = BudgetLineSerializer(line, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        line = serializer.save()
        return Response(BudgetLineSerializer(line).data, status=status.HTTP_200_OK)

    def patch(self, request, project_no, line_id):
        return self.put(request, project_no, line_id)

    def delete(self, request, project_no, line_id):
        line = self._get_line(project_no, line_id)
        line.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class BudgetLineSummaryAPIView(APIView):
    """
    Budget-vs-Actual rolled up by GL Account, for the Budget Summary screen
    (grouping/filtering budget lines by GL Account across one or all
    projects), so Finance can see, per GL Account: planned, actual,
    remaining, variance and whether it's over budget.

    Query params (all optional):
      project_no=<id>     restrict to a single project
      gl_account=<id>     restrict to a single GL Account
      over_budget=true    only GL Accounts where actual > planned
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        lines = BudgetLine.objects.select_related('gl_account', 'budget__project')

        project_no = request.query_params.get('project_no')
        if project_no:
            lines = lines.filter(budget__project__project_no=project_no)

        gl_account_id = request.query_params.get('gl_account')
        if gl_account_id:
            lines = lines.filter(gl_account_id=gl_account_id)

        by_account = {}
        for line in lines:
            acc = line.gl_account
            entry = by_account.setdefault(acc.id, {
                "gl_account": acc.id,
                "gl_account_code": acc.code,
                "gl_account_name": acc.name,
                "gl_account_type": acc.account_type,
                "planned_amount": Decimal("0.00"),
                "actual_amount": Decimal("0.00"),
            })
            entry["planned_amount"] += line.planned_amount or Decimal("0.00")
            entry["actual_amount"] += line.actual_amount

        over_budget_only = str(request.query_params.get('over_budget', '')).lower() == 'true'

        results = []
        for entry in by_account.values():
            entry["remaining_amount"] = entry["planned_amount"] - entry["actual_amount"]
            entry["variance"] = entry["planned_amount"] - entry["actual_amount"]
            entry["is_over_budget"] = entry["actual_amount"] > entry["planned_amount"]
            if over_budget_only and not entry["is_over_budget"]:
                continue
            results.append(entry)

        results.sort(key=lambda r: r["gl_account_code"])
        return Response(results, status=status.HTTP_200_OK)


class MilestoneListCreateAPIView(APIView):
    """
    Milestones (phases) of a Fixed Budget / Milestone-Based project.
    GET  /projects/<project_no>/milestones/  -> list this project's milestones
    POST /projects/<project_no>/milestones/  -> add a new milestone
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no):
        project = get_object_or_404(Project, project_no=project_no)
        from .status_automation import apply_status_rules
        apply_status_rules(project)  # statuses follow the resources (and their end dates)
        milestones = project.milestones.filter(is_active=True)
        return Response(
            MilestoneSerializer(milestones, many=True).data,
            status=status.HTTP_200_OK
        )

    def post(self, request, project_no):
        project = get_object_or_404(Project, project_no=project_no)
        serializer = MilestoneSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        milestone = serializer.save(project=project, created_by=request.user, updated_by=request.user)
        return Response(MilestoneSerializer(milestone).data, status=status.HTTP_201_CREATED)


class MilestoneDetailAPIView(APIView):
    """Retrieve / update / archive a single milestone under a project."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def _get_milestone(self, project_no, milestone_id):
        return get_object_or_404(Milestone, id=milestone_id, project__project_no=project_no)

    def get(self, request, project_no, milestone_id):
        milestone = self._get_milestone(project_no, milestone_id)
        return Response(MilestoneSerializer(milestone).data, status=status.HTTP_200_OK)

    def put(self, request, project_no, milestone_id):
        milestone = self._get_milestone(project_no, milestone_id)
        serializer = MilestoneSerializer(milestone, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        milestone = serializer.save(updated_by=request.user)
        return Response(MilestoneSerializer(milestone).data, status=status.HTTP_200_OK)

    def patch(self, request, project_no, milestone_id):
        return self.put(request, project_no, milestone_id)

    def delete(self, request, project_no, milestone_id):
        # Section 12: archive (soft delete) rather than hard-delete a
        # financial structure that may already have invoices/expenses
        # linked to it.
        milestone = self._get_milestone(project_no, milestone_id)
        milestone.is_active = False
        milestone.updated_by = request.user
        milestone.save(update_fields=['is_active', 'updated_by', 'updated_at'])
        return Response(status=status.HTTP_204_NO_CONTENT)


class MilestoneCreateInvoiceAPIView(APIView):
    """
    Milestone billing (Section: Milestone Billing). Creates an active
    (Issued) invoice for the milestone's billing amount (or an explicit
    partial amount), reusing the existing Invoice/InvoiceItem infrastructure
    rather than a separate billing system - the invoice's own Issued ->
    Partially Paid -> Paid / Overdue lifecycle IS the milestone's
    billing/payment status (see Milestone.billing_status/payment_status).
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def post(self, request, project_no, milestone_id):
        milestone = get_object_or_404(Milestone, id=milestone_id, project__project_no=project_no)

        if milestone.status == 'cancelled':
            return Response(
                {"error": "Cannot bill a cancelled milestone."},
                status=status.HTTP_400_BAD_REQUEST
            )

        project = milestone.project
        if not project.client_id:
            return Response(
                {"error": "Project has no client to bill."},
                status=status.HTTP_400_BAD_REQUEST
            )

        raw_amount = request.data.get('amount')
        try:
            amount = Decimal(str(raw_amount)) if raw_amount not in (None, '') else milestone.billing_amount
        except InvalidOperation:
            return Response({"error": "Invalid amount."}, status=status.HTTP_400_BAD_REQUEST)

        if amount <= 0:
            return Response(
                {"error": "Invoice amount must be greater than 0."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Billing amount cannot exceed the milestone's billing amount.
        if milestone.billing_amount and (milestone.billed_base_amount + amount) > milestone.billing_amount:
            return Response({
                "error": (
                    f"Invoice amount would bring total billed "
                    f"({milestone.billed_base_amount + amount}) above this milestone's "
                    f"billing amount ({milestone.billing_amount})."
                )
            }, status=status.HTTP_400_BAD_REQUEST)

        try:
            due_days = int(request.data.get('due_days', 30))
        except (TypeError, ValueError):
            due_days = 30

        from finances.models import Invoice, InvoiceItem
        from finances.services import InvoiceService
        from finances.serializers import InvoiceListSerializer

        # Milestone amounts are pre-tax; the invoice adds the quotation's tax on top.
        tax_percentage = milestone.tax_percentage

        invoice = Invoice.objects.create(
            invoice_no=InvoiceService.generate_invoice_number(),
            quote=None,
            client=project.client,
            project=project,
            milestone=milestone,
            tax_percentage=tax_percentage,
            issue_date=timezone.now().date(),
            due_date=timezone.now().date() + timedelta(days=due_days),
            created_by=request.user,
            updated_by=request.user,
        )
        InvoiceItem.objects.create(
            invoice=invoice,
            product_service=None,
            description=f"Milestone billing: {milestone.name}",
            quantity=Decimal('1'),
            unit='Milestone',
            price_per_unit=amount,
        )
        # Totals + the active status (Issued) in one go
        invoice.update_status()

        return Response(InvoiceListSerializer(invoice).data, status=status.HTTP_201_CREATED)


class ResourceAssignmentListCreateAPIView(APIView):
    """
    Resources staffed on a project.
    GET  /projects/<project_no>/resources/                 -> project-level (T&M) assignments
    GET  /projects/<project_no>/resources/?milestone=<id>  -> one milestone's resources
    GET  /projects/<project_no>/resources/?milestone=all   -> every milestone's resources
    GET  /projects/<project_no>/resources/?milestone=any   -> all of the project's resources
    POST /projects/<project_no>/resources/                 -> add an assignment (`milestone` optional)

    With `page` it's the Resources tab's table instead (Project/resource_service.py): server-side
    search / resource_type / milestone (id | none) / status / date_from (assignment start on or after)
    / date_to (assignment end on or before) / ordering, paged, plus the filtered totals and the whole
    project's resource count and cost.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no):
        project = get_object_or_404(Project, project_no=project_no)
        from .status_automation import apply_status_rules
        apply_status_rules(project)  # ended assignments -> Completed, milestones follow
        if 'page' in request.query_params:
            return self._table(request, project)
        assignments = project.resource_assignments.filter(is_active=True).select_related('milestone')
        milestone = request.query_params.get('milestone')
        if milestone == 'any':
            pass  # project-level and milestone resources together (Resources tab)
        elif milestone == 'all':
            assignments = assignments.filter(milestone__isnull=False)
        elif milestone:
            assignments = assignments.filter(milestone_id=milestone)
        else:
            assignments = assignments.filter(milestone__isnull=True)
        return Response(
            ResourceAssignmentSerializer(assignments, many=True).data,
            status=status.HTTP_200_OK
        )

    def _table(self, request, project):
        from . import resource_service as rs
        try:
            filters = rs.parse_filters(request.query_params, project)
        except rs.ResourceFilterError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        page, page_size = rs.paging(request.query_params)
        rows = rs.matching_rows(project, filters)
        count = len(rows)
        total_pages = max(1, -(-count // page_size))
        page = min(page, total_pages)
        return Response({
            "count": count,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "results": rows[(page - 1) * page_size: page * page_size],
            "filtered": rs.totals(rows),
            "summary": rs.project_summary(project),
            "currency": rs.project_currency(project),
            "period": rs.period_text(filters),
            "can_import": is_resource_manager(request.user),
        }, status=status.HTTP_200_OK)

    def post(self, request, project_no):
        project = get_object_or_404(Project, project_no=project_no)
        serializer = ResourceAssignmentSerializer(data=request.data, context={'project': project})
        serializer.is_valid(raise_exception=True)
        assignment = serializer.save(project=project, created_by=request.user, updated_by=request.user)
        from .status_automation import apply_status_rules
        apply_status_rules(project)  # e.g. its milestone is now In Progress
        return Response(ResourceAssignmentSerializer(assignment).data, status=status.HTTP_201_CREATED)


class ResourceAssignmentDetailAPIView(APIView):
    """Retrieve / update / archive a single resource assignment."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def _get_assignment(self, project_no, assignment_id):
        return get_object_or_404(
            ResourceAssignment, id=assignment_id, project__project_no=project_no
        )

    def get(self, request, project_no, assignment_id):
        assignment = self._get_assignment(project_no, assignment_id)
        return Response(ResourceAssignmentSerializer(assignment).data, status=status.HTTP_200_OK)

    def put(self, request, project_no, assignment_id):
        assignment = self._get_assignment(project_no, assignment_id)
        serializer = ResourceAssignmentSerializer(
            assignment, data=request.data, partial=True, context={'project': assignment.project}
        )
        serializer.is_valid(raise_exception=True)
        assignment = serializer.save(updated_by=request.user)
        from .status_automation import apply_status_rules
        apply_status_rules(assignment.project)
        return Response(ResourceAssignmentSerializer(assignment).data, status=status.HTTP_200_OK)

    def patch(self, request, project_no, assignment_id):
        return self.put(request, project_no, assignment_id)

    def delete(self, request, project_no, assignment_id):
        assignment = self._get_assignment(project_no, assignment_id)
        assignment.is_active = False
        assignment.updated_by = request.user
        assignment.save(update_fields=['is_active', 'updated_by', 'updated_at'])
        from .status_automation import apply_status_rules
        apply_status_rules(assignment.project)  # e.g. the rest are all Completed
        return Response(status=status.HTTP_204_NO_CONTENT)


class ResourceMasterRateAPIView(APIView):
    """
    GET /projects/resource-rate/?resource_type=employee|freelancer|vendor&resource_id=<id>
    The resource master's default cost / billing rate, used to pre-fill a
    milestone resource assignment (which then keeps its own copy, so a
    project-specific override never changes the master):
      employee   -> accounts.Account.charges_per_hour (cost; no billing rate on file)
      freelancer -> current active FreelancerRateCard (cost + billing, with its pricing model)
      vendor     -> no rate on file; entered per assignment
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        resource_type = request.query_params.get('resource_type')
        resource_id = request.query_params.get('resource_id')
        if resource_type == 'external':
            return Response({"cost_rate": None, "billing_rate": None, "rate_unit": None, "source": None})
        if resource_type not in ('employee', 'freelancer', 'vendor') or not resource_id:
            return Response({"error": "resource_type and resource_id are required"}, status=status.HTTP_400_BAD_REQUEST)

        from .resource_service import master_rate
        if resource_type == 'employee':
            get_object_or_404(Account, pk=resource_id)
        elif resource_type == 'freelancer':
            from freelancer_onboarding.models import Freelancer
            get_object_or_404(Freelancer, pk=resource_id)
        return Response(master_rate(resource_type, resource_id), status=status.HTTP_200_OK)


def _xlsx_response(content, filename):
    from django.http import HttpResponse
    response = HttpResponse(
        content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response['Access-Control-Expose-Headers'] = 'Content-Disposition'
    return response


class ResourceExportAPIView(APIView):
    """GET /projects/<project_no>/resources/export/ - every assignment matching the Resources tab's
    filters (same query params), not just one page: a Summary sheet and a Resources sheet."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no):
        from . import resource_service as rs
        from .status_automation import apply_status_rules
        project = get_object_or_404(Project, project_no=project_no)
        try:
            filters = rs.parse_filters(request.query_params, project)
        except rs.ResourceFilterError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        apply_status_rules(project)
        rows = rs.matching_rows(project, filters)
        return _xlsx_response(rs.build_export(project, filters, rows), rs.export_filename(project, filters))


class ProjectInvoiceListAPIView(APIView):
    """GET /projects/<project_no>/invoices/ - the Invoices tab: the project's invoices with the page's
    filters (invoice date range, status, payment status, milestone, search), sorted and paged, plus
    totals over every matching invoice (Draft and Cancelled not billed)."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no):
        from . import invoice_export as ie
        from .project_filters import FilterError, applied, page_of
        project = get_object_or_404(Project.objects.select_related('client'), project_no=project_no)
        try:
            f = ie.parse_filters(request.query_params, project)
        except FilterError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        rows = ie.matching_rows(project, f)
        out = page_of(rows, f)
        out["totals"] = [{"currency": c, **t} for c, t in sorted(ie.totals_by_currency(rows).items())]
        out["status_counts"] = ie.status_counts(rows)
        out["filters"] = applied(f)
        return Response(out)


class ProjectInvoiceExportAPIView(APIView):
    """GET /projects/<project_no>/invoices/export/ - the Invoices tab as Excel, with the same filters
    as the list (every matching invoice, not one page): a Summary sheet and an Invoices sheet."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no):
        from . import invoice_export as ie
        from .project_filters import FilterError
        project = get_object_or_404(Project.objects.select_related('client'), project_no=project_no)
        try:
            f = ie.parse_filters(request.query_params, project)
        except FilterError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return _xlsx_response(ie.build_export(project, ie.matching_rows(project, f), f), ie.export_filename(project))


class ProjectDepartmentOptionsAPIView(APIView):
    """GET /projects/department-options/ - department names for an internal project (AIRA HRMS
    departments of active employees, plus ones already used on projects)."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        from .internal_projects import can_manage_internal_projects, department_options
        return Response({
            "departments": department_options(),
            "can_manage_internal_projects": can_manage_internal_projects(request.user),
        })


class ProjectActivityAPIView(APIView):
    """GET /projects/<project_no>/activity/ - the project's history, newest first (Activity tab):
    milestones, resources, expenses, vendor bills, payments and later finance changes.
    ?search= (title / detail / who), ?date_from= / ?date_to= (event date), ?page=, ?page_size=."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no):
        from django.utils import timezone as tz

        from .internal_projects import project_activity
        from .project_filters import FilterError, page_of, parse
        project = get_object_or_404(Project, project_no=project_no)
        try:
            f = parse(request.query_params, project)
        except FilterError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        events = project_activity(project)
        if f.has_dates:
            events = [e for e in events if f.in_range(tz.localtime(e['at']).date())]
        if f.search:
            events = [e for e in events if f.matches(e['title'], e['detail'], e['actor'])]
        return Response(page_of(events, f), status=status.HTTP_200_OK)


class InternalProjectReportExportAPIView(APIView):
    """GET /projects/<project_no>/internal-report/export/ - the internal project's financial report
    (Summary, Milestones, Resources, Costs) as Excel. Internal projects only."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no):
        from . import resource_service as rs
        from .internal_projects import build_internal_report, report_filename
        project = get_object_or_404(Project, project_no=project_no)
        if not project.is_internal:
            return Response({"error": "This report is for internal projects."}, status=status.HTTP_400_BAD_REQUEST)
        summary = ProjectFinancialSummaryAPIView()._internal_summary(project)
        rows = rs.matching_rows(project, rs.ResourceFilters(ordering='milestone'))
        return _xlsx_response(build_internal_report(project, summary, rows), report_filename(project))


class ProjectFilterOptionsAPIView(APIView):
    """GET /projects/<project_no>/filter-options/ - the values the Project Details filter toolbar
    offers: the project's milestones and assigned resources, and every tab's status lists."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no):
        from finances.models import Expense, InvoicePayment, VendorBill
        from . import project_filters as pf
        from . import resource_service as rs
        project = get_object_or_404(Project, project_no=project_no)
        assignments = list(project.resource_assignments.filter(is_active=True))
        found = rs.profiles(assignments)
        resources, seen = [], set()
        for a in assignments:
            key = f"external:{a.external_name}" if a.resource_type == 'external' else f"{a.resource_type}:{a.resource_id}"
            if key in seen:
                continue
            seen.add(key)
            prof = rs.profile_of(a, found)
            resources.append({"value": key, "label": prof.name, "code": prof.code, "type": a.resource_type})
        resources.sort(key=lambda r: (r["label"] or '').lower())

        def opts(pairs):
            return [{"value": v, "label": l} for v, l in pairs]

        return Response({
            "milestones": [{"value": str(m.pk), "label": m.name}
                           for m in project.milestones.filter(is_active=True).order_by('sequence', 'id')],
            "resources": resources,
            "statuses": {
                "invoices": opts((s, s) for s in ('Draft', 'Issued', 'Partially Paid', 'Paid', 'Overdue', 'Cancelled')),
                "expenses": opts(Expense.STATUS_CHOICES),
                "bills": opts(VendorBill.STATUS_CHOICES),
                "payments": opts(InvoicePayment.STATUS_CHOICES),
                "resources": opts(ResourceAssignment.STATUS_CHOICES),
                "milestones": opts(Milestone.STATUS_CHOICES),
            },
            "payment_statuses": opts(pf.PAYMENT_STATUSES.items()),
            "billing_statuses": opts(pf.BILLING_STATUSES.items()),
            "financial_statuses": opts(pf.FINANCIAL_STATUSES.items()),
        })


class ResourceImportTemplateAPIView(APIView):
    """GET /projects/<project_no>/resources/import-template/ - the Excel template for this project
    (its milestone names, dropdowns, instructions)."""
    permission_classes = [IsAuthenticated, CanManageResources]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no):
        from . import resource_service as rs
        project = get_object_or_404(Project, project_no=project_no)
        return _xlsx_response(rs.build_template(project), f"Resource_Import_Template_{project.pk}.xlsx")


class ResourceImportAPIView(APIView):
    """POST /projects/<project_no>/resources/import/ (multipart `file`).
    commit=false (default): validate only - every row comes back valid / duplicate / error.
    commit=true: create the valid rows; duplicates are skipped and invalid rows failed, each with
    its reasons. Only resource assignments are created - never employees, freelancers or vendors."""
    permission_classes = [IsAuthenticated, CanManageResources]
    authentication_classes = [JWTAuthentication]

    def post(self, request, project_no):
        from . import resource_service as rs
        project = get_object_or_404(Project, project_no=project_no)
        upload = request.FILES.get('file')
        if upload is None:
            return Response({"error": "Choose an Excel file to import."}, status=status.HTTP_400_BAD_REQUEST)
        commit = str(request.data.get('commit', '')).lower() in ('1', 'true', 'yes')
        try:
            rows = rs.run_import(project, upload, request.user) if commit else rs.check_import(project, upload)
        except rs.ImportFileError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({
            "committed": commit,
            "counts": rs.counts(rows),
            "rows": [r.as_dict() for r in rows],
        }, status=status.HTTP_200_OK)


class ProjectGenerateTMInvoiceAPIView(APIView):
    """
    Time & Material period billing (Section: T&M Financial Flow). Creates a
    active (Issued) invoice for one monthly ProjectPeriod, reusing the same Invoice
    infrastructure as milestone billing (see MilestoneCreateInvoiceAPIView).

    Body: `period` (ProjectPeriod id) - or `period_start` (any date in the
    month) for older callers; optional `amount` (pre-tax, defaults to the
    period's billing amount), `tax_percentage` (defaults to the project
    quotation's tax %, as for milestone invoices) and `due_days`. A month can have only one open
    (non-cancelled) invoice, and future months can't be invoiced yet.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def post(self, request, project_no):
        from django.db import IntegrityError, transaction
        from django.utils.dateparse import parse_date
        from .utils.tm_periods import month_start, sync_tm_periods

        project = get_object_or_404(Project, project_no=project_no)

        if project.engagement_type != 'time_and_material':
            return Response(
                {"error": "This project is not Time & Material."},
                status=status.HTTP_400_BAD_REQUEST
            )
        if not project.client_id:
            return Response(
                {"error": "Project has no client to bill."},
                status=status.HTTP_400_BAD_REQUEST
            )

        sync_tm_periods(project)
        periods = project.periods.filter(is_active=True)
        if request.data.get('period'):
            period = periods.filter(pk=request.data.get('period')).first()
        else:
            start = parse_date(str(request.data.get('period_start') or ''))
            period = periods.filter(month=month_start(start)).first() if start else None
        if period is None:
            return Response(
                {"error": "Select a billing month within the project dates."},
                status=status.HTTP_400_BAD_REQUEST
            )
        if period.month > month_start(timezone.localdate()):
            return Response(
                {"error": f"{period.month:%b %Y} hasn't started yet - it can be invoiced from {period.month:%d %b %Y}."},
                status=status.HTTP_400_BAD_REQUEST
            )

        raw_amount = request.data.get('amount')
        try:
            amount = Decimal(str(raw_amount)) if raw_amount not in (None, '') else period.billing_amount
        except InvalidOperation:
            return Response({"error": "Invalid amount."}, status=status.HTTP_400_BAD_REQUEST)

        if amount <= 0:
            return Response(
                {"error": "Invoice amount must be greater than 0."},
                status=status.HTTP_400_BAD_REQUEST
            )

        raw_tax = request.data.get('tax_percentage')
        try:
            tax_percentage = Decimal(str(raw_tax)) if raw_tax not in (None, '') else project.quotation_tax_percentage
        except InvalidOperation:
            return Response({"error": "Invalid tax percentage."}, status=status.HTTP_400_BAD_REQUEST)
        if not tax_percentage.is_finite() or tax_percentage < 0 or tax_percentage > 100:
            return Response({"error": "Tax percentage must be between 0 and 100."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            due_days = int(request.data.get('due_days', 30))
        except (TypeError, ValueError):
            due_days = 30

        from finances.models import Invoice, InvoiceItem
        from finances.services import InvoiceService
        from finances.serializers import InvoiceListSerializer

        duplicate = Response(
            {"error": f"{period.month:%b %Y} already has an invoice. Cancel it first to re-invoice this month."},
            status=status.HTTP_400_BAD_REQUEST
        )
        try:
            with transaction.atomic():
                # Lock the month so two requests can't both invoice it
                type(period).objects.select_for_update().get(pk=period.pk)
                if period.invoices.exclude(status='Cancelled').exists():
                    return duplicate

                invoice = Invoice.objects.create(
                    invoice_no=InvoiceService.generate_invoice_number(),
                    quote=None,
                    client=project.client,
                    project=project,
                    billing_period=period,
                    billing_period_start=period.period_start,
                    billing_period_end=period.period_end,
                    # The amount is pre-tax; the quotation's tax goes on top (same as milestone invoices).
                    tax_percentage=tax_percentage.quantize(Decimal("0.01")),
                    issue_date=timezone.now().date(),
                    due_date=timezone.now().date() + timedelta(days=due_days),
                    created_by=request.user,
                    updated_by=request.user,
                )
                InvoiceItem.objects.create(
                    invoice=invoice,
                    product_service=None,
                    description=f"T&M billing - {period.month:%B %Y} ({period.period_start} to {period.period_end})",
                    quantity=Decimal('1'),
                    unit='Period',
                    price_per_unit=amount,
                )
                # Totals + the active status (Issued) in one go
                invoice.update_status()
        except IntegrityError:
            # one_open_invoice_per_billing_period - a concurrent request won
            return duplicate

        return Response(InvoiceListSerializer(invoice).data, status=status.HTTP_201_CREATED)


class ProjectPeriodListAPIView(APIView):
    """
    GET /projects/<project_no>/periods/ - Time & Material monthly financials:
    one row per month from the project's start to its end, plus project
    totals (the sum of the months). Periods are synced with the project first.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no):
        from .utils.tm_periods import month_start, period_financials, sync_tm_periods

        project = get_object_or_404(Project, project_no=project_no)
        if project.engagement_type != 'time_and_material':
            return Response(
                {"error": "Monthly financials are for Time & Material projects."},
                status=status.HTTP_400_BAD_REQUEST
            )
        sync_tm_periods(project)
        rows, totals = period_financials(project)
        quotation = project.created_from_quotation
        return Response({
            "current_month": month_start(timezone.localdate()),
            # Default tax for Generate Invoice - the project quotation's tax %
            "tax_percentage": project.quotation_tax_percentage,
            "quotation": {"quote_no": quotation.quote_no, "quote_name": quotation.quote_name} if quotation else None,
            "periods": rows,
            "totals": totals,
        }, status=status.HTTP_200_OK)


class ProjectPeriodDetailAPIView(APIView):
    """
    GET   /projects/<project_no>/periods/<id>/ - one month's figures and the
          expenses, bill payments, tasks, resources and invoices behind them.
    PATCH /projects/<project_no>/periods/<id>/ - set this month's
          `budget_amount` / `billing_amount` (it then stops following the
          project's monthly amounts), or `reset_amounts: true` to follow them again.
          The billing amount can't change once the month has an open invoice.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no, period_id):
        from .utils.tm_periods import period_detail

        project = get_object_or_404(Project, project_no=project_no)
        period = get_object_or_404(project.periods, pk=period_id)
        return Response(period_detail(project, period), status=status.HTTP_200_OK)

    def patch(self, request, project_no, period_id):
        from .utils.tm_periods import default_amounts, period_detail, sync_tm_periods

        project = get_object_or_404(Project, project_no=project_no)
        period = get_object_or_404(project.periods, pk=period_id)
        invoiced = period.invoices.exclude(status='Cancelled').exists()

        if request.data.get('reset_amounts'):
            period.amounts_overridden = False
            budget, billing = default_amounts(project)
            period.budget_amount = budget
            if not invoiced:
                period.billing_amount = billing
            period.save(update_fields=['amounts_overridden', 'budget_amount', 'billing_amount', 'updated_at'])
            sync_tm_periods(project)
            period.refresh_from_db()
            return Response(period_detail(project, period), status=status.HTTP_200_OK)

        changed = []
        for field in ('budget_amount', 'billing_amount'):
            if field not in request.data:
                continue
            try:
                value = Decimal(str(request.data.get(field)))
            except (InvalidOperation, TypeError):
                return Response({field: ["Enter a valid amount."]}, status=status.HTTP_400_BAD_REQUEST)
            if not value.is_finite() or value < 0:
                return Response({field: ["Amount can't be negative."]}, status=status.HTTP_400_BAD_REQUEST)
            if field == 'billing_amount' and invoiced and value != period.billing_amount:
                return Response(
                    {field: ["This month is already invoiced - cancel the invoice to change its billing amount."]},
                    status=status.HTTP_400_BAD_REQUEST
                )
            setattr(period, field, value.quantize(Decimal("0.01")))
            changed.append(field)
        if changed:
            period.amounts_overridden = True
            period.save(update_fields=changed + ['amounts_overridden', 'updated_at'])
        return Response(period_detail(project, period), status=status.HTTP_200_OK)


class ProjectFinancialSummaryAPIView(APIView):
    """
    Type-aware financial summary (Section 5/8): one shape for Fixed Budget
    projects, a different shape for Time & Material - the two engagement
    types share the same underlying Invoice/InvoicePayment/Expense/GLAccount
    records (Section 13), this endpoint just rolls them up differently.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    # Expense categories that represent a resource's cost (freelancer or
    # employee) rather than a miscellaneous project cost. Their amount is
    # already counted once via the resource-cost figure below (from the
    # assigned ResourceAssignment rows), so they're excluded from the
    # "expenses" side of the total to avoid double-counting the same
    # person's cost twice (Section 11).
    RESOURCE_COST_CATEGORIES = {'freelancer', 'employee_cost'}

    def get(self, request, project_no):
        from .project_filters import FilterError, parse
        project = get_object_or_404(Project, project_no=project_no)
        try:
            f = parse(request.query_params, project)
        except FilterError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        if project.engagement_type == 'time_and_material':
            data = self._tm_summary(project)
        elif project.is_internal:
            data = self._internal_summary(project)
        else:
            data = self._fixed_summary(project)
        data.setdefault("project_category", project.project_category)
        # The Project Details date filter: what happened inside the range, next to the
        # project-to-date figures above (which never change with the filter).
        data["period"] = self._period_summary(project, f) if f.has_dates else None
        return Response(data, status=status.HTTP_200_OK)

    def _period_summary(self, project, f):
        """Money in and out between From and To, each record by its own date: invoices by invoice
        date (Cancelled left out), receipts and bill payments by payment date (confirmed receipts
        only), expenses by expense date, resources by assignment period (the Resources tab's rule:
        starting on/after From and ending on/before To)."""
        from finances.models import InvoicePayment, OutgoingPayment
        from . import resource_service as rs

        def dated(qs, field):
            if f.date_from:
                qs = qs.filter(**{f"{field}__gte": f.date_from})
            if f.date_to:
                qs = qs.filter(**{f"{field}__lte": f.date_to})
            return qs

        zero = Decimal("0.00")
        invoices = dated(project.invoice_set.exclude(status='Cancelled'), 'issue_date')
        invoiced = invoices.aggregate(t=Sum('total_amount'))['t'] or zero
        invoiced_base = invoices.aggregate(t=Sum('sub_total'))['t'] or zero
        received = dated(
            InvoicePayment.objects.confirmed().filter(invoice__project=project), 'payment_date'
        ).aggregate(t=Sum('amount'))['t'] or zero

        expense_qs = dated(project.expenses.cost_bearing(), 'expense_date')  # every expense, as the project summary
        _, expenses = self._cost_breakdown(expense_qs, zero, zero, zero)
        bills_paid = dated(
            OutgoingPayment.objects.filter(Q(vendor_bill__project=project) | Q(vendor_bill__purchase_order__project=project)),
            'payment_date',
        ).aggregate(t=Sum('amount'))['t'] or zero
        resource_rows = rs.matching_rows(project, rs.ResourceFilters(date_from=f.date_from, date_to=f.date_to))
        resource_cost = rs.totals(resource_rows)['total_cost']
        actual = resource_cost + expenses + bills_paid
        return {
            "date_from": f.date_from, "date_to": f.date_to,
            "invoiced_amount": invoiced, "invoiced_base_amount": invoiced_base, "invoice_count": invoices.count(),
            "received_amount": received,
            "resource_cost": resource_cost, "resource_count": len(resource_rows),
            "expenses_amount": expenses, "bills_paid_amount": bills_paid,
            "actual_cost": actual,
            "net_cash": received - bills_paid,
        }

    def _cost_budget_for_project(self, project):
        """Tax AND profit excluded - see ProjectBudget.cost_budget."""
        pb = getattr(project, 'budget', None)
        return pb.cost_budget if pb else Decimal("0.00")

    def _milestone_resource_costs(self, project):
        """Resource cost of a Fixed Budget project: the assigned cost (specific cost amount, else
        cost rate x planned hours) of every resource on it (Resources tab), with or without a
        milestone - removed ones and those on archived milestones excluded.
        Returns (total, by_type)."""
        assignments = (
            project.resource_assignments
            .filter(is_active=True)
            .exclude(status='removed')
            .exclude(milestone__is_active=False)
        )
        by_type = {key: Decimal("0.00") for key, _ in ResourceAssignment.RESOURCE_TYPE_CHOICES}
        for a in assignments:
            by_type[a.resource_type] = by_type.get(a.resource_type, Decimal("0.00")) + a.assigned_cost
        by_type = {key: value.quantize(Decimal("0.01")) for key, value in by_type.items()}
        return sum(by_type.values(), Decimal("0.00")), by_type

    def _outgoing_payments(self, project):
        """Actual money paid out for this project so far - vendor bill
        payments plus expense payments (Section 5/13). Distinct from
        actual_cost/total_cost, which is obligation-based, not cash-based."""
        from finances.models import ExpensePayment, OutgoingPayment
        expense_paid = ExpensePayment.objects.filter(expense__project=project) \
            .aggregate(total=Sum('amount'))['total'] or Decimal("0.00")
        vendor_paid = OutgoingPayment.objects.filter(vendor_bill__project=project) \
            .aggregate(total=Sum('amount'))['total'] or Decimal("0.00")
        return expense_paid + vendor_paid

    def _cost_breakdown(self, expense_queryset, resource_cost, employee_cost, freelancer_cost):
        """Section 15's Cost Breakdown: resource cost split by type, plus
        non-resource ("miscellaneous") expenses, both in total and by GL
        Account. Returns the non-resource expense total too, so callers don't
        need to recompute it separately."""
        non_resource = expense_queryset.exclude(category__in=self.RESOURCE_COST_CATEGORIES)
        miscellaneous = non_resource.aggregate(total=Sum('amount'))['total'] or Decimal("0.00")
        by_gl = non_resource.exclude(gl_account__isnull=True) \
            .values('gl_account__code', 'gl_account__name') \
            .annotate(total=Sum('amount')) \
            .order_by('gl_account__code')

        return {
            "resource_cost": resource_cost,
            "employee_cost": employee_cost,
            "freelancer_cost": freelancer_cost,
            "miscellaneous": miscellaneous,
            "by_gl_account": [
                {"gl_account": f"{row['gl_account__code']} - {row['gl_account__name']}", "amount": row['total']}
                for row in by_gl
            ],
        }, miscellaneous

    def _invoice_breakdown(self, project):
        invoices = project.invoice_set.exclude(status='Cancelled')
        return [
            {
                "invoice_no": inv.invoice_no,
                "amount": inv.total_amount,
                "paid": inv.paid_amount,
                "outstanding": inv.balance_amount,
            }
            for inv in invoices
        ]

    def _fixed_summary(self, project):
        from finances.models import vendor_bills_paid_for_project
        milestones = project.milestones.filter(is_active=True)

        # Tax and profit excluded, same as the "budget"/remaining/variance
        # figures below - see _cost_budget_for_project().
        contract_value = self._cost_budget_for_project(project)

        # Resource cost = assigned cost of every resource added to the project / its milestones.
        resource_cost, by_type = self._milestone_resource_costs(project)
        employee_cost = by_type['employee']
        freelancer_cost = by_type['freelancer']

        # Budget is the milestones' budgets once there are milestones, else the project's own.
        # Invoices and expenses are always the WHOLE project's: one raised without a milestone
        # (e.g. Generate Invoice from the quotation) is still billed / spent. The part not linked to
        # any active milestone is reported separately so the milestone table reconciles with these
        # totals (milestone totals + not linked = project totals).
        if milestones.exists():
            budget = milestones.aggregate(total=Sum('budget_amount'))['total'] or Decimal("0.00")
        else:
            budget = self._cost_budget_for_project(project)
        expense_qs = project.expenses.cost_bearing()
        project_invoices = project.invoice_set.exclude(status='Cancelled')
        billed_amount = project_invoices.aggregate(total=Sum('total_amount'))['total'] or Decimal("0.00")
        received_amount = project_invoices.aggregate(total=Sum('paid_amount'))['total'] or Decimal("0.00")
        unlinked_invoices = project_invoices.exclude(milestone__in=milestones)
        unlinked_billed = unlinked_invoices.aggregate(total=Sum('total_amount'))['total'] or Decimal("0.00")
        unlinked_received = unlinked_invoices.aggregate(total=Sum('paid_amount'))['total'] or Decimal("0.00")
        _, unlinked_expenses = self._cost_breakdown(
            expense_qs.exclude(milestone__in=milestones), Decimal("0.00"), Decimal("0.00"), Decimal("0.00"))

        cost_breakdown, expense_cost = self._cost_breakdown(
            expense_qs, resource_cost, employee_cost, freelancer_cost
        )
        cost_breakdown["vendor_resource_cost"] = by_type['vendor'] + by_type['external']
        # Actual Cost = resource cost + expenses + paid vendor bill amounts (unpaid balances aren't cost).
        bills_paid = vendor_bills_paid_for_project(project)
        actual_cost = resource_cost + expense_cost + bills_paid

        outstanding_amount = billed_amount - received_amount
        remaining_budget = budget - actual_cost
        variance = budget - actual_cost
        gross_margin = billed_amount - actual_cost
        margin_percent = float(gross_margin / billed_amount * 100) if billed_amount else None
        outgoing_payments = self._outgoing_payments(project)

        return {
            "engagement_type": "fixed",
            "contract_value": contract_value,
            "budget": budget,
            "resource_cost": resource_cost,
            "expenses_amount": expense_cost,
            "bills_amount": bills_paid,
            "actual_cost": actual_cost,
            "billed_amount": billed_amount,
            "received_amount": received_amount,
            "outstanding_amount": outstanding_amount,
            "remaining_budget": remaining_budget,
            "variance": variance,
            "gross_margin": gross_margin,
            "margin_percent": margin_percent,
            "is_over_budget": actual_cost > budget,
            "outgoing_payments": outgoing_payments,
            "net_cash_position": received_amount - outgoing_payments,
            "cost_breakdown": cost_breakdown,
            "invoice_breakdown": self._invoice_breakdown(project),
            # Included in the totals above, but not linked to any active milestone.
            "not_linked": {
                "billed_amount": unlinked_billed,
                "received_amount": unlinked_received,
                "expenses_amount": unlinked_expenses,
            },
        }

    def _internal_summary(self, project):
        """Internal project (no quotation, no client billing): the same costs as a Fixed Budget
        project - resources + expenses + paid vendor bills, nothing counted twice - measured
        against the Approved Internal Budget (not the milestones' total), plus how much of it is
        allocated to milestones and how far the milestones have got."""
        from .internal_projects import milestone_progress, milestone_rows, pct
        zero = Decimal("0.00")
        data = self._fixed_summary(project)
        approved = self._cost_budget_for_project(project)
        actual = data['actual_cost']
        rows = milestone_rows(project)
        allocated = sum((r['budget'] for r in rows), zero)
        project_level_resources = sum(
            (a.assigned_cost for a in project.resource_assignments.filter(is_active=True, milestone__isnull=True)
             .exclude(status='removed')), zero,
        ).quantize(Decimal("0.01"))
        data.update({
            "project_category": "internal",
            "approved_budget": approved,
            "budget": approved,
            "contract_value": None,
            "remaining_budget": approved - actual,
            "variance": approved - actual,
            "is_over_budget": actual > approved,
            "utilization_percent": pct(actual, approved),
            "allocated_to_milestones": allocated,
            "unallocated_budget": approved - allocated,
            "milestone_progress": milestone_progress(rows),
            "milestones": rows,
            # Client billing / revenue / profit don't apply to an internal project.
            "billed_amount": zero,
            "received_amount": zero,
            "outstanding_amount": zero,
            "gross_margin": None,
            "margin_percent": None,
            "invoice_breakdown": [],
            "net_cash_position": -data['outgoing_payments'],
        })
        data["not_linked"] = {
            "billed_amount": zero,
            "received_amount": zero,
            "expenses_amount": data["not_linked"]["expenses_amount"],
            "resource_cost": project_level_resources,
        }
        return data

    def _tm_summary(self, project):
        """Project totals = the sum of the project's monthly periods (Project/utils/tm_periods.py),
        so the monthly table and this summary can never disagree."""
        from .utils.tm_periods import period_financials, sync_tm_periods

        sync_tm_periods(project)
        _, totals = period_financials(project)

        resource_cost = totals['resource_cost']
        cost_breakdown, misc_expenses = self._cost_breakdown(
            project.expenses.cost_bearing(),
            resource_cost,
            totals['employee_cost'],
            totals['freelancer_cost'],
        )
        cost_breakdown["vendor_resource_cost"] = resource_cost - totals['employee_cost'] - totals['freelancer_cost']

        revenue = totals['revenue']
        gross_margin = revenue - resource_cost
        outgoing_payments = self._outgoing_payments(project)

        # Invoices on this project that aren't tied to a month (e.g. raised before
        # monthly periods existed) - shown separately, never folded into the months.
        other = project.invoice_set.exclude(status='Cancelled').filter(billing_period__isnull=True)
        other_billed = other.aggregate(total=Sum('total_amount'))['total'] or Decimal("0.00")
        other_received = other.aggregate(total=Sum('paid_amount'))['total'] or Decimal("0.00")

        return {
            "engagement_type": "time_and_material",
            "monthly_revenue": project.monthly_billing_amount or Decimal("0.00"),
            "monthly_budget": project.monthly_budget,
            "months": totals['months'],
            "months_invoiced": totals['months_invoiced'],
            "months_paid": totals['months_paid'],
            "total_budget": totals['budget_amount'],
            "planned_billing": totals['billing_amount'],
            "remaining_budget": totals['remaining_budget'],
            "budget_used_percent": totals['budget_used_percent'],
            "resource_cost": resource_cost,
            "misc_expenses": misc_expenses,
            "vendor_bills_amount": totals['vendor_bills'],
            "total_cost": totals['actual_cost'],
            "billed_amount": totals['invoiced_amount'],
            "revenue": revenue,
            "received_amount": totals['received_amount'],
            "outstanding_amount": totals['outstanding_amount'],
            "gross_margin": gross_margin,
            "net_profit": totals['profit'],
            "margin_percent": float(gross_margin / revenue * 100) if revenue else None,
            "net_margin_percent": totals['profit_margin'],
            "other_billed_amount": other_billed,
            "other_received_amount": other_received,
            "outgoing_payments": outgoing_payments,
            "net_cash_position": totals['received_amount'] + other_received - outgoing_payments,
            "cost_breakdown": cost_breakdown,
            "invoice_breakdown": self._invoice_breakdown(project),
        }


# Who may create tasks and assign them: admins (superusers count) and the managers who run the
# project screens - the same people who may delete tasks. Employees only work on their own.
TASK_ASSIGNER_ROLES = ["Admin", "Manager", "Project Manager"]


class TaskAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    # CREATE TASK
    def post(self, request):
        if not user_has_any_role(request.user, TASK_ASSIGNER_ROLES):
            return Response(
                {"error": "Only admins and managers can create tasks."},
                status=status.HTTP_403_FORBIDDEN
            )
        serializer = TaskSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        task = serializer.save(created_by=request.user)

        # Notify assignee if provided
        if task.assigned_to_id:
            send_task_assignment_email.delay(task.id, task.assigned_to_id)
            notify(
                task.assigned_to,
                title=f"New task assigned: {task.title}",
                message=f"You were assigned \"{task.title}\".",
                category="task",
                link=f"/task-management?taskId={task.id}",
            )

        return Response(
            {
                "message": "Task created successfully",
                "task": TaskSerializer(task).data
            },
            status=status.HTTP_201_CREATED
        )




    def get(self, request, task_id=None, project_id=None):
        user = request.user

        # Same rule as task creation (user_has_any_role): a superuser counts as Admin, so an
        # account admin with no Role rows sees every task instead of an empty list.
        is_employee = user_has_any_role(user, ["Employee"])
        is_manager = user_has_any_role(user, ["Manager", "Project Manager"])
        is_admin = user_has_any_role(user, ["Admin"])

        # 🔹 Task detail
        if task_id:
            from .models import Task
            task = get_object_or_404(Task.objects.prefetch_related('time_entries'), id=task_id)

            # Employee can only view assigned task
            if is_employee and task.assigned_to != user:
                return Response(
                    {"error": "Permission denied"},
                    status=status.HTTP_403_FORBIDDEN
                )

            # Debug: print if assigned or not
            print(f"DEBUG: Task ID {task.id} assigned_to: {task.assigned_to}")
            if task.assigned_to:
                print(f"DEBUG: Task is assigned to user ID {task.assigned_to.id}")
            else:
                print("DEBUG: Task is not assigned to any user.")

            # return Response(TaskSerializer(task).data)
            return Response(
                    TaskSerializer(task, context={"request": request}).data
    )


        # 🔹 Task list
        from .models import Task
        if is_admin or is_manager:
            tasks = Task.objects.prefetch_related('time_entries').all()
        elif is_employee:
            tasks = Task.objects.prefetch_related('time_entries').filter(assigned_to=user)
        else:
            tasks = Task.objects.none()

        assigned_to_param = request.query_params.get("assigned_to")
        if assigned_to_param:
            tasks = tasks.filter(assigned_to_id=assigned_to_param)

        status_param = request.query_params.get("status")
        if status_param:
            tasks = tasks.filter(status=status_param)

        # Group tasks by project for all cases
        from .utils.timer import get_active_timer
        def add_live_timer_fields(task, user, request):
            data = TaskSerializer(task, context={"request": request}).data
            redis_task, redis_start = get_active_timer(user.id)
            consumed_hours = float(data["consumed_hours"])
            allocated_hours = float(data["allocated_hours"])
            if redis_task and int(redis_task) == task.id:
                from django.utils import timezone
                start_time = timezone.datetime.fromisoformat(redis_start.decode())
                elapsed_seconds = int((timezone.now() - start_time).total_seconds())
                running_hours = elapsed_seconds / 3600
                consumed_hours += running_hours
                data["consumed_hours"] = consumed_hours
                data["remaining_hours"] = max(allocated_hours - consumed_hours, 0)
            # Calculate needs_extra_hours using the possibly updated consumed_hours
            data["needs_extra_hours"] = consumed_hours > allocated_hours
            return data

        def group_tasks_by_project(tasks, user, request):
            project_map = {}
            for task in tasks:
                project = task.project
                if not project:
                    continue
                project_id = project.project_no
                project_name = project.project_name
                if project_id not in project_map:
                    project_map[project_id] = {
                        "project_name": project_name,
                        "project_no": project_id,
                        "Tasks": []
                    }
                # Add full task details with live timer values if running
                task_data = add_live_timer_fields(task, user, request)
                project_map[project_id]["Tasks"].append(task_data)
            return list(project_map.values())

        # If project_id is provided, filter tasks accordingly
        if project_id:
            if is_admin or is_manager:
                tasks = Task.objects.prefetch_related('time_entries').filter(project_id=project_id)
            elif is_employee:
                tasks = Task.objects.prefetch_related('time_entries').filter(project_id=project_id, assigned_to=user)
            else:
                tasks = Task.objects.none()

        grouped = group_tasks_by_project(tasks, user, request)
        return Response(
            grouped,
            status=status.HTTP_200_OK
        )
    def put(self, request, task_id):
        try:
            task = Task.objects.get(id=task_id)
        except Task.DoesNotExist:
            return Response(
                {"error": "Task not found"},
                status=404
            )

        # Only admins / managers can assign
        if not user_has_any_role(request.user, TASK_ASSIGNER_ROLES):
            return Response(
                {"error": "Permission denied"},
                status=403
            )

        # By account id, or by the user's registered email.
        assigned_to = request.data.get("assigned_to")
        assigned_to_email = (request.data.get("assigned_to_email") or "").strip()

        if not assigned_to and not assigned_to_email:
            return Response(
                {"error": "assigned_to or assigned_to_email is required"},
                status=400
            )

        if assigned_to:
            user = Account.objects.filter(id=assigned_to).first()
        else:
            matches = list(Account.objects.filter(email__iexact=assigned_to_email, is_active=True)[:2])
            user = matches[0] if len(matches) == 1 else None
        if user is None or (assigned_to_email and (user.email or "").lower() != assigned_to_email.lower()):
            return Response(
                {"error": "Selected employee not found"},
                status=400
            )

        if task.assigned_to_id != user.id:
            task.assigned_by = request.user
        task.assigned_to = user
        task.status = "planned"
        task.save()

        notify(
            user,
            title=f"Task assigned: {task.title}",
            message=f"You were assigned \"{task.title}\".",
            category="task",
            link=f"/task-management?taskId={task.id}",
        )

        first_module = user.modules.first()

        return Response({
            "message": "Task assigned successfully",
            "task_id": task.id,
            "assigned_to": {
                "id": user.id,
                "name": user.get_full_name(),
                "service": first_module.product_service_name if first_module else None
            }
        })
    def patch(self, request, task_id):
        try:
            task = Task.objects.get(id=task_id)
        except Task.DoesNotExist:
            return Response(
                {"error": "Task not found"},
                status=404
            )

        # Only PM / Admin / Employee can update
        if not request.user.roles.filter(
            role_name__in=["Project Manager", "Admin", "Employee"]
        ).exists():
            return Response(
                {"error": "Permission denied"},
                status=403
            )

        # 🔒 Employees may only change the status of tasks assigned to them
        is_manager = request.user.roles.filter(
            role_name__in=["Project Manager", "Admin"]
        ).exists()
        if not is_manager:
            if task.assigned_to_id != request.user.id:
                return Response(
                    {"error": "You can only update tasks assigned to you"},
                    status=403
                )
            disallowed = set(request.data.keys()) - {"status"}
            if disallowed:
                return Response(
                    {"error": f"Employees can only update status (not: {', '.join(sorted(disallowed))})"},
                    status=403
                )

        print("PATCH request.data:", request.data)

        # 🔒 Block status change from in_progress back to planned (unless hours exceeded)
        requested_status = request.data.get("status")
        if requested_status and requested_status == 'planned' and task.status == 'in_progress':
            # Check if this task has an active timer
            has_active = TaskTimerLog.objects.filter(task=task, is_active=True).exists()
            if has_active:
                return Response(
                    {
                        "error": "Cannot change status to planned while timer is running",
                        "message": "Stop the timer before changing status back to planned"
                    },
                    status=400
                )
            # If no active timer, check if hours are exceeded
            consumed = float(task.consumed_hours)
            allocated = float(task.allocated_hours)
            if consumed <= allocated:
                # Hours NOT exceeded; block the status change
                return Response(
                    {
                        "error": "Cannot change status to planned while in progress",
                        "message": "Task must be completed or moved to needs_attention before returning to planned"
                    },
                    status=400
                )
            # Hours ARE exceeded; allow the change

        old_assigned_to = task.assigned_to_id
        serializer = TaskSerializer(task, data=request.data, partial=True, context={"request": request})
        if not serializer.is_valid():
            print("PATCH serializer.errors:", serializer.errors)
            return Response({"errors": serializer.errors}, status=400)
        serializer.save()

        new_assigned_to = serializer.instance.assigned_to_id
        if new_assigned_to and new_assigned_to != old_assigned_to:
            send_task_assignment_email.delay(task.id, new_assigned_to)
            notify(
                serializer.instance.assigned_to,
                title=f"Task assigned: {serializer.instance.title}",
                message=f"You were assigned \"{serializer.instance.title}\".",
                category="task",
                link=f"/task-management?taskId={task.id}",
            )

        return Response({
            "message": "Task updated successfully (partial)",
            "task": serializer.data
        }, status=200)

    def delete(self, request, task_id):
        """Admins / managers only. Deleting also removes the task's timer logs, extra-hours
        requests and freelancer task assignment; refused while its timer is running."""
        try:
            task = Task.objects.get(id=task_id)
        except Task.DoesNotExist:
            return Response(
                {"error": "Task not found"},
                status=status.HTTP_404_NOT_FOUND
            )

        user = request.user
        if not (user.is_superuser or user.roles.filter(role_name__in=["Admin", "Manager", "Project Manager"]).exists()):
            return Response(
                {"error": "Only admins and managers can delete tasks."},
                status=status.HTTP_403_FORBIDDEN
            )
        if TaskTimerLog.objects.filter(task=task, is_active=True).exists():
            return Response(
                {"error": "This task's timer is running. Stop the timer before deleting the task."},
                status=status.HTTP_400_BAD_REQUEST
            )

        task.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
class OverdueTasksAPIView(APIView):
    """GET tasks/overdue/ - admins and managers: open tasks the scheduler marked overdue
    (Project/overdue.py), with the state of the assignee's in-app notification and email.
    ?email_status=sent|failed|skipped|sending|pending narrows the list."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        from core.models import Notification
        from Project.overdue import format_deadline, open_task_queryset, task_deadline

        if not user_has_any_role(request.user, TASK_ASSIGNER_ROLES):
            return Response({"error": "Only admins and managers can view overdue tasks."}, status=status.HTTP_403_FORBIDDEN)

        tasks = open_task_queryset().filter(overdue_at__isnull=False).select_related(
            "assigned_to", "assigned_by", "created_by", "project"
        ).order_by("-overdue_at", "-id")
        email_status = (request.query_params.get("email_status") or "").strip()
        if email_status:
            tasks = tasks.filter(overdue_email_status="" if email_status == "pending" else email_status)
        tasks = list(tasks)

        read_state = {
            (n["recipient_id"], n["object_id"]): n["is_read"]
            for n in Notification.objects.filter(
                category="task", action="overdue", object_id__in=[str(t.pk) for t in tasks]
            ).values("recipient_id", "object_id", "is_read")
        }

        def person(account):
            if account is None:
                return None
            return {"id": account.id, "name": account.display_name or account.get_full_name() or account.username}

        results = []
        for task in tasks:
            deadline = task_deadline(task)
            assignee = person(task.assigned_to)
            if assignee is not None:
                assignee["email"] = task.assigned_to.email or task.assigned_to_email
            results.append({
                "id": task.id,
                "title": task.title,
                "project_name": task.project.project_name if task.project else None,
                "status": task.status,
                "assigned_to": assignee,
                "assigned_by": person(task.assigned_by or task.created_by),
                "due_date": task.due_date,
                "due_time": task.due_time,
                "deadline": deadline.isoformat() if deadline else None,
                "deadline_display": format_deadline(task),
                "overdue_at": task.overdue_at,
                "notification": {
                    "created_at": task.overdue_notified_at,
                    "is_read": read_state.get((task.assigned_to_id, str(task.pk))),
                },
                "email": {
                    "status": task.overdue_email_status or "pending",
                    "attempts": task.overdue_email_attempts,
                    "last_attempt_at": task.overdue_email_attempted_at,
                    "sent_at": task.overdue_email_sent_at,
                    "error": task.overdue_email_error or None,
                },
            })
        return Response({"count": len(results), "results": results})


class ServiceUsersAPIView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from django.db.models import Prefetch
        from hrms_integration.selectors import login_employee_accounts
        from product_group.models import Product_Services

        services = Product_Services.objects.filter(
            is_active=True
        ).prefetch_related(Prefetch("accounts", queryset=login_employee_accounts(), to_attr="employee_accounts"))

        result = []

        for service in services:
            active_users = service.employee_accounts  # HRMS employees who can log in

            result.append({
                "product_services": service.product_service_name,
                "users": [
                    {
                        "id": u.id,
                        "username": u.display_name   # 🔥 FIXED
                    }
                    for u in active_users
                ]
            })

        return Response(result)




# Project/views.py

from .serializers import TimesheetSerializer
from .utils.timer import get_week_range
class TimesheetAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        # Support optional week_start query param (YYYY-MM-DD). Defaults to current week (Sun–Sat)
        week_start_str = request.query_params.get('week_start')
        include_orphans = request.query_params.get('include_orphans') in {"1", "true", "True", "yes"}
        if week_start_str:
            try:
                provided = datetime.strptime(week_start_str, '%Y-%m-%d').date()
            except ValueError:
                return Response({"error": "Invalid week_start format. Use YYYY-MM-DD"}, status=400)
            week_start, week_end = get_week_range(provided)
        else:
            today = timezone.now().date()
            week_start, week_end = get_week_range(today)

        # Prefer an existing timesheet that overlaps this Sun–Sat week to avoid creating a duplicate
        timesheet = Timesheet.objects.filter(
            user=request.user,
            week_start__lte=week_end,
            week_end__gte=week_start,
        ).order_by('week_start').first()

        if not timesheet:
            timesheet, _ = Timesheet.objects.get_or_create(
                user=request.user,
                week_start=week_start,
                defaults={'week_end': week_end}
            )
        elif timesheet.week_end != week_end:
            timesheet.week_end = week_end
            timesheet.save(update_fields=["week_end"])

        # Only assigned tasks for employee
        tasks = Task.objects.filter(assigned_to=request.user)

        return Response({
            "timesheet": TimesheetSerializer(
                timesheet,
                context={"week_start": week_start, "week_end": week_end, "include_orphans": include_orphans}
            ).data,
            "tasks": [
                {
                    "id": task.id,
                    "title": task.title,
                    "allocated_hours": float(task.allocated_hours),
                    "consumed_hours": float(task.consumed_hours),
                    "remaining_hours": float(task.remaining_hours),
                } for task in tasks
            ]
        })



class TimesheetEntryAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]


    def get(self, request):
        entries = TimesheetEntry.objects.filter(
            timesheet__user=request.user,
            timesheet__status='draft'
        )

        return Response(
            TimesheetEntrySerializer(entries, many=True).data
        )




    def post(self, request):
        task_id = request.data.get("task")
        date = request.data.get("date")
        hours = request.data.get("hours")

        if not task_id or not date or hours is None:
            return Response(
                {"error": "Task, date and hours are required"},
                status=400
            )

        hours = Decimal(str(hours))
        entry_date = timezone.datetime.fromisoformat(date).date()

        # 🔹 Get task
        task = Task.objects.get(id=task_id)

        # 🔹 Week calculation
        week_start, week_end = get_week_range(entry_date)

        # 🔹 Get or create timesheet
        timesheet, _ = Timesheet.objects.get_or_create(
            user=request.user,
            week_start=week_start,
            defaults={"week_end": week_end}
        )

        if timesheet.status != "draft":
            return Response(
                {"error": "Timesheet already submitted"},
                status=400
            )

        # 🔹 Role checks
        is_employee = request.user.roles.filter(role_name="Employee").exists()
        is_manager = request.user.roles.filter(
            role_name__in=["Manager", "Project Manager", "Admin"]
        ).exists()

        # ==========================================================
        # 1️⃣ DAILY MAX HOURS (8 hrs)
        # ==========================================================
        daily_hours = task.time_entries.filter(
            timesheet__user=request.user,
            date=entry_date
        ).exclude(date=entry_date).aggregate(
            total=Sum("hours")
        )["total"] or Decimal("0")

        if is_employee and (daily_hours + hours) > Decimal("8"):
            return Response(
                {"error": "Daily limit exceeded (max 8 hours)"},
                status=400
            )

        # ==========================================================
        # 2️⃣ WEEKLY MAX HOURS (40 hrs)
        # ==========================================================
        weekly_hours = TimesheetEntry.objects.filter(
            timesheet=timesheet
        ).exclude(date=entry_date).aggregate(
            total=Sum("hours")
        )["total"] or Decimal("0")

        if is_employee and (weekly_hours + hours) > Decimal("40"):
            return Response(
                {"error": "Weekly limit exceeded (max 40 hours)"},
                status=400
            )

        # ==========================================================
        # 3️⃣ TASK ALLOCATED HOURS CHECK
        # ==========================================================
        task_logged = task.time_entries.filter(
            timesheet__user=request.user
        ).exclude(date=entry_date).aggregate(
            total=Sum("hours")
        )["total"] or Decimal("0")

        total_task_hours = task_logged + hours

        if is_employee and total_task_hours > task.allocated_hours:
            return Response(
                {
                    "error": "Allocated hours exceeded",
                    "allocated_hours": task.allocated_hours,
                    "attempted_total": total_task_hours
                },
                status=400
            )

        # ==========================================================
        # SAVE ENTRY
        # ==========================================================
        TimesheetEntry.objects.update_or_create(
            timesheet=timesheet,
            task=task,
            date=entry_date,
            defaults={"hours": hours}
        )

        # ==========================================================
        # 4️⃣ WARNING AT 80% USAGE (NON-BLOCKING)
        # ==========================================================
        usage_percent = (total_task_hours / task.allocated_hours) * 100
        warning = None

        if usage_percent >= 80:
            warning = f"Warning: {int(usage_percent)}% of allocated hours used"

        return Response({
            "message": "Time entry saved",
            "daily_total": daily_hours + hours,
            "weekly_total": weekly_hours + hours,
            "task_used": total_task_hours,
            "remaining_hours": max(task.allocated_hours - total_task_hours, 0),
            "warning": warning
        })
class SubmitTimesheetAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def post(self, request, timesheet_id):
        timesheet = Timesheet.objects.get(
            id=timesheet_id,
            user=request.user,
            status='draft'
        )

        timesheet.status = 'submitted'
        timesheet.submitted_at = timezone.now()
        timesheet.save()

        return Response({"message": "Timesheet submitted successfully"})



from channels.layers import get_channel_layer
from asgiref.sync import async_to_sync
from .utils.timer import  set_active_timer, get_active_timer


def seconds_to_hms(seconds: int) -> str:
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


class StartTaskTimerAPIView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    # def post(self, request, task_id):
    #     user = request.user

    #     try:
    #         task = Task.objects.get(id=task_id)
    #     except Task.DoesNotExist:
    #         return Response(
    #             {"error": "Task not found"},
    #             status=404
    #         )

    #     # 🔐 PERMISSION CHECK (CRITICAL)
    #     if user.is_staff:
    #         return Response(
    #             {"error": "Admins are not allowed to start task timers"},
    #             status=403
    #         )

    #     if task.assigned_to_id != user.id:
    #         return Response(
    #             {"error": "You are not assigned to this task"},
    #             status=403
    #         )


    #     # 🚫 Restriction removed: allow multiple start/stop cycles for a task timer

    #     # ⏱ Check if another timer is already running
    #     if has_active_timer(user.id):
    #         running_task_id, running_start = get_active_timer(user.id)

    #         running_task = None
    #         if running_task_id:
    #             try:
    #                 running_task = Task.objects.get(id=int(running_task_id))
    #             except Task.DoesNotExist:
    #                 pass

    #         if int(running_task_id) == task.id:
    #             return Response(
    #                 {
    #                     "error": "Timer is already running for this task. Please pause or stop it before starting again.",
    #                     "running_task": {
    #                         "id": int(running_task_id),
    #                         "title": running_task.title if running_task else None,
    #                         "started_at": running_start.decode() if running_start else None,
    #                     },
    #                     "action": "pause_or_stop"
    #                 },
    #                 status=400
    #             )
    #         else:
    #             return Response(
    #                 {
    #                     "error": "Another timer is already running",
    #                     "running_task": {
    #                         "id": int(running_task_id),
    #                         "title": running_task.title if running_task else None,
    #                         "started_at": running_start.decode() if running_start else None,
    #                     },
    #                     "action": "switch_task"
    #                 },
    #                 status=400
    #             )

    #     # ▶️ START TIMER
    #     timer = TaskTimerLog.objects.create(
    #         task=task,
    #         user=user,
    #         start_time=timezone.now(),
    #         is_active=True
    #     )

    #     set_active_timer(user.id, task.id, timer.start_time)

    #     # Calculate previously worked seconds for this task and user
    #     previous_logs = TaskTimerLog.objects.filter(task=task, user=user, is_active=False)
    #     prev_seconds = sum([(log.end_time - log.start_time).total_seconds() for log in previous_logs if log.end_time and log.start_time])
    #     prev_seconds = int(prev_seconds)

    #     # 🔥 WebSocket Event
    #     channel_layer = get_channel_layer()
    #     async_to_sync(channel_layer.group_send)(
    #         f"user_{user.id}",
    #         {
    #             "type": "timer_event",
    #             "data": {
    #                 "event": "TIMER_STARTED",
    #                 "task_id": task.id,
    #                 "started_at": timer.start_time.isoformat(),
    #                 "total_seconds": 0,
    #                 "running": True,
    #                 "previous_total_seconds": prev_seconds
    #             }
    #         }
    #     )

    #     return Response({"message": "Timer started successfully"})

    def post(self, request, task_id):
        user = request.user

        try:
            task = Task.objects.select_related("project").get(id=task_id)
        except Task.DoesNotExist:
            return Response({"error": "Task not found"}, status=404)

        if not task_time_tracked(task):
            return Response({"error": NO_TIME_TRACKING_MESSAGE}, status=400)

        if task.assigned_to_id != user.id:
            return Response(
                {"error": "You are not assigned to this task"},
                status=403
            )

        # 🚫 Check if task was STOPPED (not paused) today
        # After stopping, a task cannot be restarted same day
        # But after pausing, it can be resumed
        today = timezone.now().date()
        
        # Check if there are any active timers (means it was paused, not stopped)
        has_paused_timer = TaskTimerLog.objects.filter(
            task_id=task_id,
            user=user,
            end_time__date=today
        ).exists()
        
        # Check Redis to see if this was a "stop" or just a "pause"
        # If timesheet exists but no "stop" marker in Redis, allow restart (it was paused)
        from django_redis import get_redis_connection
        try:
            redis_conn = get_redis_connection("default")
            stop_marker_key = f"task_stopped:{user.id}:{task_id}:{today}"
            stop_marker = redis_conn.get(stop_marker_key)
        except Exception as e:
            logger.error(
                "Redis unavailable: could not read stop marker for task %s, user %s (%s: %s)",
                task_id, user.id, type(e).__name__, e,
            )
            stop_marker_key = f"task_stopped:{user.id}:{task_id}:{today}"
            stop_marker = None
        
        print(f"DEBUG START: Task {task_id}, User {user.id}, Date {today}")
        print(f"DEBUG START: Stop marker key: {stop_marker_key}")
        print(f"DEBUG START: Stop marker value: {stop_marker}")
        print(f"DEBUG START: Stop marker exists: {stop_marker is not None}")
        
        if stop_marker is not None:
            return Response(
                {
                    "error": "This task has been stopped today and cannot be restarted.",
                    "message": "Task timer was stopped and logged to timesheet. You cannot restart a stopped task."
                },
                status=400
            )

        # ⏱ Check if another timer is already running
        running_task_id, running_start = get_active_timer(user.id)
        if running_task_id:
            running_task = None
            if running_task_id:
                try:
                    running_task = Task.objects.get(id=int(running_task_id))
                except Task.DoesNotExist:
                    pass

            # ❌ Same task already running
            if int(running_task_id) == task.id:
                return Response(
                    {
                        "error": "Timer is already running for this task.",
                        "running_task": {
                            "id": int(running_task_id),
                            "title": running_task.title if running_task else None,
                            "started_at": running_start.decode() if running_start else None,
                        },
                        "action": "pause_or_stop"
                    },
                    status=400
                )

            # ❌ Another task running
            return Response(
                {
                    "error": "Another timer is already running",
                    "running_task": {
                        "id": int(running_task_id),
                        "title": running_task.title if running_task else None,
                        "started_at": running_start.decode() if running_start else None,
                    },
                    "action": "switch_task"
                },
                status=400
            )

        # ▶️ START / RESUME TIMER
        # 🔥 Check if allocated hours already exceeded
        allocated_hours = float(task.allocated_hours)
        consumed_hours = float(task.consumed_hours)
        
        if consumed_hours >= allocated_hours:
            # Check if there's a pending or approved extra hours request
            from .models import TaskExtraHoursRequest
            has_approved_extra = TaskExtraHoursRequest.objects.filter(
                task=task,
                status='approved'
            ).exists()
            
            if not has_approved_extra:
                return Response({
                    "error": "Cannot start timer: Allocated hours exceeded",
                    "message": "Task has consumed all allocated hours. Please request extra hours to continue.",
                    "allocated_hours": allocated_hours,
                    "consumed_hours": consumed_hours,
                    "action": "request_extra_hours"
                }, status=400)
        
        timer = TaskTimerLog.objects.create(
            task=task,
            user=user,
            start_time=timezone.now(),
            is_active=True
        )

        set_active_timer(user.id, task.id, timer.start_time)

        # 🟢 Auto-set task status to in_progress when timer starts
        if task.status != 'in_progress':
            task.status = 'in_progress'
            task.save(update_fields=["status", "modified_at"])

        # ✅ TOTAL TIME CALCULATION (FIXED)
        previous_logs = TaskTimerLog.objects.filter(
            task=task,
            user=user,
            is_active=False,
            end_time__isnull=False
        )

        prev_seconds = sum(
            (log.end_time - log.start_time).total_seconds()
            for log in previous_logs
        )
        prev_seconds = int(prev_seconds)
        total_seconds = prev_seconds


        # 🔥 WebSocket Event
        channel_layer = get_channel_layer()
        try:
            async_to_sync(channel_layer.group_send)(
                f"user_{user.id}",
                {
                    "type": "timer_event",
                    "data": {
                        "event": "TIMER_STARTED",  # start OR resume
                        "task_id": task.id,
                        "started_at": timer.start_time.isoformat(),
                        "total_seconds": prev_seconds,
                        "formatted_time": seconds_to_hms(total_seconds),
                        "running": True
                    }
                }
            )
        except Exception as e:
            logger.error("Timer websocket broadcast failed (Redis channel layer unreachable?): %s: %s", type(e).__name__, e)

        return Response(
            {
                "message": "Timer started successfully",
                "task_id": task.id,
                "total_seconds": prev_seconds,
                "formatted_time": seconds_to_hms(total_seconds),
                "running": True
            }
        )


from .utils.timer import get_week_range




from .utils.timer import clear_active_timer



class PauseTaskTimerAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def post(self, request, task_id):
        user = request.user
        import traceback
        print(f"DEBUG PAUSE: Task {task_id}, User {user.id}")
        print(f"DEBUG PAUSE: Called from:\n{''.join(traceback.format_stack())}")

        timer = TaskTimerLog.objects.filter(
            task_id=task_id,
            user=user,
            is_active=True
        ).order_by('-start_time').first()

        if not timer:
            # Check if Redis has a running timer for this user
            redis_task, redis_start = get_active_timer(user.id)
            force_clear = request.query_params.get('force_clear')
            if redis_task:
                # There is a running timer in Redis, but not in DB
                if force_clear == '1':
                    clear_active_timer(user.id)
                    return Response({
                        "message": "Redis timer state force-cleared. You can now start a new timer."
                    })
                try:
                    running_task = Task.objects.get(id=int(redis_task))
                    running_title = running_task.title
                except Exception:
                    running_title = None
                return Response({
                    "error": "No active timer to pause for this task, but a timer is running for another task.",
                    "running_task": {
                        "id": int(redis_task),
                        "title": running_title,
                        "started_at": redis_start.decode() if redis_start else None
                    },
                    "recovery": "If you want to force clear the running timer, call this endpoint with ?force_clear=1."
                }, status=400)
            else:
                return Response(
                    {"error": "No active timer to pause"},
                    status=400
                )

        end_time = timezone.now()
        elapsed_seconds = int(
            (end_time - timer.start_time).total_seconds()
        )

        timer.end_time = end_time
        timer.is_active = False
        timer.duration_minutes = max(1, elapsed_seconds // 60)  # Store for display, minimum 1 minute
        timer.save()

        # ✅ UPDATE TIMESHEET (same logic as Stop)
        # Get entry date for today
        entry_date = timezone.now().date()
        
        # Calculate total seconds from all logs for TODAY by summing actual elapsed time
        # IMPORTANT: Query AFTER saving timer to include the current session
        timer_logs = TaskTimerLog.objects.filter(
            task_id=task_id,
            user=user,
            is_active=False,
            end_time__isnull=False,
            start_time__isnull=False
        )
        
        print(f"DEBUG: Found {timer_logs.count()} timer logs for task {task_id}, user {user.id}")

        # Sum actual elapsed seconds only for TODAY
        total_seconds_today = 0
        for log in timer_logs:
            # Check if log is from today
            log_date = log.end_time.date()
            log_seconds = int((log.end_time - log.start_time).total_seconds())
            print(f"DEBUG: Log {log.id} - Date: {log_date}, Entry Date: {entry_date}, Match: {log_date == entry_date}, Seconds: {log_seconds}")
            if log_date == entry_date:
                total_seconds_today += log_seconds
        
        print(f"DEBUG: Total seconds today: {total_seconds_today}")

        # Compute prior worked seconds (before today) for this task/user
        prior_seconds = 0
        for log in timer_logs:
            # Check if log is NOT from today
            if log.end_time.date() < entry_date and log.start_time:
                prior_seconds += int((log.end_time - log.start_time).total_seconds())

        # Allocation window in seconds
        task_obj = Task.objects.get(id=task_id)
        allocated_seconds = int(float(task_obj.allocated_hours) * 3600)

        remaining_allowance_seconds = max(allocated_seconds - prior_seconds, 0)
        seconds_to_add = min(total_seconds_today, remaining_allowance_seconds)

        hours_to_add = Decimal(seconds_to_add) / Decimal("3600")

        # CREATE / UPDATE TIMESHEET ENTRY
        entry_date = timezone.now().date()
        week_start, week_end = get_week_range(entry_date)

        timesheet, _ = Timesheet.objects.get_or_create(
            user=user,
            week_start=week_start,
            defaults={"week_end": week_end}
        )

        entry, created = TimesheetEntry.objects.get_or_create(
            timesheet=timesheet,
            task_id=task_id,
            date=entry_date,
            defaults={"hours": hours_to_add}
        )

        if not created:
            entry.hours = hours_to_add  # Replace with current total
            entry.save()
        
        # Log what we saved
        print(f"DEBUG: Timesheet entry saved - Task {task_id}, Date {entry_date}, Hours: {float(hours_to_add)}, Total seconds today: {total_seconds_today}, Seconds to add: {seconds_to_add}")

        # ✅ Clear redis timer state so user can resume later
        clear_active_timer(user.id)

        # 🔥 Calculate accumulated time from previous logs
        task = Task.objects.filter(id=task_id).first()
        if not task:
            return Response({"error": "Task not found."}, status=400)
        
        previous_logs = TaskTimerLog.objects.filter(
            task=task,
            user=user,
            is_active=False,
            end_time__isnull=False
        )
        prev_seconds = sum(
            (log.end_time - log.start_time).total_seconds()
            for log in previous_logs
        )
        prev_seconds = int(prev_seconds)

        # 🔥 WebSocket Event for timer paused
        from .utils.timer import format_seconds as format_seconds_obj
        
        formatted_obj = format_seconds_obj(prev_seconds)

        channel_layer = get_channel_layer()
        try:
            async_to_sync(channel_layer.group_send)(
                f"user_{user.id}",
                {
                    "type": "timer_event",
                    "data": {
                        "event": "TIMER_PAUSED",
                        "task_id": task.id,
                        "started_at": timer.start_time.isoformat() if timer.start_time else None,
                        "total_seconds": prev_seconds,
                        "session_seconds": elapsed_seconds,
                        "running": False,
                        "formatted_time": formatted_obj
                    }
                }
            )
        except Exception as e:
            logger.error("Timer websocket broadcast failed (Redis channel layer unreachable?): %s: %s", type(e).__name__, e)

        # 🔥 Check if allocated hours exceeded and send alert
        consumed_hours = float(task.consumed_hours)
        allocated_hours = float(task.allocated_hours)
        
        if consumed_hours > allocated_hours:
            try:
                async_to_sync(channel_layer.group_send)(
                    f"user_{user.id}",
                    {
                        "type": "timer_event",
                        "data": {
                            "event": "HOURS_EXCEEDED",
                            "task_id": task.id,
                            "task_title": task.title,
                            "allocated_hours": allocated_hours,
                            "consumed_hours": consumed_hours,
                            "exceeded_by": round(consumed_hours - allocated_hours, 2),
                            "message": f"Task '{task.title}' has exceeded allocated hours"
                        }
                    }
                )
            except Exception as e:
                logger.error("Timer websocket broadcast failed (Redis channel layer unreachable?): %s: %s", type(e).__name__, e)

        return Response({
            "message": "Timer paused and timesheet updated",
            "worked_seconds": elapsed_seconds,
            "consumed_hours": consumed_hours,
            "remaining_hours": float(task.remaining_hours),
            "total_seconds": prev_seconds,
            "formatted_time": seconds_to_hms(prev_seconds),
            "hours_logged": float(hours_to_add),
            "total_seconds_today": total_seconds_today,
            "seconds_to_add": seconds_to_add,
            "debug_info": {
                "prior_seconds": prior_seconds,
                "allocated_seconds": allocated_seconds,
                "remaining_allowance": remaining_allowance_seconds,
                "logs_count": timer_logs.count()
            },
            "timesheet_updated": True,
            "running": False
        })


class StopTaskTimerAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def post(self, request, task_id):
        user = request.user

        # Stopping a running timer (no Pause first) closes its open session the way Pause does,
        # so the session is counted below and no log is left running.
        now = timezone.now()
        for running in TaskTimerLog.objects.filter(task_id=task_id, user=user, is_active=True):
            running.end_time = now
            running.is_active = False
            if running.start_time:
                running.duration_minutes = max(1, int((now - running.start_time).total_seconds()) // 60)
            running.save()

        # Get ALL inactive logs for this task today
        timer_logs = TaskTimerLog.objects.filter(
            task_id=task_id,
            user=user,
            is_active=False,
            end_time__date=timezone.now().date()
        )

        if not timer_logs.exists():
            return Response(
                {"error": "No timer data to stop"},
                status=400
            )

        # ✅ Total duration in seconds - calculate from actual elapsed time
        total_seconds_today = 0
        for log in timer_logs:
            if log.start_time and log.end_time:
                total_seconds_today += int((log.end_time - log.start_time).total_seconds())

        # -------------------------------
        # CAP LOGGING TO ALLOCATED HOURS (NO EXTRA UNTIL APPROVAL)
        # -------------------------------
        # Compute prior worked seconds (before today) for this task/user
        prior_logs = TaskTimerLog.objects.filter(
            task_id=task_id,
            user=user,
            is_active=False,
            end_time__isnull=False,
        ).exclude(end_time__date=timezone.now().date())

        prior_seconds = 0
        for pl in prior_logs:
            if pl.start_time:
                prior_seconds += int((pl.end_time - pl.start_time).total_seconds())

        # Allocation window in seconds
        task_obj = Task.objects.get(id=task_id)
        allocated_seconds = int(float(task_obj.allocated_hours) * 3600)

        remaining_allowance_seconds = max(allocated_seconds - prior_seconds, 0)
        seconds_to_add = min(total_seconds_today, remaining_allowance_seconds)

        hours_to_add = Decimal(seconds_to_add) / Decimal("3600")
        extra_seconds_pending = max(total_seconds_today - seconds_to_add, 0)

        # -------------------------------
        # FLAG TODAY'S LOGS AS EXTRA IF BEYOND ALLOCATION
        # -------------------------------
        # Classify today's logs based on remaining allowance
        remaining_for_logs = remaining_allowance_seconds
        for log in timer_logs.order_by('start_time'):
            # Ensure we compute per-log duration accurately
            if not log.start_time or not log.end_time:
                continue
            log_seconds = int((log.end_time - log.start_time).total_seconds())
            if remaining_for_logs >= log_seconds:
                if log.is_extra:
                    log.is_extra = False
                    log.save(update_fields=['is_extra'])
                remaining_for_logs -= log_seconds
            else:
                if not log.is_extra:
                    log.is_extra = True
                    log.save(update_fields=['is_extra'])

        # -------------------------------
        # CREATE / UPDATE TIMESHEET ENTRY (ONLY ALLOWED PORTION)
        # -------------------------------
        entry_date = timezone.now().date()
        week_start, week_end = get_week_range(entry_date)

        timesheet, _ = Timesheet.objects.get_or_create(
            user=user,
            week_start=week_start,
            defaults={"week_end": week_end}
        )

        entry, created = TimesheetEntry.objects.get_or_create(
            timesheet=timesheet,
            task_id=task_id,
            date=entry_date,
            defaults={"hours": hours_to_add}
        )

        if not created:
            # hours_to_add is the whole day's allowed total (as Pause writes it), not an increment:
            # adding it to what Pause already saved would count the day twice.
            entry.hours = hours_to_add
            entry.save()

        # ✅ Clear redis timer state so user can start a new timer
        clear_active_timer(user.id)
        
        # 🔴 Mark task as STOPPED (not just paused) - cannot restart today
        from django_redis import get_redis_connection
        try:
            redis_conn = get_redis_connection("default")
            today = timezone.now().date()
            redis_conn.setex(
                f"task_stopped:{user.id}:{task_id}:{today}",
                86400,  # Expire at end of day (24 hours)
                "1"
            )
        except Exception as e:
            logger.error(
                "Redis unavailable: could not set stop marker for task %s, user %s (%s: %s)",
                task_id, user.id, type(e).__name__, e,
            )

        # 🔥 Calculate accumulated time from previous logs
        task = Task.objects.get(id=task_id)
        previous_logs = TaskTimerLog.objects.filter(
            task=task,
            user=user,
            is_active=False,
            end_time__isnull=False,
            start_time__isnull=False
        )
        prev_seconds = sum(
            (log.end_time - log.start_time).total_seconds()
            for log in previous_logs
        )
        prev_seconds = int(prev_seconds)

        allocated_hours = float(task.allocated_hours)
        allocated_seconds = int(allocated_hours * 3600)
        remaining_seconds = max(allocated_seconds - prev_seconds, 0)
        exceeded_by_seconds = max(prev_seconds - allocated_seconds, 0)

        # 🔥 WebSocket Event for task completed manually before exceeding time
        from .utils.timer import format_seconds as format_seconds_obj
        formatted_total = format_seconds_obj(prev_seconds)
        formatted_remaining = format_seconds_obj(remaining_seconds)
        formatted_exceeded = format_seconds_obj(exceeded_by_seconds)

        channel_layer = get_channel_layer()
        try:
            async_to_sync(channel_layer.group_send)(
                f"user_{user.id}",
                {
                    "type": "timer_event",
                    "data": {
                        "event": "TASK_COMPLETED",
                        "task_id": task.id,
                        "is_stopped": True,
                        "stop_reason": "COMPLETED",
                        "stopped_at": timezone.now().isoformat(),
                        "allocated_hours": allocated_hours,
                        "total_seconds": prev_seconds,
                        "remaining_seconds": remaining_seconds,
                        "remaining_formatted": formatted_remaining["formatted"],
                        "formatted_time": formatted_total,
                        "running": False,
                        "message": "Task completed successfully before allocated time."
                    }
                }
            )
        except Exception as e:
            logger.error("Timer websocket broadcast failed (Redis channel layer unreachable?): %s: %s", type(e).__name__, e)

        # 🔥 Check if allocated hours exceeded and send alert
        consumed_hours = float(entry.task.consumed_hours)
        
        if consumed_hours > allocated_hours:
            try:
                async_to_sync(channel_layer.group_send)(
                    f"user_{user.id}",
                    {
                        "type": "timer_event",
                        "data": {
                            "event": "HOURS_EXCEEDED",
                            "task_id": task.id,
                            "task_title": task.title,
                            "allocated_hours": allocated_hours,
                            "consumed_hours": consumed_hours,
                            "exceeded_by": round(consumed_hours - allocated_hours, 2),
                            "message": f"Task '{task.title}' has exceeded allocated hours"
                        }
                    }
                )
            except Exception as e:
                logger.error("Timer websocket broadcast failed (Redis channel layer unreachable?): %s: %s", type(e).__name__, e)

        response_payload = {
            "message": "Timer stopped and timesheet updated",
            "logged_hours": round(hours_to_add, 2),
            "consumed_hours": consumed_hours,
            "remaining_hours": float(entry.task.remaining_hours),
        }

        # If there is extra beyond allocation, inform user it's pending approval
        if extra_seconds_pending > 0:
            response_payload.update({
                "extra_seconds_pending": extra_seconds_pending,
                "extra_hours_pending": round(Decimal(extra_seconds_pending) / Decimal("3600"), 2),
                "note": "Extra time beyond allocated is pending and not added to the timesheet. Submit an extra hours request for approval.",
                "action": "request_extra_hours"
            })

        return Response(response_payload)


# from django.utils import timezone
from .utils.timer import get_active_timer
# from .utils.timer import seconds_to_hms

class TaskTimerStateAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, task_id):
        user = request.user

        try:
            task = Task.objects.get(id=task_id)
        except Task.DoesNotExist:
            return Response({"error": "No task found with this ID."}, status=404)

        redis_task, redis_start = get_active_timer(user.id)

        committed_consumed = float(task.consumed_hours)
        allocated_hours = float(task.allocated_hours)

        # ✅ CASE 1: THIS TASK IS RUNNING
        if redis_task and int(redis_task) == task_id:
            start_time = timezone.datetime.fromisoformat(redis_start.decode())
            elapsed_seconds = int((timezone.now() - start_time).total_seconds())

            running_hours = elapsed_seconds / 3600
            live_consumed = committed_consumed + running_hours
            live_remaining = max(allocated_hours - live_consumed, 0)

            hms = seconds_to_hms(elapsed_seconds)

            return Response({
                "status": "running",

                "task_id": task_id,
                "active_task_id": task_id,

                "has_active_timer": True,
                "is_current_task_running": True,

                # 🔥 BUTTON FLAGS
                "can_start": False,
                "can_pause": True,
                "can_stop": True,

                "elapsed_seconds": elapsed_seconds,
                "time": hms,
                "started_at": start_time,

                "allocated_hours": allocated_hours,
                "consumed_hours": round(live_consumed, 4),
                "remaining_hours": round(live_remaining, 4),
            })

        # ✅ CASE 2: SOME OTHER TASK IS RUNNING
        if redis_task and int(redis_task) != task_id:
            return Response({
                "status": "blocked",

                "task_id": task_id,
                "active_task_id": int(redis_task),

                "has_active_timer": True,
                "is_current_task_running": False,

                # 🔥 BUTTON FLAGS
                "can_start": False,
                "can_pause": False,
                "can_stop": False,

                "message": "Another task timer is already running",
            })

        # ✅ CASE 3: NO ACTIVE TIMER (PAUSED / FRESH)
        return Response({
            "status": "paused",

            "task_id": task_id,
            "active_task_id": None,

            "has_active_timer": False,
            "is_current_task_running": False,

            # 🔥 BUTTON FLAGS
            "can_start": True,
            "can_pause": False,
            "can_stop": False,

            "allocated_hours": allocated_hours,
            "consumed_hours": committed_consumed,
            "remaining_hours": max(allocated_hours - committed_consumed, 0),
        })




from rest_framework.views import APIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

class RequestExtraHoursAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def post(self, request, task_id):
        def _parse_hours(value):
            from decimal import Decimal
            from decimal import ROUND_HALF_UP
            if value is None:
                raise ValueError("requested_hours is required")
            # Already numeric
            if isinstance(value, (int, float, Decimal)):
                return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            # String formats
            if isinstance(value, str):
                if ":" in value:
                    parts = value.split(":")
                    if len(parts) not in (2, 3):
                        raise ValueError("Use HH:MM or HH:MM:SS")
                    try:
                        h = int(parts[0])
                        m = int(parts[1])
                        s = int(parts[2]) if len(parts) == 3 else 0
                    except Exception:
                        raise ValueError("Invalid time components; use numbers")
                    total_seconds = h * 3600 + m * 60 + s
                    return (Decimal(total_seconds) / Decimal("3600")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                # plain decimal string
                return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            raise ValueError("Unsupported requested_hours format")

        try:
            # Validate task exists; return 404 instead of bubbling DoesNotExist
            task = Task.objects.select_related("assigned_to", "project").get(id=task_id)

            if not task_time_tracked(task):
                return Response({"error": NO_TIME_TRACKING_MESSAGE}, status=400)

            # Employee must be assigned
            if task.assigned_to != request.user:
                return Response(
                    {"error": "You are not assigned to this task"},
                    status=403
                )

            # 🚫 Check if there's already a pending request for this task
            existing_pending = TaskExtraHoursRequest.objects.filter(
                task=task,
                requested_by=request.user,
                status="pending"
            ).exists()

            if existing_pending:
                return Response(
                    {
                        "error": "You already have a pending extra hours request for this task",
                        "message": "Please wait for approval or rejection before submitting another request"
                    },
                    status=400
                )

            data = request.data.copy()
            try:
                parsed_hours = _parse_hours(data.get("requested_hours"))
            except ValueError as exc:
                return Response({"error": str(exc)}, status=400)
            data["requested_hours"] = parsed_hours

            serializer = TaskExtraHoursRequestSerializer(data=data)
            serializer.is_valid(raise_exception=True)

            TaskExtraHoursRequest.objects.create(
                task=task,
                requested_by=request.user,
                requested_hours=serializer.validated_data["requested_hours"],
                reason=serializer.validated_data["reason"],
                # 🔥 STORE PREVIOUS HOURS
                previous_allocated_hours=task.allocated_hours
            )

            requested_hours = serializer.validated_data["requested_hours"]
            requested_seconds = int(float(requested_hours) * 3600)

            return Response(
                {
                    "message": "Extra hours request submitted",
                    "requested_hours": float(requested_hours),
                    "requested_formatted": format_seconds(requested_seconds)["formatted"],
                },
                status=201
            )
        except Task.DoesNotExist:
            return Response({"error": "Task not found"}, status=404)


# Who may see and decide additional time requests. user_has_any_role also counts a superuser
# as "Admin" - the same rule as ExtraHoursHistoryAPIView, so Pending and History agree.
EXTRA_HOURS_REVIEWER_ROLES = ["Project Manager", "Admin"]
EXTRA_HOURS_REVIEWER_DENIED = "Only an Admin or Project Manager can review additional time requests."


class PendingExtraHoursAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        if not user_has_any_role(request.user, EXTRA_HOURS_REVIEWER_ROLES):
            return Response({"error": EXTRA_HOURS_REVIEWER_DENIED}, status=403)

        requests = (TaskExtraHoursRequest.objects.filter(status="pending")
                    .select_related("task", "requested_by").order_by("id"))

        data = [
            {
                "id": r.id,
                "task": r.task.title,
                "task_id": r.task.id,
                "requested_by": r.requested_by.username,
                "requested_hours": r.requested_hours,
                "requested_formatted": format_seconds(int(float(r.requested_hours) * 3600))["formatted"],
                "reason": r.reason,
            }
            for r in requests
        ]

        return Response(data)






from django.utils import timezone

class ReviewExtraHoursAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def post(self, request, request_id):
        from django.db import transaction

        if not user_has_any_role(request.user, EXTRA_HOURS_REVIEWER_ROLES):
            return Response({"error": EXTRA_HOURS_REVIEWER_DENIED}, status=403)

        serializer = TaskExtraHoursReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        action = serializer.validated_data["action"]

        with transaction.atomic():
            # Locked, so two reviewers clicking at once can't both add the hours.
            req = (TaskExtraHoursRequest.objects.select_for_update()
                   .select_related("task").filter(id=request_id).first())
            if req is None:
                return Response({"error": "Request not found"}, status=404)
            if req.status != "pending":
                # Approving again would add the extra hours to the task a second time.
                return Response({"error": f"This request was already {req.status}."}, status=409)

            if action == "approve":
                previous = req.previous_allocated_hours
                if previous is None:
                    previous = req.task.allocated_hours
                req.approved_allocated_hours = previous + req.requested_hours
                req.task.allocated_hours = req.approved_allocated_hours
                req.task.save()
                req.status = "approved"
            else:
                req.status = "rejected"

            req.reviewed_by = request.user
            req.reviewed_at = timezone.now()
            req.save()

        return Response({
            "task": req.task.title,
            "previous_allocated_hours": req.previous_allocated_hours,
            "previous_allocated_formatted": format_seconds(int(float(req.previous_allocated_hours) * 3600))["formatted"] if req.previous_allocated_hours is not None else None,
            "requested_extra_hours": req.requested_hours,
            "requested_formatted": format_seconds(int(float(req.requested_hours) * 3600))["formatted"],
            "approved_allocated_hours": req.approved_allocated_hours,
            "approved_allocated_formatted": format_seconds(int(float(req.approved_allocated_hours) * 3600))["formatted"] if req.approved_allocated_hours is not None else None,
            "status": req.status
        })

class TaskStatusChoicesView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        status_choices = [choice[0] for choice in Task.STATUS_CHOICES]
        return Response({"status_choices": status_choices})

class ProjectStatusChoicesView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        status_choices = [{"value": choice[0], "label": choice[1]} for choice in Project.STATUS_CHOICES]
        return Response({"status_choices": status_choices})

class ProjectNamesAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        project_names = list(Project.objects.values_list('project_name', flat=True))
        return Response({"project_names": project_names})

from collections import defaultdict



class TaskGroupedByStatusAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        user = request.user
        
        # Same rule as task creation (user_has_any_role): a superuser counts as Admin, so an
        # account admin with no Role rows sees every task instead of an empty list.
        is_employee = user_has_any_role(user, ["Employee"])
        is_manager = user_has_any_role(user, ["Manager", "Project Manager"])
        is_admin = user_has_any_role(user, ["Admin"])

        # 1️⃣ Define all possible statuses explicitly
        status_keys = dict(Task.STATUS_CHOICES).keys()

        # 2️⃣ Initialize response with count = 0
        response_data = {
            status: {
                "count": 0,
                "tasks": []
            }
            for status in status_keys
        }

        # 3️⃣ Fetch tasks based on roles
        queryset = Task.objects.select_related("project", "assigned_to", "created_by", "modified_by").prefetch_related("time_entries")
        
        if is_admin or is_manager:
            pass # See all tasks
        elif is_employee:
            queryset = queryset.filter(assigned_to=user)
        else:
            queryset = queryset.none()
            
        project_id = request.query_params.get("project_id")
        if project_id:
            queryset = queryset.filter(project_id=project_id)
            
        assigned_to_param = request.query_params.get("assigned_to")
        if assigned_to_param:
            queryset = queryset.filter(assigned_to_id=assigned_to_param)

        status_param = request.query_params.get("status")
        if status_param:
            queryset = queryset.filter(status=status_param)

        from Project.utils.timer import get_active_timer
        from django.utils import timezone

        redis_task, redis_start = get_active_timer(user.id)
        active_task_id = int(redis_task) if redis_task else None
        
        start_time = None
        if active_task_id and redis_start:
            # Handle if redis_start is already string or bytes
            redis_start_str = redis_start.decode() if isinstance(redis_start, bytes) else redis_start
            start_time = timezone.datetime.fromisoformat(redis_start_str)

        # 4️⃣ Populate response
        for task in queryset:
            data = TaskSerializer(task, context={"request": request}).data
            
            consumed_hours = float(data["consumed_hours"]) if data["consumed_hours"] is not None else 0.0
            allocated_hours = float(data["allocated_hours"]) if data.get("allocated_hours") else 0.0
            
            if active_task_id == task.id and start_time:
                elapsed_seconds = int((timezone.now() - start_time).total_seconds())
                running_hours = elapsed_seconds / 3600
                consumed_hours += running_hours
                data["consumed_hours"] = consumed_hours
                data["remaining_hours"] = max(allocated_hours - consumed_hours, 0)
                
            data["needs_extra_hours"] = consumed_hours > allocated_hours

            response_data[task.status]["tasks"].append(data)
            response_data[task.status]["count"] += 1

        return Response(response_data)


class TimesheetEmployeeAPIView(APIView):
    """PM/Admin can fetch a specific employee's timesheet for a given week (Sunday–Saturday)."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, user_id):
        # Only PM / Admin
        if not request.user.roles.filter(
            role_name__in=["Project Manager", "Admin"]
        ).exists():
            return Response({"error": "Permission denied"}, status=403)

        # Resolve employee
        try:
            employee = Account.objects.get(id=user_id)
        except Account.DoesNotExist:
            return Response({"error": "User not found"}, status=404)

        # Week start handling (Sunday–Saturday)
        week_start_str = request.query_params.get("week_start")
        if week_start_str:
            try:
                parsed_start = timezone.datetime.strptime(week_start_str, "%Y-%m-%d").date()
            except ValueError:
                return Response({"error": "Invalid week_start format. Use YYYY-MM-DD"}, status=400)
            # Normalize provided date to the week's Monday/Sunday
            week_start, week_end = get_week_range(parsed_start)
        else:
            # Default to current week (Monday–Sunday) for consistency
            today = timezone.now().date()
            week_start, week_end = get_week_range(today)

        # Prefer an existing timesheet that overlaps this Sun–Sat week (covers legacy Mon–Sun rows)
        timesheet = Timesheet.objects.filter(
            user=employee,
            week_start__lte=week_end,
            week_end__gte=week_start,
        ).order_by('week_start').first()

        if not timesheet:
            timesheet, _ = Timesheet.objects.get_or_create(
                user=employee,
                week_start=week_start,
                defaults={"week_end": week_end}
            )
        elif timesheet.week_end != week_end:
            timesheet.week_end = week_end
            timesheet.save(update_fields=["week_end"])

        tasks = Task.objects.filter(assigned_to=employee)

        return Response({
            "timesheet": TimesheetSerializer(
                timesheet,
                context={"week_start": week_start, "week_end": week_end}
            ).data,
            "tasks": [
                {
                    "id": task.id,
                    "title": task.title,
                    "allocated_hours": float(task.allocated_hours),
                    "consumed_hours": float(task.consumed_hours),
                    "remaining_hours": float(task.remaining_hours),
                }
                for task in tasks
            ],
        })
class TimesheetWeeklySummaryAPIView(APIView):
    """Get timesheet summary for a specific week (PM/Admin only)"""
    # 401 when not logged in; 403 unless Project Manager or Admin (incl. superuser).
    permission_classes = [IsAuthenticated, IsAdminOrProjectManager]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        # Get week_start from query param (YYYY-MM-DD format)
        week_start_str = request.query_params.get('week_start')
        
        # Default to current week's Sunday if not provided (Sunday-Saturday week)
        if not week_start_str:
            today = timezone.now().date()
            # Python weekday(): Monday=0 ... Sunday=6. For Sunday-start, shift by weekday+1 mod 7
            days_from_sunday = (today.weekday() + 1) % 7
            week_start = today - timedelta(days=days_from_sunday)
        else:
            try:
                week_start = datetime.strptime(week_start_str, '%Y-%m-%d').date()
            except ValueError:
                return Response(
                     {"error": "Invalid week_start format. Use YYYY-MM-DD"},
                    status=400
                )

        # Calculate week range (Sunday–Saturday)
        week_end = week_start + timedelta(days=6)

        # Option: include all employees even if they logged 0 hours
        include_all = request.query_params.get('include_all') in {"1", "true", "True", "yes"}

        # Get all timesheet entries within the week range (more flexible)
        # Use raw query to avoid decimal conversion errors
        from django.db import connection

        # Table names are mixed-case ("Project_timesheetentry" etc., since the
        # app label "Project" is capitalized), so on Postgres they must be
        # double-quoted - an unquoted reference gets case-folded to lowercase
        # by Postgres and fails with "relation ... does not exist" even
        # though the (quoted, mixed-case) table is right there.
        entry_table = connection.ops.quote_name(TimesheetEntry._meta.db_table)
        timesheet_table = connection.ops.quote_name(Timesheet._meta.db_table)

        with connection.cursor() as cursor:
            cursor.execute(f"""
                SELECT te.id, te.hours, t.user_id, t.status, t.submitted_at
                FROM {entry_table} te
                INNER JOIN {timesheet_table} t ON te.timesheet_id = t.id
                WHERE te.date >= %s AND te.date <= %s
                AND te.task_id IS NOT NULL
                AND te.hours IS NOT NULL
            """, [str(week_start), str(week_end)])
            
            raw_entries = cursor.fetchall()

        # Group by user (track seconds for HH:MM:SS formatting)
        from collections import defaultdict
        user_hours = defaultdict(lambda: {'total_seconds': 0, 'last_updated': None, 'status': None})
        
        for entry_id, hours_str, user_id, status, submitted_at in raw_entries:
            # Safely convert hours to seconds, handling invalid values
            try:
                hours_value = Decimal(str(hours_str)) if hours_str else Decimal('0')
                if hours_value == Decimal('0'):
                    continue
                    
                if user_id not in user_hours:
                    user = Account.objects.get(id=user_id)
                    user_hours[user_id]['user'] = user
                
                user_hours[user_id]['total_seconds'] += int(round(float(hours_value) * 3600))
                user_hours[user_id]['status'] = status
                
                # Track most recent update
                if submitted_at:
                    if not user_hours[user_id]['last_updated'] or submitted_at > user_hours[user_id]['last_updated']:
                        user_hours[user_id]['last_updated'] = submitted_at
                        
            except (ValueError, TypeError, InvalidOperation, Exception) as e:
                # Skip invalid hours values
                print(f"Skipping invalid entry {entry_id}: {e}")
                continue
        
        # If requested, include all employees with zero time
        if include_all:
            all_employees = Account.objects.filter(roles__role_name__in=["Employee"]).distinct()
            for emp in all_employees:
                if emp.id not in user_hours:
                    # Try to fetch a timesheet for status/last_updated
                    # Use only() to avoid loading related TimesheetEntry objects
                    ts = Timesheet.objects.only(
                        'id', 'user', 'status', 'submitted_at', 'week_start', 'week_end'
                    ).filter(
                        user=emp,
                        week_start__lte=week_end,
                        week_end__gte=week_start,
                    ).order_by('week_start').first()

                    user_hours[emp.id] = {
                        'user': emp,
                        'total_seconds': 0,
                        'status': ts.status if ts else None,
                        'last_updated': (ts.submitted_at if (ts and ts.submitted_at) else None)
                    }

        # Build response
        employees_data = []
        total_seconds_week = 0

        for user_id, data in user_hours.items():
            user = data['user']
            total_seconds = int(data['total_seconds'])
            total_seconds_week += total_seconds
            
            last_updated = data['last_updated'] or timezone.now()

            employees_data.append({
                "employee": {
                    "id": user.id,
                    "name": user.get_full_name() or user.username,
                    "username": user.username
                },
                "total_hours": round(total_seconds / 3600.0, 2),
                "total_seconds": total_seconds,
                "total_formatted": format_seconds(total_seconds)["formatted"],
                "status": data['status'],
                "last_updated": last_updated.isoformat()
            })

        # Generate week label
        week_label = f"{week_start.strftime('%B %d')} - {week_end.strftime('%B %d, %Y')} (Week {week_start.isocalendar()[1]})"

        response_data = {
            "week": {
                "start": week_start.isoformat(),
                "end": week_end.isoformat(),
                "label": week_label
            },
            "summary": {
                "total_employees": len(user_hours),
                "total_hours": round(total_seconds_week / 3600.0, 2),
                "total_seconds": total_seconds_week,
                "total_formatted": format_seconds(total_seconds_week)["formatted"],
            },
            "data": employees_data
        }

        return Response(response_data)

class ExtraHoursHistoryAPIView(APIView):
    """List approved/rejected extra hours requests."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        status_param = request.query_params.get("status", "approved,rejected")
        statuses = {s.strip().lower() for s in status_param.split(",") if s.strip()}
        allowed_statuses = {"approved", "rejected"}
        statuses = list(statuses & allowed_statuses)
        if not statuses:
            statuses = list(allowed_statuses)

        qs = TaskExtraHoursRequest.objects.filter(status__in=statuses).select_related(
            "task", "requested_by", "reviewed_by"
        )

        # Access control: PM/Admin see all; others see only their own
        is_pm_admin = user_has_any_role(request.user, ["Project Manager", "Admin"])
        if not is_pm_admin:
            qs = qs.filter(requested_by=request.user)

        # Optional filters
        task_id = request.query_params.get("task_id")
        if task_id:
            qs = qs.filter(task_id=task_id)

        user_id = request.query_params.get("user_id")
        if user_id:
            qs = qs.filter(requested_by_id=user_id)

        data = []
        for r in qs.order_by("-reviewed_at", "-id"):
            prev_alloc = r.previous_allocated_hours
            appr_alloc = r.approved_allocated_hours
            requested_hours = r.requested_hours
            data.append({
                "id": r.id,
                "task": r.task.title if r.task else None,
                "task_id": r.task.id if r.task else None,
                "requested_by": r.requested_by.username if r.requested_by else None,
                "requested_hours": requested_hours,
                "requested_formatted": format_seconds(int(float(requested_hours) * 3600))["formatted"] if requested_hours is not None else None,
                "previous_allocated_hours": prev_alloc,
                "previous_allocated_formatted": format_seconds(int(float(prev_alloc) * 3600))["formatted"] if prev_alloc is not None else None,
                "approved_allocated_hours": appr_alloc,
                "approved_allocated_formatted": format_seconds(int(float(appr_alloc) * 3600))["formatted"] if appr_alloc is not None else None,
                "status": r.status,
                "reviewed_by": r.reviewed_by.username if r.reviewed_by else None,
                "reviewed_at": r.reviewed_at.isoformat() if r.reviewed_at else None,
                "reason": r.reason,
            })

        return Response(data)


class MyTaskExtrasAPIView(APIView):
    """Upcoming deadlines and pending extra-hours count for the current user's personal dashboard."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        user = request.user
        today = timezone.now().date()

        upcoming = (
            Task.objects.filter(assigned_to=user, due_date__gte=today)
            .select_related("project")
            .order_by("due_date")[:5]
        )

        upcoming_deadlines = [
            {
                "id": task.id,
                "title": task.title,
                "due_date": task.due_date,
                "project_name": task.project.project_name if task.project else None,
                "status": task.status,
            }
            for task in upcoming
        ]

        extra_hours_pending = TaskExtraHoursRequest.objects.filter(
            requested_by=user, status="pending"
        ).count()

        return Response({
            "upcoming_deadlines": upcoming_deadlines,
            "extra_hours_pending": extra_hours_pending,
        })


class MyActiveTimerAPIView(APIView):
    """The current user's active timer (if any), for the personal dashboard widget."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        from .utils.timer import get_active_timer

        redis_task, redis_start = get_active_timer(request.user.id)
        if not redis_task:
            return Response({"has_active_timer": False, "task": None})

        try:
            task = Task.objects.select_related("project").get(id=int(redis_task))
        except Task.DoesNotExist:
            return Response({"has_active_timer": False, "task": None})

        redis_start_str = redis_start.decode() if isinstance(redis_start, bytes) else redis_start
        start_time = timezone.datetime.fromisoformat(redis_start_str)
        elapsed_seconds = int((timezone.now() - start_time).total_seconds())

        return Response({
            "has_active_timer": True,
            "task": {
                "id": task.id,
                "title": task.title,
                "project_name": task.project.project_name if task.project else None,
                "elapsed_seconds": elapsed_seconds,
                "formatted_time": format_seconds(elapsed_seconds)["formatted"],
            },
        })

        return Response(data)


class AdjustConsumedHoursAPIView(APIView):
    """
    Admin / Project Manager / Manager can correct a task's consumed hours.

    consumed_hours is derived from closed TaskTimerLog rows, so the correction
    is applied to those logs: an increase adds a closed adjustment log for the
    assignee, a decrease trims time off the most recent logs.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    ALLOWED_ROLES = ["Admin", "Project Manager", "Manager"]

    def post(self, request, task_id):
        from django.db import transaction
        from .utils.timer import get_active_timer

        if not user_has_any_role(request.user, self.ALLOWED_ROLES):
            return Response({"error": "Permission denied"}, status=403)

        task = get_object_or_404(Task, id=task_id)

        try:
            target_hours = Decimal(str(request.data.get("consumed_hours")))
        except (InvalidOperation, TypeError, ValueError):
            return Response({"error": "consumed_hours must be a number of hours"}, status=400)
        if not target_hours.is_finite() or target_hours < 0:
            return Response({"error": "consumed_hours cannot be negative"}, status=400)

        # Refuse while a timer is running, otherwise the running session would
        # be added on top of the corrected value when it is stopped.
        if TaskTimerLog.objects.filter(task=task, is_active=True).exists():
            return Response({"error": "Stop the running timer before adjusting consumed hours"}, status=400)
        if task.assigned_to_id:
            redis_task, _ = get_active_timer(task.assigned_to_id)
            if redis_task and int(redis_task) == task.id:
                return Response({"error": "Stop the running timer before adjusting consumed hours"}, status=400)

        target_seconds = int(round(target_hours * 3600))

        with transaction.atomic():
            logs = list(
                TaskTimerLog.objects.select_for_update().filter(
                    task=task,
                    is_active=False,
                    start_time__isnull=False,
                    end_time__isnull=False,
                ).order_by("-end_time")
            )
            current_seconds = int(sum((log.end_time - log.start_time).total_seconds() for log in logs))
            delta = target_seconds - current_seconds

            if delta > 0:
                now = timezone.now()
                TaskTimerLog.objects.create(
                    task=task,
                    user=task.assigned_to or request.user,
                    start_time=now - timedelta(seconds=delta),
                    end_time=now,
                    duration_minutes=delta // 60,
                    is_active=False,
                )
            elif delta < 0:
                to_remove = -delta
                for log in logs:
                    log_seconds = max(int((log.end_time - log.start_time).total_seconds()), 0)
                    if log_seconds <= to_remove:
                        to_remove -= log_seconds
                        log.delete()
                    else:
                        log.end_time -= timedelta(seconds=to_remove)
                        log.duration_minutes = (log_seconds - to_remove) // 60
                        log.save(update_fields=["end_time", "duration_minutes"])
                        to_remove = 0
                    if to_remove <= 0:
                        break

            task.modified_by = request.user
            task.save(update_fields=["modified_by", "modified_at"])

        task.refresh_from_db()
        return Response({
            "message": "Consumed hours updated",
            "previous_consumed_hours": round(current_seconds / 3600, 4),
            "task": TaskSerializer(task).data,
        }, status=200)


from .helpdesk_client import HelpdeskConfigError, HelpdeskError, fetch_tasks


def _helpdesk_tasks_response(for_project=None, keep=None, **extra):
    """The helpdesk's tasks as a response (only those `keep` accepts, when given). Helpdesk
    failures are 502/503 - never 401, which would log the Budgeting user out."""
    try:
        tasks, time_zone = fetch_tasks(for_project)
    except HelpdeskConfigError as exc:
        return Response({"error": str(exc), "configured": False}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    except HelpdeskError as exc:
        return Response({"error": str(exc), "configured": True}, status=status.HTTP_502_BAD_GATEWAY)
    if keep is not None:
        tasks = [t for t in tasks if keep(t)]
    return Response({
        **extra,
        "count": len(tasks),
        "time_zone": time_zone,
        "fetched_at": timezone.now(),
        "results": tasks,
    }, status=status.HTTP_200_OK)


class ProjectHelpdeskTasksAPIView(APIView):
    """
    GET /projects/<project_no>/helpdesk-tasks/ -> the helpdesk's tasks on this project, for
    Project Details > Tasks. Tasks are created and assigned in the helpdesk; this only reads them.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request, project_no):
        project = get_object_or_404(Project, project_no=project_no)
        return _helpdesk_tasks_response(for_project=project.project_no, project_id=project.project_no)


class HelpdeskTasksAPIView(APIView):
    """
    GET /helpdesk-tasks/ -> the helpdesk's tasks on every project, for Task Management.
    Same visibility as the old task list: Admin / Manager / Project Manager see every task,
    anyone else only the tasks assigned to their AIRA employee ID (none if not linked to AIRA).
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        user = request.user
        if user.roles.filter(role_name__in=["Admin", "Manager", "Project Manager"]).exists():
            return _helpdesk_tasks_response(scope="all")
        employee = getattr(user, 'hrms_employee', None)
        employee_id = employee.employee_id if employee else None
        return _helpdesk_tasks_response(
            keep=lambda t: bool(employee_id) and t["resource_type"] == "employee" and t["resource_code"] == employee_id,
            scope="mine",
        )
