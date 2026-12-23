"""Draft quotations: saved work that is not yet in the sales pipeline.

A draft is a Quote with status "Draft". It is kept out of the pipeline board,
its stage counts and totals, client/product quote lists, and every downstream
document (projects, invoices, purchase orders, emails) until it is submitted -
which moves it to the first pipeline stage, Opportunity ("Oppurtunity", the
spelling the status field has always used).

Ownership: a draft is private to the user who created it. Admins (superusers
or the Admin role) can see and manage every draft.
"""
from django.db.models import Q

from accounts.permissions import is_account_admin

DRAFT = "Draft"
# First stage of the sales pipeline - where a submitted draft lands.
SUBMITTED_STATUS = "Oppurtunity"


def can_manage_draft(user, quote) -> bool:
    return quote.created_by_id == user.id or is_account_admin(user)


def visible_to(user, queryset):
    """Hide other users' drafts (admins see all). Non-draft quotes are unaffected."""
    if is_account_admin(user):
        return queryset
    return queryset.exclude(Q(status=DRAFT) & ~Q(created_by=user))


def drafts_for(user, queryset):
    """The drafts this user may see, newest change first."""
    return visible_to(user, queryset.filter(status=DRAFT)).order_by("-updated_at", "-quote_no")
