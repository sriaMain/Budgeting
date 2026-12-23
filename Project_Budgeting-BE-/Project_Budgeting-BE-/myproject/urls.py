"""Root URL configuration of the Project Budgeting backend (ROOT_URLCONF = "myproject.urls").

Each module's urls.py is included under its prefix. Django tries patterns top to bottom:
specific prefixes first, then the modules sharing the plain "api/" prefix, and the DEBUG
static/media helpers last.

"/" and "/api/" are the endpoint index (core/endpoint_index.py; 404 unless
ENDPOINT_INDEX_ENABLED). /api/schema/ and /api/docs/ are the OpenAPI schema and Swagger UI
(myproject/views.py; staff-only unless API_DOCS_PUBLIC). /favicon.ico answers 204.
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from core.endpoint_index import endpoint_index_view

from .views import DocsSchemaView, DocsSwaggerView, favicon

urlpatterns = [
    # Service routes, ahead of the "api/" includes so they always win.
    path('', endpoint_index_view, name='endpoint-index'),
    path('api/', endpoint_index_view, name='api-endpoint-index'),
    path('api/schema/', DocsSchemaView.as_view(), name='api-schema'),
    path('api/docs/', DocsSwaggerView.as_view(url_name='api-schema'), name='api-docs'),
    path('favicon.ico', favicon, name='favicon'),
    path('admin/', admin.site.urls),
    path('api/accounts/', include('accounts.urls')),
    path('api/roles/', include('roles.urls')),
    path('api/vendor-onboarding/', include('vendor_onboarding.urls')),
    path('api/freelancer-onboarding/', include('freelancer_onboarding.urls')),
    path('api/hrms/', include('hrms_integration.urls')),
    # Server-to-server APIs (X-API-Key): AIRA HRMS, then the helpdesk application.
    path('api/v1/', include('hrms_integration.external_urls')),
    path('api/v1/', include('Project.external_urls')),
    # Modules sharing the plain "api/" prefix (relative order kept).
    path('api/', include('core.urls')),
    path('api/', include('product_group.urls')),
    path('api/', include('client.urls')),
    path('api/', include('Project.urls')),
    path('api/', include('finances.urls')),
    path('api/', include('Reports.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
