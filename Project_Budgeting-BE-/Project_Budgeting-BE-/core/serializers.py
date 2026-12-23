from rest_framework import serializers
from .models import CallCenter, ProfitCenter, GLAccount, Notification


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = [
            "id", "category", "module", "action", "object_id", "actor_name",
            "title", "message", "link", "is_read", "created_at",
        ]

    module = serializers.CharField(source="category", read_only=True)
    actor_name = serializers.SerializerMethodField()

    def get_actor_name(self, obj):
        actor = obj.actor
        if not actor:
            return ""
        return (actor.get_full_name() or "").strip() or actor.username


class CallCenterSerializer(serializers.ModelSerializer):
    class Meta:
        model = CallCenter
        fields = ["id", "code", "name", "is_active", "created_at", "updated_at"]


class ProfitCenterSerializer(serializers.ModelSerializer):
    class Meta:
        model = ProfitCenter
        fields = ["id", "code", "name", "is_active", "created_at", "updated_at"]


class GLAccountSerializer(serializers.ModelSerializer):
    class Meta:
        model = GLAccount
        fields = [
            "id",
            "code",
            "name",
            "account_type",
            "odoo_account_id",
            "is_active",
            "created_at",
            "updated_at",
        ]
