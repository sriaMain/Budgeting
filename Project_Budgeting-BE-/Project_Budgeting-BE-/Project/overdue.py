"""
Overdue tasks: when an assigned task passes its due date and due time and is still open, mark
it overdue, tell the assignee in the app (header bell, core.Notification) and by email.

Run by Celery Beat every few minutes (Project.tasks.check_overdue_tasks, see myproject/celery.py)
or by `python manage.py check_overdue_tasks` where Beat isn't running.

One overdue event per task deadline and assignee:
- Task.overdue_at marks the event. It is set once, by a conditional update, so two runs at the
  same time can't both claim it. Changing the deadline or the assignee clears it
  (Task.save), so the new deadline gets its own event.
- Task.overdue_notified_at: the in-app notification is created once, in the same transaction
  as that marker.
- Task.overdue_email_status / _attempts / _attempted_at / _sent_at / _error: the email is sent
  once. A failed send is retried on later runs, up to TASK_OVERDUE_EMAIL_MAX_ATTEMPTS
  attempts in all, and is never recorded as sent.
- Follow-up reminders: while the task stays open, every TASK_OVERDUE_REMINDER_EVERY_HOURS after
  the last notice, up to TASK_OVERDUE_MAX_REMINDERS times. A reminder is claimed by a
  conditional update (Task.overdue_reminder_count + 1) that reopens the notification and email
  fields above, so it is delivered - and retried - exactly like the first notice, once.

The in-app notification is created before the email is tried, and an email failure never
undoes it. Completed (and cancelled, should that status be added) tasks are never notified.
"""

import logging
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.html import escape

from core.email_service import send_email
from core.models import Notification

logger = logging.getLogger("Project.overdue")

# Statuses that end a task: no overdue marking or notifications for these.
CLOSED_TASK_STATUSES = ("completed", "cancelled")

EMAIL_SUBJECT = "Reminder: Your Assigned Task Is Overdue"
NOTIFICATION_ACTION = "overdue"


def deadline_time_zone():
    return ZoneInfo(getattr(settings, "TASK_DEADLINE_TIME_ZONE", None) or settings.TIME_ZONE)


def task_deadline(task):
    """The moment the task is due (aware datetime), or None without a due date.
    No due time (older tasks) means the end of the due date."""
    if not task.due_date:
        return None
    return datetime.combine(task.due_date, task.due_time or time.max, tzinfo=deadline_time_zone())


def format_deadline(task):
    if not task.due_date:
        return "Not set"
    if not task.due_time:
        return task.due_date.strftime("%d %b %Y")
    return f"{task.due_date.strftime('%d %b %Y')}, {task.due_time.strftime('%I:%M %p')} ({deadline_time_zone().key})"


def _person_name(account, fallback):
    if account is None:
        return fallback
    return (
        (getattr(account, "display_name", "") or "").strip()
        or (account.get_full_name() or "").strip()
        or account.username
        or fallback
    )


def _max_email_attempts():
    return max(1, int(getattr(settings, "TASK_OVERDUE_EMAIL_MAX_ATTEMPTS", 3) or 3))


def _reminder_interval():
    hours = float(getattr(settings, "TASK_OVERDUE_REMINDER_EVERY_HOURS", 24) or 0)
    return timedelta(hours=hours) if hours > 0 else None


def _max_reminders():
    return max(0, int(getattr(settings, "TASK_OVERDUE_MAX_REMINDERS", 3) or 0))


def task_link(task):
    """Where the task opens in Budgeting (also the notification's in-app link)."""
    return f"/task-management?taskId={task.pk}"


def open_task_queryset():
    from Project.models import Task
    return Task.objects.exclude(status__in=CLOSED_TASK_STATUSES).filter(assigned_to__isnull=False)


def check_overdue_tasks(now=None):
    """Mark newly overdue tasks and deliver what is still owed. Safe to run any number of
    times, also at the same time. Returns counts for logging and the management command."""
    from Project.models import Task

    now = now or timezone.now()
    today = now.astimezone(deadline_time_zone()).date()
    summary = {"marked_overdue": 0, "reminders_due": 0, "notified": 0, "emails_sent": 0, "emails_failed": 0, "emails_skipped": 0, "errors": 0}

    # 1. Mark tasks whose deadline has passed.
    candidates = open_task_queryset().filter(
        overdue_at__isnull=True, due_date__isnull=False, due_date__lte=today
    ).only("id", "due_date", "due_time", "assigned_to_id", "status")
    for task in candidates.iterator():
        deadline = task_deadline(task)
        if deadline is None or deadline > now:
            continue
        # Claim only if nothing changed since it was read (deadline, assignee, status).
        claimed = open_task_queryset().filter(
            pk=task.pk, overdue_at__isnull=True, due_date=task.due_date,
            due_time=task.due_time, assigned_to_id=task.assigned_to_id,
        ).update(overdue_at=now)
        if claimed:
            summary["marked_overdue"] += 1
            logger.info("Task %s marked overdue (deadline %s).", task.pk, deadline.isoformat())

    # 2. Start a follow-up reminder where the last notice is old enough and fully delivered
    #    (notification created; email sent, skipped, or out of retries).
    interval, limit = _reminder_interval(), _max_reminders()
    if interval and limit:
        delivered = Q(overdue_email_status__in=("sent", "skipped")) | Q(
            overdue_email_status="failed", overdue_email_attempts__gte=_max_email_attempts())
        due = open_task_queryset().filter(
            overdue_at__isnull=False, overdue_notified_at__lte=now - interval,
            overdue_reminder_count__lt=limit,
        ).filter(delivered).only("id", "overdue_at", "overdue_notified_at", "overdue_reminder_count")
        for task in due.iterator():
            claimed = open_task_queryset().filter(
                pk=task.pk, overdue_at=task.overdue_at, overdue_notified_at=task.overdue_notified_at,
                overdue_reminder_count=task.overdue_reminder_count,
            ).filter(delivered).update(
                overdue_reminder_count=F("overdue_reminder_count") + 1, overdue_notified_at=None,
                overdue_email_status="", overdue_email_attempts=0, overdue_email_attempted_at=None,
                overdue_email_error="",
            )
            if claimed:
                summary["reminders_due"] += 1
                logger.info("Task %s: overdue reminder %s started.", task.pk, task.overdue_reminder_count + 1)

    # 3. Notify for overdue tasks still owed a notification or an email.
    owed = open_task_queryset().filter(overdue_at__isnull=False).filter(
        Q(overdue_notified_at__isnull=True)
        | Q(overdue_email_status="")
        | Q(overdue_email_status="failed", overdue_email_attempts__lt=_max_email_attempts())
    ).select_related("assigned_to", "assigned_by", "created_by", "project", "milestone")
    for task in owed:
        try:
            if notify_in_app(task, now):
                summary["notified"] += 1
        except Exception:
            summary["errors"] += 1
            logger.exception("Overdue in-app notification for task %s failed.", task.pk)
        # The email is tried whatever happened above, and its failure can't undo the notification.
        try:
            result = send_overdue_email(task, now)
            if result:
                summary[f"emails_{result}"] += 1
        except Exception:
            summary["errors"] += 1
            logger.exception("Overdue email for task %s failed unexpectedly.", task.pk)

    if any(summary.values()):
        logger.info("Overdue task check: %s", summary)
    return summary


def notify_in_app(task, now):
    """Create the task's one overdue notification. False if it already has one (or the task
    closed or changed since it was read)."""
    with transaction.atomic():
        claimed = open_task_queryset().filter(
            pk=task.pk, overdue_at=task.overdue_at, overdue_notified_at__isnull=True,
            assigned_to_id=task.assigned_to_id,
        ).update(overdue_notified_at=now)
        if not claimed:
            return False
        Notification.objects.create(
            recipient_id=task.assigned_to_id,
            category="task",
            action=NOTIFICATION_ACTION,
            object_id=str(task.pk),
            actor=task.assigned_by or task.created_by,
            title=(f"Reminder: task still overdue: {task.title}" if task.overdue_reminder_count
                   else f"Task overdue: {task.title}")[:255],
            message=(
                f"\"{task.title}\"{_project_part(task)} was due {format_deadline(task)} and is not "
                "completed yet (Overdue). Please complete it and update its status."
            ),
            link=task_link(task),
        )
    task.overdue_notified_at = now
    return True


def _project_part(task):
    return f" (project {task.project.project_name})" if task.project_id else ""


def email_content(task):
    """(text, html) of the overdue email."""
    user_name = _person_name(task.assigned_to, "there")
    admin_name = _person_name(task.assigned_by or task.created_by, "Administrator")
    description = (task.description or "").strip() or "No description"
    due = format_deadline(task)
    project = task.project.project_name if task.project_id else "No project"
    milestone = task.milestone.name if task.milestone_id else "No milestone"
    status = f"Overdue ({task.get_status_display()})"
    link = f"{settings.FRONTEND_BASE_URL}{task_link(task)}"
    reminder = (f"This is reminder {task.overdue_reminder_count} for this task.\n\n"
                if task.overdue_reminder_count else "")

    text = (
        f"Hello {user_name},\n\n"
        "You have an assigned task that has not been completed within the scheduled deadline.\n\n"
        "Task Details:\n"
        f"Task Name: {task.title}\n"
        f"Task Description: {description}\n"
        f"Project: {project}\n"
        f"Milestone: {milestone}\n"
        f"Assigned By: {admin_name}\n"
        f"Due Date: {due}\n"
        f"Status: {status}\n\n"
        f"{reminder}"
        "Please complete the task as soon as possible and update its status.\n"
        f"Open the task: {link}\n\n"
        "Regards,\n"
        "Task Management System\n"
    )
    rows = "".join(
        f"<tr><td style=\"padding:4px 12px 4px 0;color:#555;vertical-align:top\">{label}</td>"
        f"<td style=\"padding:4px 0;vertical-align:top\">{value}</td></tr>"
        for label, value in (
            ("Task Name", escape(task.title)),
            ("Task Description", escape(description).replace("\n", "<br>")),
            ("Project", escape(project)),
            ("Milestone", escape(milestone)),
            ("Assigned By", escape(admin_name)),
            ("Due Date", escape(due)),
            ("Status", f"<strong style=\"color:#b42318\">{escape(status)}</strong>"),
        )
    )
    html = (
        "<div style=\"font-family:Arial,sans-serif;font-size:14px;color:#111\">"
        f"<p>Hello {escape(user_name)},</p>"
        "<p>You have an assigned task that has not been completed within the scheduled deadline.</p>"
        "<p><strong>Task Details:</strong></p>"
        f"<table style=\"border-collapse:collapse\">{rows}</table>"
        + (f"<p>{escape(reminder.strip())}</p>" if reminder else "")
        + "<p>Please complete the task as soon as possible and update its status.</p>"
        f"<p><a href=\"{escape(link)}\">Open the task in Budgeting</a></p>"
        "<p>Regards,<br>Task Management System</p>"
        "</div>"
    )
    return text, html


def send_overdue_email(task, now):
    """Send the task's overdue email if it is still owed. Returns 'sent', 'failed', 'skipped'
    or None (not owed, or another run has it)."""
    from Project.models import Task
    from myproject.email_backend import describe_email_error

    claimed = open_task_queryset().filter(pk=task.pk, overdue_at=task.overdue_at).filter(
        Q(overdue_email_status="")
        | Q(overdue_email_status="failed", overdue_email_attempts__lt=_max_email_attempts())
    ).update(
        overdue_email_status="sending",
        overdue_email_attempts=F("overdue_email_attempts") + 1,
        overdue_email_attempted_at=now,
    )
    if not claimed:
        return None

    mine = Task.objects.filter(pk=task.pk, overdue_email_status="sending")
    address = (getattr(task.assigned_to, "email", "") or task.assigned_to_email or "").strip()
    if not address:
        mine.update(overdue_email_status="skipped", overdue_email_error="no_email_address")
        logger.warning("Overdue email for task %s skipped: account %s has no email address.", task.pk, task.assigned_to_id)
        return "skipped"

    text, html = email_content(task)
    try:
        send_email(to=address, subject=EMAIL_SUBJECT, html=html, text=text)
    except Exception as exc:
        code, _message = describe_email_error(exc)
        mine.update(overdue_email_status="failed", overdue_email_error=code[:100])
        # The code only: the raw error can carry server replies and never helps the reader more.
        logger.warning("Overdue email for task %s to account %s failed (%s).", task.pk, task.assigned_to_id, code)
        return "failed"

    mine.update(overdue_email_status="sent", overdue_email_sent_at=timezone.now(), overdue_email_error="")
    logger.info("Overdue email for task %s sent to account %s.", task.pk, task.assigned_to_id)
    return "sent"
