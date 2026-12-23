import logging

from celery import shared_task
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.html import strip_tags

from myproject.email_backend import describe_email_error

from .services import build_onboarding_url, build_admin_review_url

logger = logging.getLogger(__name__)

# (label, background, text color) per status - keep in sync with the status
# badges used across the admin UI.
STATUS_BADGES = {
    "rejected": ("REJECTED", "#fee2e2", "#b91c1c"),
    "submitted": ("SUBMITTED", "#dbeafe", "#1d4ed8"),
    "action_required": ("ACTION REQUIRED", "#fef3c7", "#b45309"),
    "resubmitted": ("RESUBMITTED", "#e0e7ff", "#4338ca"),
    "approval_in_progress": ("APPROVAL IN PROGRESS", "#ffedd5", "#c2410c"),
    "approved": ("COMPLETED", "#dcfce7", "#15803d"),
}


def _badge(status_key):
    label, bg, color = STATUS_BADGES.get(status_key, (status_key.upper().replace("_", " "), "#f3f4f6", "#374151"))
    return {"status_label": label, "status_bg": bg, "status_color": color}


def _base_context(vendor):
    """Variables shared by every Vendor Onboarding email. Deliberately never
    includes the raw access token - only the fully-built portal URL."""
    return {
        "company_name": settings.COMPANY_NAME,
        "company_short_name": settings.COMPANY_SHORT_NAME,
        "company_logo": settings.COMPANY_LOGO_URL,
        "vendor_name": vendor.name,
        "vendor_contact_name": vendor.contact_person_name or vendor.name,
        "vendor_email": vendor.email,
        "vendor_type": vendor.get_vendor_type_display(),
        "vendor_reference": vendor.vendor_reference_no,
        # Not rendered - lets _send() record the email against the vendor.
        "vendor_id": vendor.id,
    }


def _format_dt(value):
    return value.strftime("%d %b %Y, %I:%M %p") if value else ""


def _level_recipients(level):
    if not level:
        return []
    if level.approver_user and level.approver_user.email:
        return [level.approver_user.email]
    if level.approver_role:
        return list(
            level.approver_role.users.filter(email__isnull=False)
            .exclude(email="")
            .values_list("email", flat=True)
        )
    # No approver assigned on the level: everyone who may approve (see services).
    from .services import default_approver_accounts

    return [a.email for a in default_approver_accounts() if a.email]


def _vendor_recipients(vendor):
    return [vendor.email] if vendor.email else []


def _admin_recipients(vendor):
    if vendor.created_by and vendor.created_by.email:
        return [vendor.created_by.email]
    return []


def _log_email(context, template, subject, recipients, status, error="", actor_id=None):
    """Records the attempt (VendorEmailLog) and, for the onboarding invite, the audit trail."""
    from accounts.models import Vendor
    from .audit import log_vendor_audit
    from .models import VendorEmailLog

    vendor = Vendor.objects.filter(pk=context.get("vendor_id")).first()
    if not vendor:
        return
    for recipient in recipients:
        VendorEmailLog.objects.create(
            vendor=vendor, template=template, subject=subject[:255], recipient=recipient,
            sender=settings.DEFAULT_FROM_EMAIL or "", status=status, error=error[:255],
        )
    if template == "vendor_invited.html":
        actor = None
        if actor_id:
            from django.contrib.auth import get_user_model
            actor = get_user_model().objects.filter(pk=actor_id).first()
        log_vendor_audit(
            vendor, "email_sent" if status == "sent" else "email_failed", actor,
            new_value=", ".join(recipients), remarks=error[:255],
        )


def _send(template, subject, recipients, context, actor_id=None):
    if not recipients:
        return
    html_message = render_to_string(f"emails/vendor_onboarding/{template}", context)
    plain_message = strip_tags(html_message)
    email = EmailMultiAlternatives(
        subject=subject,
        body=plain_message,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=recipients,
    )
    email.attach_alternative(html_message, "text/html")
    provider = _provider_label()
    try:
        # Not fail_silently: we want the exception so it's recorded below - the
        # Vendor row and its data are untouched either way, and the admin can
        # always use "Resend Invitation" once the underlying issue is fixed.
        sent = email.send(fail_silently=False)
    except Exception as exc:
        code, message = describe_email_error(exc)
        # Safe fields only: never the password, API keys or the invitation link/token.
        logger.error(
            "Vendor onboarding email failed: vendor_id=%s template=%s recipients=%s provider=%s error=%s: %s",
            context.get("vendor_id"), template, recipients, provider, code, message,
        )
        _log_email(context, template, subject, recipients, "failed", error=f"{code}: {message}", actor_id=actor_id)
        return
    if not sent:
        # The backend accepted nothing without raising - don't report it as sent.
        logger.error("Vendor onboarding email not accepted: vendor_id=%s template=%s provider=%s",
                     context.get("vendor_id"), template, provider)
        _log_email(context, template, subject, recipients, "failed", error="send_failed: The email was not accepted for delivery", actor_id=actor_id)
        return
    logger.info("Vendor onboarding email sent: vendor_id=%s template=%s recipients=%s provider=%s",
                context.get("vendor_id"), template, recipients, provider)
    _log_email(context, template, subject, recipients, "sent", actor_id=actor_id)


def _provider_label():
    backend = settings.EMAIL_BACKEND.rsplit(".", 1)[-1]
    if "smtp" in settings.EMAIL_BACKEND.lower():
        return f"smtp:{settings.EMAIL_HOST}:{settings.EMAIL_PORT}"
    return backend


@shared_task
def send_vendor_invited_notification(vendor_id, raw_token, actor_id=None):
    from accounts.models import Vendor
    vendor = Vendor.objects.filter(pk=vendor_id).first()
    if not vendor:
        return
    context = {
        **_base_context(vendor),
        "secure_vendor_url": build_onboarding_url(raw_token),
        "invitation_message": vendor.invitation_message,
        "link_expires_on": _format_dt(
            vendor.access_tokens.filter(token=raw_token).values_list("expires_at", flat=True).first()
        ),
    }
    # TO: the vendor's own address (Vendor.email, as entered on the Invite Vendor form) - only.
    _send(
        "vendor_invited.html",
        f"Invitation to Complete Vendor Onboarding – {settings.COMPANY_SHORT_NAME}",
        _vendor_recipients(vendor),
        context,
        actor_id=actor_id,
    )
    # Then tell the admin who sent it how that went (after the attempt, so it reports the result).
    if actor_id:
        try:
            send_vendor_invite_admin_notice(vendor_id, actor_id)
        except Exception:
            logger.exception("Vendor invitation admin notice failed: vendor_id=%s", vendor_id)


@shared_task
def send_vendor_invite_admin_notice(vendor_id, actor_id):
    """Email 2 of an invitation: tells the admin who sent it whether the vendor's invitation email
    went out (and why not, if it didn't). Separate from the vendor's email - the admin is never a
    recipient of the invitation itself, and this copy leaves out the vendor's personal link."""
    from django.contrib.auth import get_user_model
    from accounts.models import Vendor
    from .serializers import email_error_message
    from .services import build_admin_review_url

    vendor = Vendor.objects.filter(pk=vendor_id).first()
    admin = get_user_model().objects.filter(pk=actor_id).first() if actor_id else None
    if not vendor or not admin or not admin.email:
        return
    if vendor.email and admin.email.strip().lower() == vendor.email.strip().lower():
        return  # inviting yourself: the invitation itself is the copy
    last = vendor.email_logs.filter(template="vendor_invited.html", recipient=vendor.email).first()
    invite_sent = bool(last and last.status == "sent")
    context = {
        **_base_context(vendor),
        "admin_name": (admin.get_full_name() or "").strip() or admin.username,
        "invite_sent": invite_sent,
        "send_error": email_error_message(last.error) if last and not invite_sent else "",
        "admin_review_url": build_admin_review_url(vendor),
    }
    subject = (f"Vendor Invitation Sent – {vendor.name}" if invite_sent
               else f"Vendor Invitation Not Delivered – {vendor.name}")
    _send("vendor_invite_admin_notice.html", subject, [admin.email], context)


@shared_task
def send_vendor_submitted_notification(vendor_id):
    from accounts.models import Vendor
    vendor = Vendor.objects.filter(pk=vendor_id).first()
    if not vendor or not hasattr(vendor, "approval_instance"):
        return
    level = vendor.approval_instance.current_level()
    context = {
        **_base_context(vendor),
        **_badge("submitted"),
        "level": level,
        "extra_label": "Submitted On",
        "extra_value": _format_dt(vendor.submitted_at),
        "admin_review_url": build_admin_review_url(vendor),
    }
    _send(
        "vendor_submitted_for_approval.html",
        f"Vendor Onboarding Submitted – {vendor.vendor_reference_no} | {vendor.name}",
        _level_recipients(level),
        context,
    )


@shared_task
def send_vendor_onboarding_completed_notification(vendor_id):
    """Email to the admin once the vendor submits - submission completes onboarding (no approval)."""
    from accounts.models import Vendor
    from .services import onboarding_completed_recipient_accounts

    vendor = Vendor.objects.filter(pk=vendor_id).select_related("created_by").first()
    if not vendor:
        return
    context = {
        **_base_context(vendor),
        **_badge("approved"),
        "extra_label": "Completed On",
        "extra_value": _format_dt(vendor.submitted_at),
        "admin_review_url": build_admin_review_url(vendor),
    }
    _send(
        "vendor_onboarding_completed.html",
        f"Vendor Onboarding Completed – {vendor.name}",
        [a.email for a in onboarding_completed_recipient_accounts(vendor)],
        context,
    )


@shared_task
def send_vendor_approval_advanced_notification(vendor_id):
    """Internal notice to the NEXT approver that a stage was cleared."""
    from accounts.models import Vendor
    vendor = Vendor.objects.filter(pk=vendor_id).first()
    if not vendor or not hasattr(vendor, "approval_instance"):
        return
    level = vendor.approval_instance.current_level()
    context = {
        **_base_context(vendor),
        **_badge("approval_in_progress"),
        "level": level,
        "admin_review_url": build_admin_review_url(vendor),
    }
    _send(
        "vendor_stage_approved_next_level.html",
        f"Vendor {vendor.vendor_reference_no} awaiting your approval",
        _level_recipients(level),
        context,
    )


@shared_task
def send_vendor_approval_in_progress_notification(vendor_id):
    """Optional vendor-facing notice that their request cleared a stage and
    moved on to the next approval level. Only fires for multi-level chains -
    a single-level chain goes straight from submitted to approved."""
    from accounts.models import Vendor
    vendor = Vendor.objects.filter(pk=vendor_id).first()
    if not vendor:
        return
    context = {
        **_base_context(vendor),
        **_badge("approval_in_progress"),
    }
    _send(
        "vendor_approval_in_progress.html",
        f"Vendor Onboarding Under Review – {vendor.vendor_reference_no}",
        _vendor_recipients(vendor),
        context,
    )


@shared_task
def send_vendor_approved_notification(vendor_id, vendor_only=False):
    """The approval email: to the vendor and the admin who raised the request, or (a resend
    from the vendor's page, vendor_only=True) to the vendor alone."""
    from accounts.models import Vendor
    vendor = Vendor.objects.filter(pk=vendor_id).first()
    if not vendor:
        return
    context = {
        **_base_context(vendor),
        **_badge("approved"),
        "extra_label": "Approved On",
        "extra_value": _format_dt(vendor.approved_at),
    }
    recipients = _vendor_recipients(vendor) + ([] if vendor_only else [
        r for r in _admin_recipients(vendor) if r not in _vendor_recipients(vendor)
    ])
    _send(
        "vendor_fully_approved.html",
        f"Your Vendor Registration Has Been Approved – {settings.COMPANY_SHORT_NAME}",
        recipients,
        context,
    )


@shared_task
def send_vendor_rejected_notification(vendor_id):
    from accounts.models import Vendor
    vendor = Vendor.objects.filter(pk=vendor_id).first()
    if not vendor:
        return
    context = {
        **_base_context(vendor),
        **_badge("rejected"),
        "extra_label": "Reviewed On",
        "extra_value": _format_dt(vendor.rejected_at),
        "rejection_reason": vendor.rejection_reason,
    }
    recipients = _vendor_recipients(vendor) + [
        r for r in _admin_recipients(vendor) if r not in _vendor_recipients(vendor)
    ]
    _send(
        "vendor_rejected.html",
        f"Update on Your Vendor Registration – {settings.COMPANY_SHORT_NAME}",
        recipients,
        context,
    )


@shared_task
def send_vendor_request_changes_notification(vendor_id, change_request_id):
    from accounts.models import Vendor
    from .models import VendorChangeRequest
    vendor = Vendor.objects.filter(pk=vendor_id).first()
    if not vendor:
        return

    # Show every still-open change request, not just the one that triggered
    # this send - if an admin requested changes to more than one section
    # before the vendor resubmits, the vendor should see all of them at once.
    open_requests = list(
        VendorChangeRequest.objects.filter(vendor=vendor, status="open").order_by("requested_at")
    )
    if not open_requests:
        single = VendorChangeRequest.objects.filter(pk=change_request_id).first()
        open_requests = [single] if single else []

    change_requests = [
        {
            "section_display": cr.get_section_display(),
            "required_changes": cr.required_changes,
            "comments": cr.comments,
        }
        for cr in open_requests
    ]

    token = vendor.current_token()
    context = {
        **_base_context(vendor),
        **_badge("action_required"),
        "change_requests": change_requests,
        "secure_vendor_url": build_onboarding_url(token.token) if token else "",
    }
    _send(
        "vendor_request_changes.html",
        f"Action Required – Vendor Onboarding Update Required | {vendor.vendor_reference_no}",
        _vendor_recipients(vendor),
        context,
    )


@shared_task
def send_vendor_resubmitted_notification(vendor_id):
    from accounts.models import Vendor
    vendor = Vendor.objects.filter(pk=vendor_id).first()
    if not vendor or not hasattr(vendor, "approval_instance"):
        return
    level = vendor.approval_instance.current_level()
    context = {
        **_base_context(vendor),
        **_badge("resubmitted"),
        "level": level,
        "extra_label": "Resubmitted On",
        "extra_value": _format_dt(vendor.submitted_at),
        "admin_review_url": build_admin_review_url(vendor),
    }
    _send(
        "vendor_resubmitted.html",
        f"Vendor Onboarding Resubmitted – {vendor.vendor_reference_no} | {vendor.name}",
        _level_recipients(level),
        context,
    )
