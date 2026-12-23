from django.shortcuts import render

# Create your views here.
from django.shortcuts import get_object_or_404
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework_simplejwt.authentication import JWTAuthentication
from accounts.permissions import IsAuthenticatedReadAdminWrite
from .models import PermissionCategory, Permission, Role
from .serializers import (
    PermissionCategorySerializer,
    PermissionSerializer,
    RoleWriteSerializer,
    RoleListSerializer,
    RoleDetailSerializer,
)
from .permission import HasPermissionCode
from django.core.cache import cache
from django.utils import timezone
import logging

logger = logging.getLogger(__name__)

# constants.py (or at top of views.py)
# Keep this versioned. The previous key could retain deleted or reseeded
# permission IDs in Redis and return them to the role editor.
ROLES_ACTIVE_CACHE_KEY = "roles_list_active_v3"
PERMISSION_TREE_CACHE_KEY = "permission_tree_v2"


class PermissionTreeView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    def get(self, request):
        cache_key = PERMISSION_TREE_CACHE_KEY
        try:
            data = cache.get(cache_key)
        except Exception as e:
            logger.warning(f"Cache get failed: {e}")
            data = None

        # ========== CACHE HIT ==========
        if data:
            response = Response(data)
            response['X-Cache'] = 'HIT'
            return response

        # ========== CACHE MISS - FETCH FROM DB ==========
        categories = PermissionCategory.objects.get_structured_permissions()
        serialized = PermissionCategorySerializer(categories, many=True).data

        try:
            cache.set(cache_key, serialized, timeout=3600)
        except Exception as e:
            logger.warning(f"Cache set failed: {e}")

        response = Response(serialized, status=status.HTTP_200_OK)
        response['X-Cache'] = 'MISS'
        return response


class CacheTestView(APIView):
    """Simple endpoint to demonstrate cache get/set behavior.

    - GET the endpoint: first request returns X-Cache: MISS and sets a short TTL
    - subsequent requests within the TTL return X-Cache: HIT
    """

    def get(self, request):
        cache_key = "cache_test_v1"
        try:
            value = cache.get(cache_key)
        except Exception as e:
            logger.warning(f"Cache get failed: {e}")
            value = None

        if value:
            resp = Response({"cache_key": cache_key, "value": value, "status": "HIT"}, status=status.HTTP_200_OK)
            resp['X-Cache'] = 'HIT'
            return resp

        now = timezone.now().isoformat()
        # short timeout for easy testing
        try:
            cache.set(cache_key, now, timeout=30)
        except Exception as e:
            logger.warning(f"Cache set failed: {e}")
        resp = Response({"cache_key": cache_key, "value": now, "status": "MISS"}, status=status.HTTP_200_OK)
        resp['X-Cache'] = 'MISS'
        return resp


class PermissionFlatListView(APIView):
    # permission_classes = [IsAuthenticated, HasPermissionCode]
    # permission_code = "roles.permissions.view"
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]
    def get(self, request):
        perms = (
            Permission.objects.filter(is_active=True)
            .select_related("category")
            .order_by("category__permission_category_name", "label")
        )
        serializer = PermissionSerializer(perms, many=True)
        return Response(serializer.data)


# ROLES_LIST_CACHE_KEY = "roles_list_v2"

class RoleListCreateView(APIView):
    # List: any logged-in user (user / HRMS screens read it). Create: admin only.
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticatedReadAdminWrite]

    def get(self, request):
        try:
            data = cache.get(ROLES_ACTIVE_CACHE_KEY)
        except Exception as e:
            logger.warning(f"Cache get failed: {e}")
            data = None

        if data:
            response = Response(data, status=status.HTTP_200_OK)
            response["X-Cache"] = "HIT"
            return response

        # ✅ BOTH active & inactive
        roles = Role.objects.all().order_by("role_name")

        serialized = RoleListSerializer(roles, many=True).data

        try:
            cache.set(ROLES_ACTIVE_CACHE_KEY, serialized, timeout=3600)
        except Exception as e:
            logger.warning(f"Cache set failed: {e}")

        response = Response(serialized, status=status.HTTP_200_OK)
        response["X-Cache"] = "MISS"
        return response




    def post(self, request):
        # permission_classes = [AllowAny]

        serializer = RoleWriteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        role = serializer.save()
        return Response(
            RoleDetailSerializer(role).data,
            status=status.HTTP_201_CREATED
        )



class RoleDetailView(APIView):
    # Read: any logged-in user. Edit / delete: admin only.
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticatedReadAdminWrite]


    permission_map = {
        "GET": "roles.view",
        "PUT": "roles.update",
        "PATCH": "roles.update",
        "DELETE": "roles.delete",
    }

    def get_object(self, pk):
        return get_object_or_404(
            Role.objects.prefetch_related("permissions"),
            pk=pk
        )

    def get(self, request, pk):
        role = self.get_object(pk)
        return Response(
            RoleDetailSerializer(role).data,
            status=status.HTTP_200_OK
        )

    def put(self, request, pk):
        role = self.get_object(pk)

        serializer = RoleWriteSerializer(
            role,
            data=request.data,
            partial=True
        )
        serializer.is_valid(raise_exception=True)
        updated_role = serializer.save()

        # ✅ Invalidate cache immediately after update
        try:
            cache.delete(ROLES_ACTIVE_CACHE_KEY)
        except Exception as e:
            logger.warning(f"Cache delete failed: {e}")

        return Response(
            RoleDetailSerializer(updated_role).data,
            status=status.HTTP_200_OK
        )

    

    def patch(self, request, pk):
        role = self.get_object(pk)
        serializer = RoleWriteSerializer(role, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        updated = serializer.save()
        try:
            cache.delete(ROLES_ACTIVE_CACHE_KEY)
        except Exception as e:
            logger.warning(f"Cache delete failed: {e}")
        return Response(
            RoleDetailSerializer(updated).data,
            status=status.HTTP_200_OK
        )

    def delete(self, request, pk):
        role = self.get_object(pk)
        role.is_active = False
        role.modified_by = request.user
        role.save(update_fields=["is_active", "modified_by", "modified_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)
