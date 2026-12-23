"""OpenAPI support for /api/schema/ and /api/docs/ (Swagger UI), via drf-spectacular.

* BudgetingAutoSchema - Swagger tags by module (MODULE_RULES: URL prefix -> module name; a
  route no rule matches falls back to its Django app), the X-API-Key scheme on the
  server-to-server endpoints, and request/response serializers read from each handler's code
  when a plain APIView declares none.
* get_schema() - the schema, generated once per process.
* docs_permission_classes() - who may open the schema and Swagger UI: anyone while
  API_DOCS_PUBLIC is true (default: DEBUG), staff otherwise.

The endpoint index at "/" and "/api/" is core/endpoint_index.py.
"""
import functools
import inspect
import re
import threading

from django.conf import settings
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.utils import OpenApiResponse
from rest_framework.permissions import AllowAny, IsAdminUser

# (regex on the path below /api/ in "{param}" form, module). First match wins, so the more
# specific rules come first. Only names - the endpoints themselves come from the URLconf.
MODULE_RULES = [
    (r"^$|^(docs|schema)/", "API Documentation"),
    (r"^(test|test-email|roles/cache-test)/", "Diagnostics"),
    (r"^accounts/(login|otp-request|verify-otp|reset-password|resend-otp|refresh|logout)/", "Authentication"),
    (r"^accounts/users/", "Users"),
    (r"^dashboard/|^finance/overview/", "Dashboard"),
    (r"^reports/", "Reports"),
    (r"^notifications/", "Notifications"),
    (r"^search/", "Global Search"),
    (r"^v1/(project-assignments|resource-assignments)/", "External API - AIRA HRMS"),
    (r"^v1/", "External API - Helpdesk"),
    (r"^vendor-onboarding/", "Vendor Onboarding"),
    (r"^accounts/vendors/", "Vendors"),
    (r"^freelancer-onboarding/", "Freelancers"),
    (r"^hrms/", "Employees (HRMS)"),
    (r"^roles/", "Roles & Permissions"),
    (r"^(client|pocs|company-tags)(/|$)", "Clients"),
    (r"^(tasks|timesheet|task-status-choices|helpdesk-tasks|services/users)/|^projects/[^/]+/helpdesk-tasks/",
     "Tasks & Time"),
    (r"(^|/)purchase-orders/", "Purchase Orders"),
    (r"^(quotes|quotations|quote-status-choices|quote-item-unit-choices|pipeline-data)/", "Quotations"),
    (r"^(invoices|public/invoice)/|^projects/[^/]+/(invoices|generate-tm-invoice)/|/create-invoice/", "Invoices"),
    (r"^vendor-bills/|^projects/[^/]+/outgoing-payments/", "Vendor Bills"),
    (r"^(expenses|attachments)/|^projects/[^/]+/(payments|payments-list|cost-entries|expenses|attachments"
     r"|financial-audit-log)/", "Payments & Expenses"),
    (r"^(product-groups|product-services|catalog-resource-options|catalog-permissions|product-group-names"
     r"|product-groups-with-modules|units-of-measure|taxes)(/|$)", "Services & Catalog"),
    (r"^(projects|budgets|budget-lines|project-names|project-status-choices)(/|$)", "Projects"),
    (r"^(accounts/currencies|countries|country-codes|lookups|call-centers|profit-centers|gl-accounts)/",
     "Settings & Master Data"),
]
_COMPILED_RULES = [(re.compile(rx), name) for rx, name in MODULE_RULES]
MODULE_ORDER = [name for _, name in MODULE_RULES]
_COMPILED_RULES = [(re.compile(rx), name) for rx, name in MODULE_RULES]

_cache_lock = threading.Lock()
_cache = {}


def docs_public():
    return getattr(settings, "API_DOCS_PUBLIC", settings.DEBUG)


def docs_permission_classes():
    """DRF permissions for the Swagger and schema views - same rule as the index."""
    return [AllowAny] if docs_public() else [IsAdminUser]


def module_for(path, app_label=""):
    rel = path.lstrip("/")
    if rel.startswith("api/"):
        rel = rel[4:]
    elif rel == "api":
        rel = ""
    for rx, name in _COMPILED_RULES:
        if rx.search(rel):
            return name
    return (app_label or "Other").replace("_", " ").title()


class BudgetingAutoSchema(AutoSchema):
    """drf-spectacular schema with Swagger tags = the index's modules, and the X-API-Key
    scheme on the server-to-server endpoints (their key check is a permission class, which
    spectacular can't see as authentication)."""

    def get_tags(self):
        return [module_for(self.path, self.view.__class__.__module__.split(".")[0])]

    def get_auth(self):
        if _uses_api_key(_permission_names(self.view.__class__)):
            return [{"ApiKeyAuth": []}]
        return super().get_auth()

    # Most views here are plain APIViews that build their serializer inside the handler, which
    # spectacular can't see. When the view declares none, read it from the handler's code:
    # the request body is the serializer built with data=..., the response is the serializer
    # whose .data the handler returns. Nothing is guessed beyond what the code does.
    def get_request_serializer(self):
        declared = super().get_request_serializer()
        if declared is not None:
            return declared
        return _handler_serializers(self.view.__class__, self.method)["request"]

    def get_response_serializers(self):
        declared = super().get_response_serializers()
        if declared is not None or self.method == "DELETE":
            return declared
        found = _handler_serializers(self.view.__class__, self.method)
        returned = found["responses"]
        # One handler often serves both /things/ (list) and /things/{id}/ (one item): then only
        # a serializer of the matching shape describes this URL.
        has_params = "{" in self.path
        chosen = next((r for r in returned if r["many"] != has_params), None)
        if chosen is None and returned and not found["dual"]:
            chosen = returned[0]
        code = 201 if self.method == "POST" and found["created"] else 200
        if chosen is None:
            return {code: OpenApiResponse(description="JSON response built by the view (no serializer declared).")}
        return {code: _instantiate(chosen["class"], chosen["many"])}


_ARGS = r"\(([^()]*(?:\([^()]*\)[^()]*)*)\)"
_ASSIGN_RX = re.compile(r"\b(\w+)\s*=\s*([A-Z]\w*Serializer)\s*" + _ARGS)
_CALL_RX = re.compile(r"\b([A-Z]\w*Serializer)\s*" + _ARGS)
_RETURN_VAR_RX = re.compile(r"(?:\bResponse|get_paginated_response)\(\s*(?:data\s*=\s*)?(\w+)\.data\b")
_RETURN_INLINE_RX = re.compile(r"(?:\bResponse|get_paginated_response)\(\s*(?:data\s*=\s*)?([A-Z]\w*Serializer)\s*"
                               + _ARGS + r"\.data\b")


def _instantiate(klass, many):
    if not many:
        return klass
    try:
        return klass(many=True)
    except Exception:  # a serializer whose __init__ needs request context - document one item
        return klass


@functools.lru_cache(maxsize=None)
def _handler_serializers(view_cls, method):
    """{'request': serializer class | None, 'responses': [{class, many}], 'created': bool}."""
    from rest_framework.serializers import BaseSerializer

    empty = {"request": None, "responses": [], "created": False, "dual": False}
    handler = getattr(view_cls, method.lower(), None)
    if handler is None:
        return empty
    try:
        source = inspect.getsource(handler)
    except (OSError, TypeError):
        return empty
    source = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    try:  # get(self, request, pk=None) serves the list and the item URL
        dual = any(p.default is None for p in inspect.signature(handler).parameters.values())
    except (TypeError, ValueError):
        dual = False
    namespace = vars(inspect.getmodule(handler) or inspect.getmodule(view_cls))

    def serializer(name):
        klass = namespace.get(name)
        return klass if isinstance(klass, type) and issubclass(klass, BaseSerializer) else None

    def many(args):
        return bool(re.search(r"\bmany\s*=\s*True", args))

    request = None
    for name, args in _CALL_RX.findall(source):
        if serializer(name) and re.search(r"\bdata\s*=", args):
            request = serializer(name)
            break

    assigned = {}
    for var, name, args in _ASSIGN_RX.findall(source):
        if serializer(name):
            assigned.setdefault(var, []).append({"class": serializer(name), "many": many(args)})
    responses, seen = [], set()

    def add(item):
        key = (item["class"], item["many"])
        if key not in seen:
            seen.add(key)
            responses.append(item)

    for match in sorted(list(_RETURN_VAR_RX.finditer(source)) + list(_RETURN_INLINE_RX.finditer(source)),
                        key=lambda m: m.start()):
        groups = match.groups()
        if len(groups) == 1:
            for item in assigned.get(groups[0], []):
                add(item)
        elif serializer(groups[0]):
            add({"class": serializer(groups[0]), "many": many(groups[1])})
        if "get_paginated_response" in match.group(0) and responses:
            responses[-1] = {**responses[-1], "many": True}
    return {"request": request, "responses": responses, "dual": dual,
            "created": bool(re.search(r"HTTP_201_CREATED|status\s*=\s*201", source))}


def _flatten_permissions(perms):
    for perm in perms or []:
        # `A & B` / `A | B` compose into OperandHolder objects
        if hasattr(perm, "op1_class"):
            yield from _flatten_permissions([perm.op1_class, perm.op2_class])
        elif hasattr(perm, "op1"):
            yield from _flatten_permissions([perm.op1, getattr(perm, "op2", None)])
        elif perm is not None:
            yield perm


def _permission_names(view_cls):
    perms = getattr(view_cls, "permission_classes", None)
    if perms is None:
        return []
    return [getattr(p, "__name__", type(p).__name__) for p in _flatten_permissions(perms)]


def _uses_api_key(names):
    return any(re.search(r"api_?key", n, re.I) for n in names)


def get_schema():
    """The OpenAPI schema, generated once per process and shared by /api/schema/ and the index."""
    with _cache_lock:
        if "schema" not in _cache:
            from drf_spectacular.generators import SchemaGenerator

            _cache["schema"] = SchemaGenerator().get_schema(request=None, public=True)
        return _cache["schema"]
