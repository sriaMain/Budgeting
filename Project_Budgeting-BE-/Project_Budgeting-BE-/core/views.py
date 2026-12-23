import logging

from django.conf import settings
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework_simplejwt.authentication import JWTAuthentication

from .models import CallCenter, ProfitCenter, GLAccount, Notification
from .serializers import CallCenterSerializer, ProfitCenterSerializer, GLAccountSerializer, NotificationSerializer
from .email_service import send_email
from accounts.permissions import IsAccountAdmin

logger = logging.getLogger("core.email")


class MasterDataListCreateView(APIView):
    """Shared list/create/update/delete behaviour for the small lookup
    tables (Call Center, Profit Center, GL Account) used on Project and
    Pipeline forms. Subclasses only need to set `model` and `serializer_class`."""

    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    model = None
    serializer_class = None

    def get(self, request, pk=None):
        if pk is not None:
            try:
                instance = self.model.objects.get(pk=pk)
            except self.model.DoesNotExist:
                return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
            return Response(self.serializer_class(instance).data)

        active_only = request.query_params.get("active_only")
        queryset = self.model.objects.all()
        if active_only and active_only.lower() != "false":
            queryset = queryset.filter(is_active=True)

        serializer = self.serializer_class(queryset, many=True)
        return Response(serializer.data)

    def post(self, request):
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def put(self, request, pk):
        try:
            instance = self.model.objects.get(pk=pk)
        except self.model.DoesNotExist:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = self.serializer_class(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def delete(self, request, pk):
        try:
            instance = self.model.objects.get(pk=pk)
        except self.model.DoesNotExist:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

        instance.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class CallCenterListCreateView(MasterDataListCreateView):
    model = CallCenter
    serializer_class = CallCenterSerializer


class ProfitCenterListCreateView(MasterDataListCreateView):
    model = ProfitCenter
    serializer_class = ProfitCenterSerializer


class GLAccountListCreateView(MasterDataListCreateView):
    model = GLAccount
    serializer_class = GLAccountSerializer


class TestEmailAPIView(APIView):
    """
    API point for the configured email backend (see core/email_service.py
    and EMAIL_BACKEND/EMAIL_HOST_* in settings.py - currently plain SMTP).

    GET  -> which email backend is currently active.
    POST -> actually sends a test email through that backend, so delivery
            can be confirmed end-to-end without needing to trigger a real
            onboarding/invoice/invite email.

    Admins only: it sends from the company mailbox to any address. Responses name
    the server and sender, never the SMTP username's password; a failure is a
    short code and explanation (myproject/email_backend.describe_email_error).
    """
    permission_classes = [IsAuthenticated, IsAccountAdmin]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        return Response({
            "email_backend": settings.EMAIL_BACKEND,
            "email_host": settings.EMAIL_HOST,
            "email_port": settings.EMAIL_PORT,
            "email_use_tls": settings.EMAIL_USE_TLS,
            "email_use_ssl": settings.EMAIL_USE_SSL,
            "default_from_email": settings.DEFAULT_FROM_EMAIL,
            "credentials_configured": bool(settings.EMAIL_HOST_USER and settings.EMAIL_HOST_PASSWORD),
        })

    def post(self, request):
        to = request.data.get("to") or getattr(request.user, "email", None)
        if not to:
            return Response(
                {"error": "No recipient email - pass \"to\" in the request body, or set an email on your account."},
                status=status.HTTP_400_BAD_REQUEST
            )

        company_name = getattr(settings, "COMPANY_NAME", "the app")
        try:
            send_email(
                to=to,
                subject=f"Test email from {company_name}",
                html=(
                    "<p>This is a test email confirming the configured email "
                    f"backend ({settings.EMAIL_BACKEND}) is working.</p>"
                ),
            )
        except Exception as exc:
            from myproject.email_backend import describe_email_error
            code, message = describe_email_error(exc)
            logger.warning("Test email failed (%s).", code)
            return Response(
                {"error": "Failed to send test email.", "code": code, "detail": message},
                status=status.HTTP_502_BAD_GATEWAY
            )

        return Response({
            "message": "Test email sent.",
            "to": to,
            "email_backend": settings.EMAIL_BACKEND,
        }, status=status.HTTP_200_OK)


class NotificationListAPIView(APIView):
    """
    The header bell's data source. Notifications are created by
    core.notifications.notify() at the same trigger points the app's
    existing email tasks fire from (vendor approvals, task assignment, etc.)
    - see core/notifications.py.

    GET /notifications/?unread_only=true&limit=20&offset=0&module=vendor
    (offset/total/module serve the "View all" page; the bell uses limit only.)
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def get(self, request):
        try:
            limit = int(request.query_params.get("limit", 20))
        except (TypeError, ValueError):
            limit = 20
        limit = max(1, min(limit, 100))
        try:
            offset = max(0, int(request.query_params.get("offset", 0)))
        except (TypeError, ValueError):
            offset = 0

        queryset = Notification.objects.filter(recipient=request.user).select_related("actor").order_by("-created_at", "-id")
        if str(request.query_params.get("unread_only", "")).lower() == "true":
            queryset = queryset.filter(is_read=False)
        module = (request.query_params.get("module") or "").strip()
        if module:
            # "vendor" covers the older vendor_approval rows too.
            modules = ["vendor", "vendor_approval"] if module == "vendor" else [module]
            queryset = queryset.filter(category__in=modules)

        return Response({
            "results": NotificationSerializer(queryset[offset:offset + limit], many=True).data,
            "total": queryset.count(),
            "offset": offset,
            "limit": limit,
            "unread_count": Notification.objects.filter(recipient=request.user, is_read=False).count(),
        })


class NotificationMarkReadAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def post(self, request, pk):
        updated = Notification.objects.filter(pk=pk, recipient=request.user).update(is_read=True)
        if not updated:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response({"message": "Marked as read."})


class NotificationMarkAllReadAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [JWTAuthentication]

    def post(self, request):
        Notification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
        return Response({"message": "All notifications marked as read."})


# --------------------------------------------------------------------------- #
# Country configuration & lookups (shared by client / vendor / freelancer      #
# onboarding, including the public vendor and freelancer portals - so these    #
# are AllowAny and rate-limited per IP instead of per user).                   #
# --------------------------------------------------------------------------- #

from rest_framework.permissions import AllowAny  # noqa: E402
from rest_framework.throttling import ScopedRateThrottle  # noqa: E402

from . import countries as country_rules  # noqa: E402
from .lookups import lookup_ifsc, lookup_postal_code  # noqa: E402


class _PublicLookupView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "onboarding_lookup"

    def get_throttles(self):
        # The throttle keeps its history in Redis; a cache outage must not take the forms down.
        try:
            from django.core.cache import cache
            cache.get("throttle-healthcheck")
        except Exception:  # noqa: BLE001
            return []
        return super().get_throttles()


class CountryListAPIView(_PublicLookupView):
    """GET /api/countries/ -> every ISO country with dial code and local currency."""
    throttle_classes = []

    def get(self, request):
        return Response(country_rules.all_country_summaries())


class CountryConfigAPIView(_PublicLookupView):
    """GET /api/countries/<code>/ -> address, phone, tax, bank and currency rules for one country.
    `code` may be an ISO code or a country name."""
    throttle_classes = []

    def get(self, request, code):
        iso = country_rules.resolve_country(code)
        config = country_rules.country_config(iso) if iso else None
        if not config:
            return Response({"detail": "Unknown country."}, status=status.HTTP_404_NOT_FOUND)
        return Response(config)


class IfscLookupAPIView(_PublicLookupView):
    """GET /api/lookups/ifsc/<code>/ -> bank, branch and address for an Indian IFSC code."""

    def get(self, request, code):
        # A miss or an invalid code is a normal outcome for the form - always 200 with `found`.
        return Response(lookup_ifsc(code).as_dict())


class PostalCodeLookupAPIView(_PublicLookupView):
    """GET /api/lookups/postal-code/?country=<name|code>&code=<postal code>"""

    def get(self, request):
        result = lookup_postal_code(request.query_params.get("country", ""), request.query_params.get("code", ""))
        # A miss is a normal outcome for the form (keep manual entry) - always 200.
        return Response(result.as_dict())
