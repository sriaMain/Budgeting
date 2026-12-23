import json
import logging
import threading
from collections import namedtuple

import requests
from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.utils import timezone
from rest_framework.renderers import JSONRenderer

logger = logging.getLogger(__name__)

# Changes to one employee within this many seconds (one request touching several rows, or quick
# edits) collapse into a single push, sent after they have all committed.
PUSH_DELAY_SECONDS = 5
PUSH_TIMEOUT_SECONDS = 10
# Retries after the first try, AIRA's back-off: 1, 2, 4, 8, 16 minutes.
PUSH_MAX_RETRIES = 5

PushResult = namedtuple('PushResult', 'outcome detail payload response')


@shared_task
def sync_hrms_employees():
    """Scheduled pull from AIRA (see myproject/celery.py) so employee lists - Resources,
    Expenses, task assignees - stay current without anyone opening the HRMS Employees tab."""
    if not settings.HRMS_EMPLOYEES_API_URL or not settings.HRMS_API_KEY:
        return "skipped: HRMS not configured"

    from .services import sync_if_due

    run, ran = sync_if_due(triggered_by=None)
    if not ran:
        return "skipped: pulled recently"
    return f"{run.status}: {run.fetched_count} employees" + (f" ({run.error_message})" if run.error_message else "")


def push_configured():
    return bool(settings.AIRA_WEBHOOK_URL and settings.AIRA_PUSH_API_KEY)


def render_push(employee):
    """AIRA's push body: the employee's COMPLETE current list (removed assignments included),
    never a diff - an empty list means no projects."""
    from .external_api import assignment_row, employee_assignments

    return JSONRenderer().render({
        "event": "employee.projects_changed",
        "employee_id": employee.employee_id,
        # Stamped before the list is read, so a later sent_at always carries data at least as
        # new - AIRA keeps the push with the newest sent_at per employee.
        "sent_at": timezone.now(),
        "projects": [assignment_row(a) for a in employee_assignments(employee, 'all')],
    })


def _confirmed(response):
    """AIRA confirms a saved list in its reply: {"status": "success", "data": {...}} (what it sends)
    or {"success": true, ...} (what its message described) - anything else wasn't saved."""
    try:
        body = response.json()
        return body.get('status') == 'success' or body.get('success') is True
    except (ValueError, AttributeError):
        return False


def send_push(employee):
    """One push attempt, logged (console + logs/aira_push.log) with the employee, URL, HTTP status and
    AIRA's reply - the key is never logged. outcome: sent (2xx with success: true) | failed (400 /
    401 / other 4xx, or 2xx without success: true - never retried) | retry (429, 5xx, timeout, network)."""
    payload = render_push(employee)
    url = settings.AIRA_WEBHOOK_URL
    who = f"{employee.employee_id} ({len(json.loads(payload)['projects'])} projects) -> POST {url}"
    try:
        response = requests.post(
            url,
            data=payload,
            headers={'X-API-Key': settings.AIRA_PUSH_API_KEY, 'Content-Type': 'application/json',
                     'Accept': 'application/json'},
            timeout=PUSH_TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        logger.warning("AIRA push %s: no response (%s)", who, exc.__class__.__name__)
        return PushResult('retry', exc.__class__.__name__, payload, None)
    code = response.status_code
    reply = response.text[:500]
    if 200 <= code < 300:
        if _confirmed(response):
            logger.info("AIRA push %s: HTTP %s, saved: %s", who, code, reply)
            return PushResult('sent', f"HTTP {code}", payload, response)
        logger.error("AIRA push %s: HTTP %s without success: true, not saved - not retrying: %s", who, code, reply)
        return PushResult('failed', f"HTTP {code} without success: true", payload, response)
    if code == 429 or code >= 500:
        logger.warning("AIRA push %s: HTTP %s: %s", who, code, reply)
        return PushResult('retry', f"HTTP {code}", payload, response)
    if code == 401:
        logger.error("AIRA push %s: HTTP 401, AIRA_PUSH_API_KEY is wrong or inactive - not retrying", who)
    else:
        logger.error("AIRA push %s: HTTP %s, body rejected - not retrying: %s", who, code, reply)
    return PushResult('failed', f"HTTP {code}", payload, response)


def push_account(account_id):
    if not push_configured():
        logger.warning("AIRA push skipped for account %s: AIRA_WEBHOOK_URL / AIRA_PUSH_API_KEY not set", account_id)
        return PushResult('skipped', "AIRA push not configured", None, None)
    from .models import HrmsEmployee

    employee = HrmsEmployee.objects.filter(account_id=account_id).first()
    if employee is None:
        logger.info("AIRA push skipped for account %s: not linked to an AIRA employee", account_id)
        return PushResult('skipped', "not an AIRA employee", None, None)
    if not employee.is_active_in_hrms and not employee.exit_date:
        # Absent from AIRA's list altogether (AIRA re-issued the ID) - it would reject the push.
        # A leaver AIRA still reports (is_active: false + exit_date) IS pushed: AIRA wants their
        # open assignments sent as completed / removed.
        logger.info("AIRA push skipped for %s: no longer in AIRA's employee list", employee.employee_id)
        return PushResult('skipped', "no longer in AIRA", None, None)
    return send_push(employee)


@shared_task(bind=True, max_retries=PUSH_MAX_RETRIES)
def push_employee_projects(self, account_id):
    """Worker path (production). Every retry re-reads the list, so it always sends the latest."""
    result = push_account(account_id)
    if result.outcome == 'retry':
        if not self.request.is_eager and self.request.retries < self.max_retries:
            wait = 60 * 2 ** self.request.retries
            logger.info("AIRA push for account %s: retry %s/%s in %s min",
                        account_id, self.request.retries + 1, self.max_retries, wait // 60)
            raise self.retry(countdown=wait)
        logger.warning("AIRA push for account %s gave up: %s", account_id, result.detail)
    return f"{result.outcome}: {result.detail}"


def _schedule(delay, fn, *args):
    timer = threading.Timer(delay, fn, args)
    timer.daemon = True
    timer.start()


def _dev_push(account_id, attempt=0):
    """Dev path (eager Celery, no worker): the worker's delay and back-off on a timer thread, so
    the user's request never waits for AIRA."""
    try:
        result = push_account(account_id)
    except Exception:
        logger.exception("AIRA push for account %s crashed", account_id)
        return
    finally:
        connection.close()  # this thread's own connection
    if result.outcome == 'retry':
        if attempt < PUSH_MAX_RETRIES:
            logger.info("AIRA push for account %s: retry %s/%s in %s min",
                        account_id, attempt + 1, PUSH_MAX_RETRIES, 2 ** attempt)
            _schedule(60 * 2 ** attempt, _dev_push, account_id, attempt + 1)
        else:
            logger.warning("AIRA push for account %s gave up: %s", account_id, result.detail)


def _claim(account_id):
    """True if no push for this employee is waiting - one waiting push reads every change made
    before it runs."""
    try:
        return cache.add(f"aira_push:{account_id}", 1, timeout=PUSH_DELAY_SECONDS)
    except Exception:
        return True  # cache down: push again rather than lose the change


def queue_employee_push(account_ids):
    """Schedule a push for each Budgeting account (see hrms_integration.signals)."""
    eager = getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False)  # myproject/celery.py reads CELERY_* settings
    for account_id in account_ids:
        if not _claim(account_id):
            continue
        if eager:
            _schedule(PUSH_DELAY_SECONDS, _dev_push, account_id)
        else:
            push_employee_projects.apply_async((account_id,), countdown=PUSH_DELAY_SECONDS)
