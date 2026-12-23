"""
App-wide activity notifications (the header bell), built on core.notifications.notify().

notify_event() is what business code calls when something happens to a record:
  - it runs after the surrounding transaction commits (a rolled-back save notifies nobody),
  - it never tells people about their own actions (the actor is excluded),
  - it skips a repeat of the same event for the same recipient within a short window,
  - a failure is logged and never breaks the request that triggered it.

Recipients are decided by the caller from the record (project manager, quote owner, assignee,
approvers via users_with_permission()) - never "every user".
"""

import logging
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Notification

logger = logging.getLogger(__name__)

DEDUPE_WINDOW = timedelta(minutes=2)


def users_with_permission(code):
    """Active users whose (active) role grants permission `code`, plus active superusers."""
    Account = get_user_model()
    code = (code or "").strip().lower()
    return list(
        Account.objects.filter(is_active=True).filter(
            Q(is_superuser=True)
            | Q(roles__is_active=True, roles__permissions__code__iexact=code, roles__permissions__is_active=True)
        ).distinct()
    )


def _unique(recipients):
    seen, out = set(), []
    for account in recipients or []:
        if account is None or not getattr(account, "pk", None) or account.pk in seen:
            continue
        if not getattr(account, "is_active", True):
            continue
        seen.add(account.pk)
        out.append(account)
    return out


def _create(recipients, title, message, module, action, object_id, link, actor):
    object_id = "" if object_id is None else str(object_id)
    recent = timezone.now() - DEDUPE_WINDOW
    actor_id = getattr(actor, "pk", None)
    targets = []
    for account in _unique(recipients):
        if actor_id and account.pk == actor_id:
            continue
        duplicate = Notification.objects.filter(
            recipient=account, category=module, action=action, object_id=object_id,
            title=title, created_at__gte=recent,
        ).exists() if action and object_id else False
        if not duplicate:
            targets.append(account)
    if not targets:
        return []
    return Notification.objects.bulk_create([
        Notification(
            recipient=account, title=title[:255], message=message or "", category=module,
            link=(link or "")[:255], action=action or "", object_id=object_id, actor_id=actor_id,
        )
        for account in targets
    ])


def notify_event(recipients, title, *, message="", module="general", action="", object_id="",
                 link="", actor=None):
    """Queue bell notifications for `recipients` once the current transaction commits."""
    recipients = [recipients] if hasattr(recipients, "pk") else list(recipients or [])

    def _run():
        try:
            _create(recipients, title, message, module, action, object_id, link, actor)
        except Exception:  # noqa: BLE001 - a notification must never break the business action
            logger.exception("Could not create '%s' notification for %s #%s", action, module, object_id)

    transaction.on_commit(_run)


def admin_accounts():
    """Active superusers (the administrators of this installation)."""
    return list(get_user_model().objects.filter(is_active=True, is_superuser=True))


def _name(user):
    if not user:
        return "Someone"
    return (user.get_full_name() or "").strip() or user.username


# --------------------------------------------------------------------------- #
# Recipient rules per module. Each function receives the saved record(s); the
# views call them after a successful save. Drafts and no-op saves stay silent.
# --------------------------------------------------------------------------- #

# Projects: the project manager follows their project; administrators hear about new projects
# and status changes.
def project_created(project, actor):
    link = f"/projects/{project.pk}"
    pm = project.project_manager
    if pm:
        notify_event(pm, f"You are the project manager of {project.project_name}",
                     message=f"{_name(actor)} created the project and assigned it to you.",
                     module="project", action="assigned", object_id=project.pk, link=link, actor=actor)
    notify_event([a for a in admin_accounts() if not pm or a.pk != pm.pk],
                 f"Project created: {project.project_name}",
                 message=f"{_name(actor)} created the project.",
                 module="project", action="created", object_id=project.pk, link=link, actor=actor)


def project_snapshot(project):
    return {"status": project.status, "pm_id": project.project_manager_id,
            "contract_value": project.contract_value, "end_date": project.end_date}


def project_updated(project, actor, before):
    link = f"/projects/{project.pk}"
    pm = project.project_manager
    if project.project_manager_id and project.project_manager_id != before["pm_id"]:
        notify_event(pm, f"You are the project manager of {project.project_name}",
                     message=f"{_name(actor)} assigned the project to you.",
                     module="project", action="assigned", object_id=project.pk, link=link, actor=actor)
    if project.status != before["status"]:
        recipients = ([pm] if pm else []) + admin_accounts()
        notify_event(recipients, f"Project status changed: {project.project_name}",
                     message=f"{_name(actor)} changed the status to {project.get_status_display()}.",
                     module="project", action="status_changed", object_id=project.pk, link=link, actor=actor)
    elif pm and project.project_manager_id == before["pm_id"] and (
        project.contract_value != before["contract_value"] or project.end_date != before["end_date"]
    ):
        notify_event(pm, f"Project updated: {project.project_name}",
                     message=f"{_name(actor)} changed the contract value or end date.",
                     module="project", action="updated", object_id=project.pk, link=link, actor=actor)


# Quotations: the quote's owner (creator / author) follows it; administrators hear about new
# quotations and status changes; the project manager of the project created from it hears
# about amount changes (they change the project's contract value).
def _quote_owners(quote):
    return [u for u in (quote.created_by, quote.author) if u]


def _quote_project_manager(quote):
    try:
        return quote.project.project_manager
    except Exception:  # noqa: BLE001 - no project created from this quote
        return None


def quote_snapshot(quote):
    return {"status": quote.status, "total_amount": quote.total_amount}


def quote_created(quote, actor):
    if quote.status == "Draft":
        return
    notify_event(_quote_owners(quote) + admin_accounts(), f"Quotation created: {quote.quote_name or quote.pk}",
                 message=f"{_name(actor)} added quotation #{quote.pk} ({quote.status}).",
                 module="quotation", action="created", object_id=quote.pk,
                 link=f"/pipeline/quote/{quote.pk}", actor=actor)


def quote_updated(quote, actor, before):
    if quote.status == "Draft":
        return
    link = f"/pipeline/quote/{quote.pk}"
    title_name = quote.quote_name or quote.pk
    if before["status"] == "Draft":
        notify_event(_quote_owners(quote) + admin_accounts(), f"Quotation submitted: {title_name}",
                     message=f"{_name(actor)} moved draft #{quote.pk} into the pipeline ({quote.status}).",
                     module="quotation", action="submitted", object_id=quote.pk, link=link, actor=actor)
        return
    if quote.status != before["status"]:
        pm = _quote_project_manager(quote)
        notify_event(_quote_owners(quote) + admin_accounts() + ([pm] if pm else []),
                     f"Quotation status changed: {title_name}",
                     message=f"{_name(actor)} moved #{quote.pk} from {before['status']} to {quote.status}.",
                     module="quotation", action="status_changed", object_id=quote.pk, link=link, actor=actor)
    if quote.total_amount != before["total_amount"]:
        pm = _quote_project_manager(quote)
        notify_event(_quote_owners(quote) + ([pm] if pm else []), f"Quotation amount changed: {title_name}",
                     message=f"{_name(actor)} changed the total from {before['total_amount']} to {quote.total_amount}.",
                     module="quotation", action="amount_changed", object_id=quote.pk, link=link, actor=actor)


# Clients: client approvers hear about new and submitted clients; whoever created the client
# hears when it is approved or sent back for changes.
def _client_creator(company):
    entry = company.audit_logs.filter(action="created").select_related("performed_by").order_by("pk").first() \
        if hasattr(company, "audit_logs") else None
    return entry.performed_by if entry else None


def client_event(company, actor, action):
    link = f"/contacts?clientId={company.pk}"
    name = company.company_name
    approvers = users_with_permission("client.company.approve")
    rules = {
        "created": (approvers, f"Client added: {name}", f"{_name(actor)} started onboarding this client."),
        "submitted": (approvers, f"Client awaiting approval: {name}", f"{_name(actor)} submitted the client for approval."),
        "onboarded": (approvers + [_client_creator(company)], f"Client onboarded: {name}",
                      f"{_name(actor)} completed the client's onboarding."),
        "approved": ([_client_creator(company)], f"Client approved: {name}", f"{_name(actor)} approved the client."),
        "changes_requested": ([_client_creator(company)], f"Changes requested on client: {name}",
                              f"{_name(actor)} asked for changes to the client's details."),
    }
    recipients, title, message = rules[action]
    notify_event(recipients, title, message=message, module="client", action=action,
                 object_id=company.pk, link=link, actor=actor)


# Freelancers: freelancer approvers hear about invitations and submissions; whoever invited
# the freelancer hears about the submission, approval and change requests.
def freelancer_event(freelancer, actor, action):
    link = f"/freelancers/{freelancer.pk}"
    name = freelancer.full_name
    approvers = users_with_permission("freelancer_onboarding.freelancer.approve")
    creator = [freelancer.created_by] if freelancer.created_by_id else []
    rules = {
        "invited": (approvers, f"Freelancer invited: {name}", f"{_name(actor)} invited the freelancer to onboard."),
        "submitted": (approvers + creator, f"Freelancer onboarding submitted: {name}",
                      "The onboarding is complete and awaiting review."),
        "approved": (creator, f"Freelancer approved: {name}", f"{_name(actor)} approved the onboarding."),
        "changes_requested": (creator, f"Changes requested from freelancer: {name}",
                              f"{_name(actor)} sent the onboarding back to the freelancer."),
    }
    recipients, title, message = rules[action]
    notify_event(recipients, title, message=message, module="freelancer", action=action,
                 object_id=freelancer.pk, link=link, actor=actor)
