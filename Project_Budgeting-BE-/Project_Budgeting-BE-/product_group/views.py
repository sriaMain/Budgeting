
from decimal import Decimal

from .serializers import QuoteSummarySerializer
from .models import Quote
from django.db.models import Avg, Sum, Count
from roles.permission import HasPermissionCode
from django.shortcuts import render
from django.http import Http404
from .models import ProductGroup, Product_Services, Quote, Tax, UnitOfMeasure
from .serializers import (
    ProductGroupSerializer, ProductServicesSerializer, QuoteSerializer, ProductGroupWithModulesSerializer,
    TaxSerializer, UnitOfMeasureSerializer,
)
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated, AllowAny
from .drafts import DRAFT, SUBMITTED_STATUS, can_manage_draft, drafts_for
from rest_framework_simplejwt.authentication import JWTAuthentication
from django.core.mail import send_mail
from django.conf import settings
from django.template.loader import render_to_string
from django.utils.html import strip_tags
from .tasks import send_quote_email, send_quotation_status_change_email
from django.db.models import Q
from Project.models import Project

class CatalogPermissionMixin:
    """Products & Services catalog: any logged-in user can read (quotes, HRMS and profile screens
    load it); creating, editing and archiving needs catalog.manage."""
    authentication_classes = [JWTAuthentication]
    permission_code = 'catalog.manage'

    def get_permissions(self):
        if self.request.method in ('GET', 'HEAD', 'OPTIONS'):
            return [IsAuthenticated()]
        return [IsAuthenticated(), HasPermissionCode()]


class ProductGroupListCreateView(CatalogPermissionMixin, APIView):
    """Product categories ("Product Groups")."""

    def get(self, request, pk=None):
        # If pk is provided → return single product group
        if pk is not None:
            try:
                product_group = ProductGroup.objects.select_related('parent').get(pk=pk)
            except ProductGroup.DoesNotExist:
                return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

            serializer = ProductGroupSerializer(product_group)
            return Response(serializer.data, status=status.HTTP_200_OK)

        # If no pk → return all product groups (?status=active|archived narrows it)
        product_groups = ProductGroup.objects.select_related('parent').order_by('product_group_name')
        status_filter = request.query_params.get('status')
        if status_filter == 'active':
            product_groups = product_groups.filter(is_active=True)
        elif status_filter == 'archived':
            product_groups = product_groups.filter(is_active=False)
        serializer = ProductGroupSerializer(product_groups, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = ProductGroupSerializer(data=request.data)
        if serializer.is_valid():
            serializer.save(created_by=request.user)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def put(self, request, pk):
        try:
            product_group = ProductGroup.objects.get(pk=pk)
        except ProductGroup.DoesNotExist:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = ProductGroupSerializer(product_group, partial=True, data=request.data)
        if serializer.is_valid():
            serializer.save(modified_by=request.user)
            return Response(serializer.data, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    patch = put

    def delete(self, request, pk):
        """Archives the category (its products keep it); quotes and reports stay intact."""
        try:
            product_group = ProductGroup.objects.get(pk=pk)
        except ProductGroup.DoesNotExist:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

        product_group.is_active = False
        product_group.modified_by = request.user
        product_group.save(update_fields=['is_active', 'modified_by', 'updated_at'])
        return Response(ProductGroupSerializer(product_group).data, status=status.HTTP_200_OK)


def _catalog_queryset():
    return (
        Product_Services.objects
        .select_related('product_group__parent', 'uom', 'purchase_uom', 'sales_tax', 'purchase_tax',
                        'preferred_vendor', 'income_account', 'expense_account', 'created_by', 'modified_by')
        .annotate(
            quote_line_count=Count('quoteitem', distinct=True),
            invoice_line_count=Count('invoiceitem', distinct=True),
        )
    )


TRUE_VALUES = ('1', 'true', 'yes')
FALSE_VALUES = ('0', 'false', 'no')


class ProductServicesView(CatalogPermissionMixin, APIView):
    """Products & Services catalog (formerly "Modules").

    GET list returns a plain array (existing screens rely on that) and accepts optional filters:
    ?search= (name / internal reference / descriptions), ?category=<id>, ?product_type=, ?kind=service|product,
    ?status=active|archived (default: all), ?can_be_sold=, ?can_be_purchased=.
    DELETE archives - catalog items used on quotations / invoices are never deleted.
    """

    def get(self, request, pk=None):
        if pk is not None:
            try:
                product_services = _catalog_queryset().get(pk=pk)
            except Product_Services.DoesNotExist:
                return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

            serializer = ProductServicesSerializer(product_services, context={'request': request})
            return Response(serializer.data, status=status.HTTP_200_OK)

        qs = _catalog_queryset()
        params = request.query_params
        search = (params.get('search') or '').strip()
        if search:
            qs = qs.filter(
                Q(product_service_name__icontains=search)
                | Q(internal_reference__icontains=search)
                | Q(short_description__icontains=search)
                | Q(description__icontains=search)
                | Q(purchase_description__icontains=search)
            )
        if params.get('category'):
            qs = qs.filter(product_group_id=params['category'])
        if params.get('product_type'):
            qs = qs.filter(product_type=params['product_type'])
        # ?kind=service|product - the catalog's Services / Products tabs.
        if params.get('kind') == 'service':
            qs = qs.filter(product_type='service')
        elif params.get('kind') == 'product':
            qs = qs.exclude(product_type='service')
        if params.get('status') == 'active':
            qs = qs.filter(is_active=True)
        elif params.get('status') == 'archived':
            qs = qs.filter(is_active=False)
        for flag in ('can_be_sold', 'can_be_purchased'):
            value = (params.get(flag) or '').lower()
            if value in TRUE_VALUES:
                qs = qs.filter(**{flag: True})
            elif value in FALSE_VALUES:
                qs = qs.filter(**{flag: False})

        serializer = ProductServicesSerializer(qs, many=True, context={'request': request})
        return Response(serializer.data, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = ProductServicesSerializer(data=request.data, context={'request': request})
        if serializer.is_valid():
            item = serializer.save(created_by=request.user)
            return Response(
                ProductServicesSerializer(_catalog_queryset().get(pk=item.pk), context={'request': request}).data,
                status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    def put(self, request, pk):
        try:
            product_services = Product_Services.objects.get(pk=pk)
        except Product_Services.DoesNotExist:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = ProductServicesSerializer(
            product_services, partial=True, data=request.data, context={'request': request})
        if serializer.is_valid():
            serializer.save(modified_by=request.user)
            return Response(
                ProductServicesSerializer(_catalog_queryset().get(pk=pk), context={'request': request}).data,
                status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    patch = put

    def delete(self, request, pk):
        """Archive (same as POST .../archive/)."""
        return _set_catalog_item_active(request, pk, False)


def _set_catalog_item_active(request, pk, active):
    try:
        item = Product_Services.objects.get(pk=pk)
    except Product_Services.DoesNotExist:
        return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
    item.is_active = active
    item.modified_by = request.user
    item.save(update_fields=['is_active', 'modified_by', 'updated_at'])
    return Response(
        ProductServicesSerializer(_catalog_queryset().get(pk=pk), context={'request': request}).data,
        status=status.HTTP_200_OK)


class ProductServiceArchiveView(CatalogPermissionMixin, APIView):
    """POST product-services/<pk>/archive/ or /restore/. Archived items disappear from pickers;
    quotations and invoices that already use them are untouched."""

    def post(self, request, pk, action):
        return _set_catalog_item_active(request, pk, action == 'restore')


class CatalogPermissionsView(APIView):
    """What the signed-in user may do on the Products & Services screen."""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from .serializers import can_see_product_accounting
        user = request.user
        can_manage = bool(user.is_superuser or user.has_role_permission('catalog.manage'))
        return Response({"can_manage": can_manage, "can_view_accounting": can_see_product_accounting(request)})


RELATED_LIMIT = 10


class ProductServiceRelatedView(APIView):
    """GET product-services/<pk>/related/ - quotations, invoices, purchase orders and projects that
    use this catalog item (latest 10 of each, plus totals). Read-only."""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        from finances.models import Invoice, PurchaseOrder
        from Project.models import Project

        if not Product_Services.objects.filter(pk=pk).exists():
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

        quotes = (Quote.objects.filter(items__product_service_id=pk).exclude(status=DRAFT).distinct()
                  .select_related('client').order_by('-date_of_issue', '-quote_no'))
        invoices = (Invoice.objects.filter(items__product_service_id=pk).distinct()
                    .select_related('client').order_by('-issue_date', '-id'))
        orders = (PurchaseOrder.objects.filter(items__quote_item__product_service_id=pk).distinct()
                  .select_related('vendor').order_by('-issue_date', '-id'))
        projects = (Project.objects.filter(
            Q(created_from_quotation__items__product_service_id=pk) | Q(linked_quotes__items__product_service_id=pk)
        ).distinct().order_by('-start_date'))

        def amount(v):
            return str(v) if v is not None else None

        return Response({
            "quotations": {
                "count": quotes.count(),
                "results": [{
                    "id": q.quote_no, "name": q.quote_name, "status": q.status,
                    "client": q.client.company_name if q.client else None,
                    "date": q.date_of_issue, "total": amount(q.total_amount), "currency": q.currency,
                } for q in quotes[:RELATED_LIMIT]],
            },
            "invoices": {
                "count": invoices.count(),
                "results": [{
                    "id": i.id, "number": i.invoice_no, "status": i.status,
                    "client": i.client.company_name if i.client else None,
                    "date": i.issue_date, "total": amount(i.total_amount),
                } for i in invoices[:RELATED_LIMIT]],
            },
            "purchase_orders": {
                "count": orders.count(),
                "results": [{
                    "id": o.id, "number": o.po_no, "status": o.status,
                    "vendor": o.vendor.name if o.vendor else None,
                    "date": o.issue_date, "total": amount(o.total_amount),
                } for o in orders[:RELATED_LIMIT]],
            },
            "projects": {
                "count": projects.count(),
                "results": [{
                    "id": p.project_no, "name": p.project_name, "status": p.status,
                    "start_date": p.start_date, "end_date": p.end_date,
                } for p in projects[:RELATED_LIMIT]],
            },
        })


class CatalogResourceOptionsView(APIView):
    """AIRA HRMS department and designation names for a service's Resource & Delivery tab."""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from .serializers import hrms_resource_options
        departments, designations = hrms_resource_options()
        return Response({"departments": departments, "designations": designations})


class UnitOfMeasureListView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        qs = UnitOfMeasure.objects.all()
        if request.query_params.get('status') != 'all':
            qs = qs.filter(is_active=True)
        return Response(UnitOfMeasureSerializer(qs, many=True).data)


class TaxListCreateView(CatalogPermissionMixin, APIView):
    """Tax rates offered on catalog items. No delete - set is_active false to retire one."""

    def get(self, request, pk=None):
        if pk is not None:
            tax = Tax.objects.filter(pk=pk).first()
            if tax is None:
                return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
            return Response(TaxSerializer(tax).data)
        qs = Tax.objects.all()
        if request.query_params.get('status') != 'all':
            qs = qs.filter(is_active=True)
        return Response(TaxSerializer(qs, many=True).data)

    def post(self, request):
        serializer = TaxSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def put(self, request, pk):
        tax = Tax.objects.filter(pk=pk).first()
        if tax is None:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
        serializer = TaxSerializer(tax, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    patch = put

class ProductGroupNameListView(APIView):
    """
    API view to get a list of only the product group names.
    """
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        # Use values_list with flat=True to get a simple list of strings
        names = ProductGroup.objects.order_by('product_group_name').values_list('product_group_name', flat=True)
        return Response(names, status=status.HTTP_200_OK)
    
class ProductGroupWithModulesListView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        groups = ProductGroup.objects.prefetch_related(
            'products_services__uom', 'products_services__sales_tax')
        serializer = ProductGroupWithModulesSerializer(groups, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)
class PipelineDataAPIView(APIView):
    permission_classes = [AllowAny]
    # def get(self, request):
    #     quotes = Quote.objects.all()

    #     # Stats
    #     total_quotes = quotes.count()
    #     average_quote = quotes.aggregate(avg=Avg('total_amount'))['avg'] or 0
    #     total_sum = quotes.aggregate(sum=Sum('total_amount'))['sum'] or 0
    #     # For demo, margin is not calculated, set to 0
    #     total_margin = 0

    #     # Group quotes by stage/status
    #     stages = []
    #     for stage in ['Oppurtunity', 'Scoping', 'Proposal', 'Confirmed', 'Rejected', 'Closed', 'Cancelled']:
    #         stage_quotes = quotes.filter(status__iexact=stage)
    #         serializer = QuoteSummarySerializer(stage_quotes, many=True)
    #         stages.append({
    #             'stage': stage.lower(),
    #             'title': stage.capitalize(),
    #             'count': stage_quotes.count(),
    #             'total_sum': float(stage_quotes.aggregate(sum=Sum('total_amount'))['sum'] or 0),
    #             'quotes': serializer.data
    #         })

    #     data = {
    #         'stats': {
    #             'total_quotes': total_quotes,
    #             'average_quote': float(average_quote),
    #             'total_sum': float(total_sum),
    #             'total_margin': float(total_margin)
    #         },
    #         'stages': stages
    #     }
    #     return Response(data)

from django.db.models import Q, Avg, Sum
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny
from Project.models import Project
from .models import Quote
from .serializers import QuoteSummarySerializer


# class PipelineDataAPIView(APIView):
#     permission_classes = [AllowAny]

#     ALL_STAGES = [
#         'Oppurtunity',
#         'Scoping',
#         'Proposal',
#         'Confirmed',
#         'Rejected',
#         'Closed',
#         'Cancelled'
#     ]

#     def get_base_queryset(self, request):
#         """
#         Apply all filters EXCEPT status.
#         This queryset is used for stats.
#         """
#         queryset = Quote.objects.select_related("client").all()

#         clients = request.query_params.getlist('client')
#         search = request.query_params.get('search')
#         has_project = request.query_params.get('has_project')
#         min_amount = request.query_params.get('min_amount')
#         max_amount = request.query_params.get('max_amount')

#         # 🔹 CLIENT FILTER
#         if clients:
#             client_filter = Q()
#             for client in clients:
#                 if client.isdigit():
#                     client_filter |= Q(client_id=int(client))
#                 else:
#                     client_filter |= Q(client__company_name__icontains=client)
#             queryset = queryset.filter(client_filter)

#         # 🔹 SEARCH FILTER
#         if search:
#             queryset = queryset.filter(
#                 Q(quote_name__icontains=search)
#             )

#         # 🔹 AMOUNT FILTER
#         if min_amount:
#             queryset = queryset.filter(total_amount__gte=min_amount)

#         if max_amount:
#             queryset = queryset.filter(total_amount__lte=max_amount)

#         # 🔹 HAS PROJECT FILTER
#         if has_project is not None:
#             project_quotes = Project.objects.values_list(
#                 'created_from_quotation',
#                 flat=True
#             )

#             if has_project.lower() == 'true':
#                 queryset = queryset.filter(
#                     quote_no__in=project_quotes
#                 )
#             elif has_project.lower() == 'false':
#                 queryset = queryset.exclude(
#                     quote_no__in=project_quotes
#                 )

#         return queryset

#     def get(self, request):

#         # 🔹 Base dataset (NO status filter)
#         base_queryset = self.get_base_queryset(request)

#         # 🔹 Status filter only for stage visibility
#         requested_statuses = request.query_params.getlist('status')

#         # 📊 STATS (based on base_queryset ONLY)
#         stats_data = base_queryset.aggregate(
#             total_sum=Sum('total_amount'),
#             average_quote=Avg('total_amount')
#         )

#         total_quotes = base_queryset.count()

#         # 🧠 Load all filtered quotes once
#         quotes = list(base_queryset)

#         # 🔹 Prepare stage map
#         stage_map = {stage: [] for stage in self.ALL_STAGES}

#         for quote in quotes:
#             stage_map.get(quote.status, []).append(quote)

#         # 🔹 Decide which stages to show
#         if requested_statuses:
#             stages_to_render = requested_statuses
#         else:
#             stages_to_render = self.ALL_STAGES

#         stages_response = []

#         for stage in stages_to_render:
#             stage_quotes = stage_map.get(stage, [])

#             serializer = QuoteSummarySerializer(stage_quotes, many=True)

#             stage_total = sum(
#                 float(q.total_amount) for q in stage_quotes
#             )

#             stages_response.append({
#                 "stage": stage.lower(),
#                 "title": stage,
#                 "count": len(stage_quotes),
#                 "total_sum": stage_total,
#                 "quotes": serializer.data
#             })

#         return Response({
#         "stats": {
#             "total_quotes": total_quotes,
#             "revenue": float(total_revenue),
#             "expected_profit": float(expected_profit),
#             "avg_margin_percentage": float(round(avg_margin, 2)),
#             "average_quote": float(stats_data["average_quote"] or 0),
#         },
#         "stages": stages_response
#     })


# from decimal import Decimal
# from django.db.models import Q, Sum, Avg
# from rest_framework.views import APIView
# from rest_framework.response import Response
# from rest_framework.permissions import AllowAny


# class PipelineDataAPIView(APIView):
#     permission_classes = [AllowAny]

#     ALL_STAGES = [
#         'Oppurtunity',
#         'Scoping',
#         'Proposal',
#         'Confirmed',
#         'Rejected',
#         'Closed',
#         'Cancelled'
#     ]

#     def get_base_queryset(self, request):
#         queryset = Quote.objects.select_related(
#             "client",
#             "project__budget"   # 🔥 Important
#         ).all()

#         clients = request.query_params.getlist('client')
#         search = request.query_params.get('search')
#         has_project = request.query_params.get('has_project')
#         min_amount = request.query_params.get('min_amount')
#         max_amount = request.query_params.get('max_amount')

#         # CLIENT FILTER
#         if clients:
#             client_filter = Q()
#             for client in clients:
#                 if client.isdigit():
#                     client_filter |= Q(client_id=int(client))
#                 else:
#                     client_filter |= Q(client__company_name__icontains=client)
#             queryset = queryset.filter(client_filter)

#         # SEARCH FILTER
#         if search:
#             queryset = queryset.filter(
#                 Q(quote_name__icontains=search)
#             )

#         # AMOUNT FILTER
#         if min_amount:
#             queryset = queryset.filter(total_amount__gte=min_amount)

#         if max_amount:
#             queryset = queryset.filter(total_amount__lte=max_amount)

#         # HAS PROJECT FILTER
#         if has_project is not None:
#             if has_project.lower() == "true":
#                 queryset = queryset.filter(project__isnull=False)
#             elif has_project.lower() == "false":
#                 queryset = queryset.filter(project__isnull=True)

#         return queryset

#     def get(self, request):

#         base_queryset = self.get_base_queryset(request)
#         requested_statuses = request.query_params.getlist('status')

#         # =========================
#         # 📊 STATS SECTION
#         # =========================

#         stats_data = base_queryset.aggregate(
#             revenue=Sum('total_amount'),
#             average_quote=Avg('total_amount')
#         )

#         total_quotes = base_queryset.count()
#         total_revenue = stats_data["revenue"] or Decimal("0.00")

#         expected_profit = Decimal("0.00")

#         for quote in base_queryset:
#             project = getattr(quote, "project", None)

#             if project:
#                 budget_obj = getattr(project, "budget", None)

#                 if budget_obj and budget_obj.total_budget is not None:
#                     expected_profit += (
#                         quote.total_amount - budget_obj.total_budget
#                     )

#         if total_revenue > 0:
#             avg_margin = (expected_profit / total_revenue) * 100
#         else:
#             avg_margin = Decimal("0.00")

#         # =========================
#         # 📊 PIPELINE STAGES
#         # =========================

#         quotes = list(base_queryset)

#         stage_map = {stage: [] for stage in self.ALL_STAGES}

#         for quote in quotes:
#             stage_map.get(quote.status, []).append(quote)

#         if requested_statuses:
#             stages_to_render = requested_statuses
#         else:
#             stages_to_render = self.ALL_STAGES

#         stages_response = []

#         for stage in stages_to_render:
#             stage_quotes = stage_map.get(stage, [])

#             serializer = QuoteSummarySerializer(stage_quotes, many=True)

#             stage_total = sum(
#                 float(q.total_amount) for q in stage_quotes
#             )

#             stages_response.append({
#                 "stage": stage.lower(),
#                 "title": stage,
#                 "count": len(stage_quotes),
#                 "total_sum": stage_total,
#                 "quotes": serializer.data
#             })

#         return Response({
#             "stats": {
#                 "total_quotes": total_quotes,
#                 "revenue": float(total_revenue),
#                 "expected_profit": float(expected_profit),
#                 "avg_margin_percentage": float(round(avg_margin, 2)),
#                 "average_quote": float(stats_data["average_quote"] or 0),
#             },
#             "stages": stages_response
#         })

from decimal import Decimal
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny
from django.db.models import Q

from .models import Quote
from .serializers import QuoteSummarySerializer
from core.currency_utils import convert_to_inr


class PipelineDataAPIView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    ALL_STAGES = [
        "Oppurtunity",
        "Scoping",
        "Proposal",
        "Confirmed",
        "Rejected",
        "Closed",
        "Cancelled"
    ]

    def get_base_queryset(self, request):
        # Drafts are outside the sales pipeline: no stage, no counts, no totals.
        queryset = Quote.objects.select_related(
            "client",
            "project__budget"
        ).exclude(status=DRAFT)

        clients = request.query_params.getlist("client")
        search = request.query_params.get("search")
        has_project = request.query_params.get("has_project")
        min_amount = request.query_params.get("min_amount")
        max_amount = request.query_params.get("max_amount")

        # CLIENT FILTER
        if clients:
            client_filter = Q()
            for client in clients:
                if client.isdigit():
                    client_filter |= Q(client_id=int(client))
                else:
                    client_filter |= Q(client__company_name__icontains=client)
            queryset = queryset.filter(client_filter)

        # SEARCH FILTER
        if search:
            queryset = queryset.filter(
                Q(quote_name__icontains=search)
            )

        # AMOUNT FILTER
        if min_amount:
            queryset = queryset.filter(total_amount__gte=min_amount)

        if max_amount:
            queryset = queryset.filter(total_amount__lte=max_amount)

        # HAS PROJECT FILTER
        if has_project is not None:
            if has_project.lower() == "true":
                queryset = queryset.filter(project__isnull=False)
            elif has_project.lower() == "false":
                queryset = queryset.filter(project__isnull=True)

        return queryset

    def get(self, request):

        base_queryset = self.get_base_queryset(request)
        requested_statuses = request.query_params.getlist("status")

        quotes = list(base_queryset)

        # =========================
        # 📊 STATS (IN INR)
        # =========================

        total_quotes = len(quotes)
        total_revenue = 0
        expected_profit = 0

        for quote in quotes:

            quote_amount_inr = convert_to_inr(
                quote.total_amount,
                quote.currency
            )

            total_revenue += quote_amount_inr

            project = getattr(quote, "project", None)

            if project:
                budget_obj = getattr(project, "budget", None)

                if budget_obj and budget_obj.total_budget is not None:
                    expected_profit += (
                        quote_amount_inr -
                        float(budget_obj.total_budget)
                    )

        average_quote = (
            total_revenue / total_quotes if total_quotes else 0
        )

        avg_margin = (
            (expected_profit / total_revenue) * 100
            if total_revenue > 0 else 0
        )

        # =========================
        # 📊 PIPELINE STAGES
        # =========================

        stage_map = {stage: [] for stage in self.ALL_STAGES}

        for quote in quotes:
            stage_map.get(quote.status, []).append(quote)

        stages_to_render = (
            requested_statuses if requested_statuses else self.ALL_STAGES
        )

        stages_response = []

        for stage in stages_to_render:
            stage_quotes = stage_map.get(stage, [])

            serializer = QuoteSummarySerializer(
                stage_quotes,
                many=True
            )

            stage_total = sum(
                convert_to_inr(q.total_amount, q.currency)
                for q in stage_quotes
            )

            stages_response.append({
                "stage": stage.lower(),
                "title": stage,
                "count": len(stage_quotes),
                "total_sum": round(stage_total, 2),
                "quotes": serializer.data
            })

        return Response({
            # Shown on the Pipeline page's Drafts button (the user's own drafts; admins: all).
            "draft_count": drafts_for(request.user, Quote.objects.all()).count(),
            "stats": {
                "total_quotes": total_quotes,
                "revenue": round(total_revenue, 2),
                "expected_profit": round(expected_profit, 2),
                "avg_margin_percentage": round(avg_margin, 2),
                "average_quote": round(average_quote, 2),
            },
            "stages": stages_response
        })



from rest_framework.permissions import AllowAny
from .models import QuoteItem
class QuoteStatusChoicesView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    def get(self, request):
        choices = [{"value": c[0], "label": c[1]} for c in Quote.STATUS_CHOICES if c[0] != DRAFT]
        return Response(choices)
    
class QuoteItemUnitChoicesView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    def get(self, request):
        choices = [{"value": c[0], "label": c[1]} for c in QuoteItem.UNIT_CHOICES]
        return Response(choices)
    

# --- QUOTATION VIEWS ---

class QuoteListCreateView(APIView):
    """
    API view to list all quotes or create a new one.
    """
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        quotes = Quote.objects.exclude(status=DRAFT).order_by('-date_of_issue')
        project_id = request.query_params.get('project')
        if project_id:
            quotes = quotes.filter(linked_project_id=project_id)
        serializer = QuoteSerializer(quotes, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = QuoteSerializer(data=request.data)
        if serializer.is_valid():
            # Pass the user from the request to the serializer's create method
            quote = serializer.save(created_by=request.user, author=request.user)
            from core import activity
            activity.quote_created(quote, request.user)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class QuoteDetailView(APIView):
    """
    API view to retrieve, update or delete a quote instance.
    """
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get_object(self, pk):
        try:
            quote = Quote.objects.get(pk=pk)
        except Quote.DoesNotExist:
            raise Http404
        # Someone else's draft is private: answer as if it doesn't exist.
        if quote.status == DRAFT and not can_manage_draft(self.request.user, quote):
            raise Http404
        return quote

    def get(self, request, pk):
        quote = self.get_object(pk)
        from .serializers import QuoteDetailSerializer
        serializer = QuoteDetailSerializer(quote)
        return Response(serializer.data)

    

    # def put(self, request, pk):
    #     quote = self.get_object(pk)

    #     # 🔹 STEP 1: store old status BEFORE update
    #     old_status = quote.status

    #     serializer = QuoteSerializer(quote, data=request.data, partial=True)
    #     if serializer.is_valid():
    #         requested_status = serializer.validated_data.get('status')

    #         # Block no-op status updates if the same status is explicitly sent
    #         if requested_status is not None and requested_status == old_status:
    #             return Response(
    #                 {"error": f"Status is already '{old_status}'. No change applied."},
    #                 status=status.HTTP_400_BAD_REQUEST,
    #             )

    #         serializer.save(modified_by=request.user)

    #         # 🔹 STEP 2: check status AFTER update
    #         new_status = serializer.instance.status

    #         # 🔥 STEP 3: trigger Celery task ONLY if status changed
    #         if old_status != new_status:
    #             send_quotation_status_change_email.delay(
    #                 quote.pk,
    #                 old_status,
    #                 new_status
    #             )

    #         return Response(serializer.data)

    #     return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
    def put(self, request, pk):
        quote = self.get_object(pk)
        old_status = quote.status

        serializer = QuoteSerializer(
            quote, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)

        requested_status = serializer.validated_data.get("status")

        if requested_status and requested_status == old_status:
            return Response(
                {"error": f"Quote is already in '{old_status}' status."},
                status=status.HTTP_200_OK
            )

        # Only a Confirmed quote may be moved to Closed; every other stage
        # must go through Confirmed first.
        if requested_status == "Closed" and old_status != "Confirmed":
            return Response(
                {"error": "Only Confirmed quotes can be moved to Closed."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # A Confirmed quote can only move to Closed once it is fully paid.
        if requested_status == "Closed" and old_status == "Confirmed":
            from finances.models import Invoice

            invoices = Invoice.objects.filter(quote=quote).exclude(status="Cancelled")
            total_balance = invoices.aggregate(
                total=Sum("balance_amount")
            )["total"] or Decimal("0.00")

            quote_total = quote.total_amount or Decimal("0.00")
            is_fully_paid = quote_total <= Decimal("0.00") or (
                invoices.exists() and total_balance <= Decimal("0.00")
            )

            if not is_fully_paid:
                return Response(
                    {"error": "The payment was not cleared. This quote cannot be closed until the full amount is paid."},
                    status=status.HTTP_400_BAD_REQUEST
                )

        from core import activity
        before = activity.quote_snapshot(quote)
        quote = serializer.save(modified_by=request.user)
        activity.quote_updated(quote, request.user, before)

        return Response(serializer.data, status=status.HTTP_200_OK)





    def delete(self, request, pk):
        quote = self.get_object(pk)
        # Only drafts can be deleted (by their creator or an admin - get_object hides the rest).
        # A quote in the pipeline may have projects, invoices or POs, so it is closed or
        # cancelled instead of deleted.
        if quote.status != DRAFT:
            return Response(
                {"error": "Only draft quotations can be deleted. Cancel or close this quotation instead."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        quote.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class QuoteDraftListView(APIView):
    """GET /quotes/drafts/ - the user's draft quotations (admins: every draft), newest change first."""
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from .serializers import DraftQuoteSerializer
        drafts = drafts_for(request.user, Quote.objects.select_related("client", "created_by"))
        return Response(DraftQuoteSerializer(drafts, many=True).data)


class QuoteSubmitView(QuoteDetailView):
    """POST /quotes/<pk>/submit/ - move a draft into the pipeline at Opportunity.

    Runs the same checks as Save Quotation on the saved draft (name, dates, client,
    at least one line, a future end date); all its data is kept as is.
    """
    http_method_names = ["post", "options"]

    def post(self, request, pk):
        quote = self.get_object(pk)
        if quote.status != DRAFT:
            return Response({"error": "Only a draft can be submitted."}, status=status.HTTP_400_BAD_REQUEST)
        serializer = QuoteSerializer(quote, data={"status": SUBMITTED_STATUS}, partial=True)
        serializer.is_valid(raise_exception=True)
        from core import activity
        before = activity.quote_snapshot(quote)
        quote = serializer.save(modified_by=request.user)
        activity.quote_updated(quote, request.user, before)
        return Response(serializer.data, status=status.HTTP_200_OK)






    


class SendQuoteEmailView(APIView):
    """
    A view to send the quote details to the client via email.
    """
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get_object(self, pk):
        try:
            return Quote.objects.get(pk=pk)
        except Quote.DoesNotExist:
            raise Http404

    
    def post(self, request, pk):
        quote = self.get_object(pk)

        if quote.status == DRAFT:
            return Response(
                {"error": "A draft can't be sent. Submit it to the pipeline first."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not quote.client or not quote.client.email:
            return Response(
                {"error": "No Point of Contact with an email address is associated with this quote."},
                status=status.HTTP_400_BAD_REQUEST
            )

        recipient_email = quote.client.email
        sender = request.user
        sender_name = sender.get_full_name() or sender.username or 'The Team'

        # No web link is sent - the quotation goes out only as the attached
        # PDF (same document as the "Download PDF" button), never a URL to
        # click, per the customer-facing "no quotation link" requirement.
        send_quote_email(
            quote_id=quote.pk,
            sender_name=sender_name,
            sender_designation=getattr(sender, 'position', '') or '',
            sender_email=sender.email or '',
        )
        return Response({"success": f"Quote is being sent to {recipient_email}."}, status=status.HTTP_200_OK)
    


def _quote_money(value):
    try:
        return f"{float(value):,.2f}"
    except (TypeError, ValueError):
        return "0.00"


def quote_reference_for(quote):
    """Canonical human-facing reference for a quote - used by the PDF, the
    download filename, and the "Send Quotation" email so they never drift
    apart into different numbering schemes."""
    return f"QUO-{quote.quote_no:06d}"


def generate_quote_pdf(quote):
    """Builds the quotation PDF for a Quote instance. Single source of truth
    for quote PDF generation - both the download endpoint and the "Send
    Quotation" email attach this exact same output, so there is never a
    second/divergent quotation document floating around."""
    from xhtml2pdf import pisa
    from io import BytesIO
    import os

    logo_path = os.path.join(settings.BASE_DIR, 'static', 'img', 'sria_logo.png')

    client = quote.client
    address_parts = []
    client_email = ''
    client_phone = ''
    client_gstin = ''
    if client:
        address_parts = [p for p in (
            client.street_address, client.city, client.state, client.postal_code, client.country
        ) if p]
        client_email = client.email
        client_phone = str(client.mobile_number) if client.mobile_number else ''
        client_gstin = client.gstin

    items = [
        {
            'description': item.description,
            'quantity': item.quantity,
            'unit': item.unit,
            'price_per_unit': _quote_money(item.price_per_unit),
            'amount': _quote_money(item.amount),
        }
        for item in quote.items.all()
    ]

    # total = (sub total - discount) + tax, see Quote.calculate_totals.
    discount_amount = quote.discount_amount or Decimal("0.00")
    taxable_amount = quote.sub_total - discount_amount
    tax_amount = quote.total_amount - taxable_amount

    context = {
        'quote_no': quote.quote_no,
        'quote_reference': quote_reference_for(quote),
        'quote_name': quote.quote_name,
        'date_of_issue': quote.date_of_issue,
        'due_date': quote.due_date,
        'status': quote.status,
        'author': quote.author,
        'currency': quote.currency,
        'client_name': client.company_name if client else '',
        'client_address': ', '.join(address_parts),
        'client_email': client_email,
        'client_phone': client_phone,
        'client_gstin': client_gstin,
        'sub_total': _quote_money(quote.sub_total),
        'tax_percentage': quote.tax_percentage,
        'tax_amount': _quote_money(tax_amount),
        'discount_percentage': quote.discount_percentage,
        'discount_amount': _quote_money(discount_amount) if discount_amount > 0 else None,
        'taxable_amount': _quote_money(taxable_amount),
        'total_amount': _quote_money(quote.total_amount),
        'in_house_cost': _quote_money(quote.in_house_cost),
        'outsourced_cost': _quote_money(quote.outsourced_cost),
        'invoiced_sum': _quote_money(quote.invoiced_sum),
        'to_be_invoiced_sum': _quote_money(quote.to_be_invoiced_sum),
        'items': items,
        'logo_path': logo_path,
    }
    html_string = render_to_string('quote_invoice.html', context)
    pdf_buffer = BytesIO()
    pisa.CreatePDF(html_string, pdf_buffer)
    return pdf_buffer.getvalue()


# CBV for PDF Invoice Download
class QuoteInvoiceDownloadView(APIView):
    # Was public: anyone could download any quote by guessing its id.
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        from django.http import HttpResponse
        from .models import Quote
        from django.shortcuts import get_object_or_404

        quote = get_object_or_404(Quote, pk=pk)
        if quote.status == DRAFT and not can_manage_draft(request.user, quote):
            raise Http404
        pdf_file = generate_quote_pdf(quote)
        response = HttpResponse(pdf_file, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="quote_{quote.quote_no}.pdf"'
        return response