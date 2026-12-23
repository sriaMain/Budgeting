import secrets

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from datetime import timedelta

from accounts.models import Vendor
from .models import (
    VendorAccessToken, VendorAccessLog, VendorChangeRequest,
    VendorSubmissionVersion, VendorApprovalWorkflowConfig, VendorApprovalInstance,
    VendorApprovalHistory,
)


class InvalidTokenError(Exception):
    """Raised for any invalid/expired/revoked public access token. `reason` is
    either "expired" (the link used to work, tell the vendor to ask for a new
    one) or "invalid" (never existed / was revoked - don't distinguish those
    two further, no benefit to the vendor and it's a smaller surface to leak)."""

    def __init__(self, message, reason="invalid"):
        self.reason = reason
        super().__init__(message)


def resolve_approval_chain(company_code=None, plant=None, vendor_type=None):
    """Most-specific-match-wins resolution over active configs."""
    candidates = VendorApprovalWorkflowConfig.objects.filter(is_active=True).prefetch_related("levels")

    best = None
    for config in candidates:
        if config.company_code and config.company_code != company_code:
            continue
        if config.plant and config.plant != plant:
            continue
        if config.vendor_type and config.vendor_type != vendor_type:
            continue
        if best is None or config.specificity() > best.specificity():
            best = config

    return best


def _role_name(user):
    if not user:
        return "Vendor"
    role = user.roles.first() if hasattr(user, "roles") else None
    return role.role_name if role else ""


# --- Access tokens -----------------------------------------------------

def generate_access_token(vendor, created_by=None):
    """Deactivates any existing tokens and issues a fresh one. Returns the raw
    token string (also what's stored - see VendorAccessToken docstring)."""
    ttl_days = getattr(settings, "VENDOR_ONBOARDING_TOKEN_TTL_DAYS", 90)
    with transaction.atomic():
        VendorAccessToken.objects.filter(vendor=vendor, is_active=True).update(is_active=False)
        raw_token = secrets.token_urlsafe(32)
        VendorAccessToken.objects.create(
            vendor=vendor,
            token=raw_token,
            expires_at=timezone.now() + timedelta(days=ttl_days),
            created_by=created_by,
        )
    return raw_token


def build_onboarding_url(raw_token):
    # settings.VENDOR_PORTAL_URL is env-driven (VENDOR_PORTAL_URL in .env) -
    # never hard-code a dev URL here. A vendor opens this link from their own
    # computer/network, not the machine running the dev server.
    base = settings.VENDOR_PORTAL_URL.rstrip("/")
    return f"{base}/vendor-onboarding/{raw_token}"


def build_admin_review_url(vendor):
    # Same frontend app/deployment as the vendor portal (VENDOR_PORTAL_URL),
    # just an authenticated admin route instead of the public token route.
    base = settings.VENDOR_PORTAL_URL.rstrip("/")
    return f"{base}/vendors/{vendor.id}"


def validate_public_token(raw_token, ip_address=None, user_agent=""):
    try:
        token = VendorAccessToken.objects.select_related("vendor").get(token=raw_token)
    except VendorAccessToken.DoesNotExist:
        raise InvalidTokenError("Invalid onboarding link.", reason="invalid")

    if token.expires_at <= timezone.now():
        raise InvalidTokenError("This onboarding link has expired.", reason="expired")
    if not token.is_active:
        raise InvalidTokenError("This onboarding link is no longer active.", reason="invalid")

    token.last_used_at = timezone.now()
    token.save(update_fields=["last_used_at"])
    VendorAccessLog.objects.create(
        vendor=token.vendor, token=token, ip_address=ip_address, user_agent=(user_agent or "")[:255],
    )
    return token.vendor


def raise_vendor_request(validated_data, created_by):
    """Admin 'Raise Vendor Request' action: creates the bare-minimum vendor
    row, assigns its reference number, issues the access token, and logs the
    'invited' history event. Returns (vendor, raw_token) - the caller is
    responsible for emailing raw_token, since it's never persisted."""
    with transaction.atomic():
        vendor = Vendor.objects.create(created_by=created_by, status="invited", **validated_data)
        vendor.assign_reference_number()
        vendor.save(update_fields=["vendor_reference_no"])
        raw_token = generate_access_token(vendor, created_by=created_by)
        VendorApprovalHistory.objects.create(
            vendor=vendor,
            actor=created_by,
            actor_role_snapshot=_role_name(created_by),
            action="invited",
            new_status="invited",
        )
    return vendor, raw_token


def ensure_draft_status(vendor):
    """A vendor's first save after being invited (or after being asked for
    changes) moves the request into DRAFT. Idempotent no-op otherwise."""
    if vendor.status in ("invited", "action_required"):
        vendor.status = "draft"
        vendor.save(update_fields=["status"])


# --- Snapshots / versions ------------------------------------------------

def _model_fields(instance, exclude=("id", "vendor", "created_at", "updated_at")):
    if not instance:
        return {}
    result = {}
    for field in instance._meta.fields:
        if field.name in exclude:
            continue
        value = getattr(instance, field.name)
        result[field.name] = str(value) if value is not None else None
    return result


def snapshot_vendor(vendor):
    profile = getattr(vendor, "onboarding_profile", None)
    kyc = getattr(vendor, "kyc", None)
    bank = getattr(vendor, "bank_detail", None)
    procurement = getattr(vendor, "procurement_detail", None)
    documents = list(
        vendor.documents.values("id", "category", "file_name", "file_size", "status")
    )

    bank_fields = _model_fields(bank, exclude=("id", "vendor", "created_at", "updated_at", "account_number"))
    if bank:
        bank_fields["account_number_masked"] = bank.mask_account_number()

    return {
        "profile": _model_fields(profile),
        "kyc": _model_fields(kyc),
        "bank_detail": bank_fields,
        "procurement_detail": _model_fields(procurement),
        "documents": documents,
    }


def _next_version_number(vendor):
    last = vendor.versions.order_by("-version_number").first()
    return (last.version_number + 1) if last else 1


# --- Workflow transitions --------------------------------------------------

# Statuses a vendor can be submitted from (the onboarding form is still open).
SUBMITTABLE_STATUSES = ("invited", "draft", "action_required")


class VendorAlreadySubmitted(Exception):
    """The vendor left the submittable statuses before this submission got its lock - a
    double click or two tabs. The first submission stands; this one changes nothing."""


def complete_vendor_onboarding(vendor, actor=None):
    """Submitting the onboarding form completes it - there is no approval step.

    Saves the submission snapshot, moves the vendor straight to the finished status ('approved',
    shown as "Completed", so finance / project vendor lookups pick it up), resolves any open change
    requests, closes a legacy approval run if one exists, revokes the vendor's secure link (the
    onboarding is finished) and writes a history row. Row-locked, so a double click or a second tab
    raises VendorAlreadySubmitted instead of submitting twice. `actor` is the Account when an admin
    submits on the vendor's behalf, or None for the vendor's own submission."""
    with transaction.atomic():
        # Lock the row and re-read its status: the callers' status check ran before the lock.
        locked = Vendor.objects.select_for_update().only("status").get(pk=vendor.pk)
        if locked.status not in SUBMITTABLE_STATUSES:
            raise VendorAlreadySubmitted(locked.status)
        previous_status = locked.status
        is_resubmission = vendor.change_requests.exists()
        now = timezone.now()

        vendor.status = "approved"
        vendor.submitted_at = now
        vendor.approved_at = now
        vendor.approved_by = None  # completed by submission, not by an approver
        vendor.save(update_fields=["status", "submitted_at", "approved_at", "approved_by"])

        VendorChangeRequest.objects.filter(vendor=vendor, status="open").update(status="resolved", resolved_at=now)

        # A vendor sent back for changes before this workflow change may still have an approval run.
        instance = VendorApprovalInstance.objects.select_for_update().filter(vendor=vendor).first()
        if instance and instance.completed_at is None:
            instance.current_level_order = None
            instance.completed_at = now
            instance.save(update_fields=["current_level_order", "completed_at", "last_action_at"])

        VendorSubmissionVersion.objects.create(
            vendor=vendor,
            version_number=_next_version_number(vendor),
            snapshot=snapshot_vendor(vendor),
            is_resubmission=is_resubmission,
        )

        # The onboarding is finished: the secure link can't be used again.
        VendorAccessToken.objects.filter(vendor=vendor, is_active=True).update(is_active=False)

        action = "resubmitted" if is_resubmission else "submitted"
        VendorApprovalHistory.objects.create(
            vendor=vendor,
            level_order=None,
            actor=actor,
            actor_role_snapshot=_role_name(actor),
            action=action,
            previous_status=previous_status,
            new_status="approved",
            comments="Onboarding completed on submission (no approval step).",
        )

    return vendor


def apply_approval_action(vendor, actor, comments=""):
    with transaction.atomic():
        instance = VendorApprovalInstance.objects.select_for_update().get(vendor=vendor)
        previous_status = vendor.status

        levels = list(instance.resolved_config.levels.order_by("level_order"))
        current_index = next(
            (i for i, lvl in enumerate(levels) if lvl.level_order == instance.current_level_order), None
        )
        if current_index is None:
            raise ValueError("Vendor is not currently awaiting approval at any configured level.")

        acted_level_order = instance.current_level_order

        if current_index + 1 < len(levels):
            instance.current_level_order = levels[current_index + 1].level_order
            vendor.status = "approval_in_progress"
            vendor_save_fields = ["status"]
        else:
            instance.current_level_order = None
            instance.completed_at = timezone.now()
            vendor.status = "approved"
            vendor.approved_at = timezone.now()
            vendor.approved_by = actor
            vendor_save_fields = ["status", "approved_at", "approved_by"]
            # The onboarding is finished: the secure link can't be used again.
            VendorAccessToken.objects.filter(vendor=vendor, is_active=True).update(is_active=False)

        instance.save(update_fields=["current_level_order", "completed_at", "last_action_at"])
        vendor.save(update_fields=vendor_save_fields)

        VendorApprovalHistory.objects.create(
            vendor=vendor,
            level_order=acted_level_order,
            actor=actor,
            actor_role_snapshot=_role_name(actor),
            action="approved",
            previous_status=previous_status,
            new_status=vendor.status,
            comments=comments,
        )

    return instance


def apply_request_changes_action(vendor, actor, section, required_changes, comments=""):
    with transaction.atomic():
        instance = getattr(vendor, "approval_instance", None)
        previous_status = vendor.status
        acted_level_order = instance.current_level_order if instance else None

        vendor.status = "action_required"
        vendor.save(update_fields=["status"])
        if instance:
            instance.save(update_fields=["last_action_at"])

        change_request = VendorChangeRequest.objects.create(
            vendor=vendor,
            section=section,
            required_changes=required_changes,
            comments=comments,
            requested_by=actor,
        )

        VendorApprovalHistory.objects.create(
            vendor=vendor,
            level_order=acted_level_order,
            actor=actor,
            actor_role_snapshot=_role_name(actor),
            action="requested_changes",
            previous_status=previous_status,
            new_status="action_required",
            comments=comments,
            required_changes=required_changes,
            change_request=change_request,
        )

    return change_request


def apply_reject_action(vendor, actor, reason):
    """Final rejection by the current approver: records who/when/why, ends the approval run and
    revokes the vendor's link. The admin can re-invite later (reopen_rejected_vendor)."""
    with transaction.atomic():
        vendor = Vendor.objects.select_for_update().get(pk=vendor.pk)
        instance = VendorApprovalInstance.objects.select_for_update().filter(vendor=vendor).first()
        previous_status = vendor.status
        acted_level_order = instance.current_level_order if instance else None

        vendor.status = "rejected"
        vendor.rejected_at = timezone.now()
        vendor.rejected_by = actor
        vendor.rejection_reason = reason
        vendor.save(update_fields=["status", "rejected_at", "rejected_by", "rejection_reason"])
        if instance:
            instance.current_level_order = None
            instance.completed_at = timezone.now()
            instance.save(update_fields=["current_level_order", "completed_at", "last_action_at"])
        VendorAccessToken.objects.filter(vendor=vendor, is_active=True).update(is_active=False)

        VendorApprovalHistory.objects.create(
            vendor=vendor,
            level_order=acted_level_order,
            actor=actor,
            actor_role_snapshot=_role_name(actor),
            action="rejected",
            previous_status=previous_status,
            new_status="rejected",
            comments=reason,
        )
    return vendor


def reopen_rejected_vendor(vendor, actor):
    """Re-invite after a rejection: the vendor can edit and resubmit, and the approval run starts
    again from the first level. The rejection stays on record in the approval history."""
    with transaction.atomic():
        instance = VendorApprovalInstance.objects.select_for_update().filter(vendor=vendor).first()
        if instance:
            first = instance.resolved_config.levels.order_by("level_order").first()
            instance.current_level_order = first.level_order if first else None
            instance.completed_at = None
            instance.save(update_fields=["current_level_order", "completed_at", "last_action_at"])
        vendor.status = "invited"
        vendor.save(update_fields=["status"])
        VendorApprovalHistory.objects.create(
            vendor=vendor,
            actor=actor,
            actor_role_snapshot=_role_name(actor),
            action="invited",
            previous_status="rejected",
            new_status="invited",
            comments="Re-invited after rejection",
        )


def default_approver_accounts():
    """Who approves when a level names no approver user/role: users whose role holds
    vendor.approve, plus superusers - the same people user_is_authorized_for_level() lets act."""
    from core.activity import users_with_permission

    return users_with_permission("vendor.approve")


def onboarding_completed_recipient_accounts(vendor):
    """Who hears that a vendor completed onboarding: the admin who invited the vendor, or - when
    nobody is recorded or they have no email - the vendor admins (vendor.approve holders and
    superusers, see default_approver_accounts)."""
    inviter = vendor.created_by
    if inviter and inviter.is_active and inviter.email:
        return [inviter]
    return [a for a in default_approver_accounts() if a.email]


def user_is_authorized_for_level(user, level):
    if level is None:
        return False
    # Matches the superuser bypass already used everywhere else in this app
    # (HasPermissionCode, vendor_onboarding._can_edit) - also covers the
    # common gap where a level's approver_user/approver_role was never
    # explicitly assigned (e.g. the seeded default config), which would
    # otherwise leave a vendor stuck with no one able to act on it.
    if user.is_superuser:
        return True
    if level.approver_user_id:
        return level.approver_user_id == user.id
    if level.approver_role_id:
        return level.approver_role in user.roles.all()
    # No specific approver assigned to this level (e.g. the seeded default "Final Approver"):
    # anyone whose role holds vendor.approve may act, instead of superusers only.
    return user.has_role_permission("vendor.approve")


def level_recipient_accounts(level):
    """
    Same resolution as tasks.py's _level_recipients() (specific approver_user,
    else everyone with approver_role), but returns Account instances instead
    of email strings - for the in-app notification channel alongside email.
    """
    if not level:
        return []
    if level.approver_user:
        return [level.approver_user]
    if level.approver_role:
        return list(level.approver_role.users.all())
    # No approver assigned (e.g. the seeded default chain): tell everyone who may approve,
    # instead of nobody (which left submissions unannounced).
    return default_approver_accounts()
