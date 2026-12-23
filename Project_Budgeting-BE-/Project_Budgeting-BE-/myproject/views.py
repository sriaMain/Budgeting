"""Service-level views: OpenAPI schema, Swagger UI, favicon. The endpoint index at "/" and
"/api/" is core/endpoint_index.py."""
from django.http import HttpResponse
from drf_spectacular.utils import extend_schema
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.response import Response

from .api_docs import docs_permission_classes, get_schema


class DocsSchemaView(SpectacularAPIView):
    """GET /api/schema/ - the OpenAPI 3 schema (YAML; JSON with ?format=json)."""

    def get_permissions(self):
        return [permission() for permission in docs_permission_classes()]

    @extend_schema(exclude=True)
    def get(self, request, *args, **kwargs):
        # Generated once per process (routes only change on restart) instead of on every request.
        return Response(get_schema(), headers={
            "Content-Disposition": f'inline; filename="{self._get_filename(request, None)}"'})


class DocsSwaggerView(SpectacularSwaggerView):
    """GET /api/docs/ - interactive Swagger UI over /api/schema/."""

    def get_permissions(self):
        return [permission() for permission in docs_permission_classes()]


def favicon(request):
    # No favicon for an API-only service; 204 stops the 404 noise in the logs.
    return HttpResponse(status=204)
