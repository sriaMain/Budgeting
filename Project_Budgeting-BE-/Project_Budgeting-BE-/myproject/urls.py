"""Root URL configuration of the Project Budgeting backend (ROOT_URLCONF = "myproject.urls").

Each module's urls.py is included under its prefix. Django tries patterns top to bottom:
specific prefixes first, then the modules sharing the plain "api/" prefix, and the DEBUG
static/media helpers last. "/" and "/api/" have no view and return 404.
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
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
