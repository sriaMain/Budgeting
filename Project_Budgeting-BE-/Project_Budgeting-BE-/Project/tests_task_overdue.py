"""Overdue tasks (Project/overdue.py): an admin assigns a task by the user's registered email with a
due date and time; once that passes on an open task the scheduler marks it overdue and the
assignee gets one in-app notification and one email - never twice, also when the check reruns."""
import smtplib
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock
from zoneinfo import ZoneInfo

from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Account
from core.models import Notification
from Project.models import Milestone, Project, Task
from Project.overdue import EMAIL_SUBJECT, check_overdue_tasks, task_deadline
from roles.models import Role

TZ = "Asia/Kolkata"


@override_settings(
    TASK_DEADLINE_TIME_ZONE=TZ,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    TASK_OVERDUE_EMAIL_MAX_ATTEMPTS=3,
)
class OverdueBase(TestCase):
    def setUp(self):
        self.admin = Account.objects.create_user(
            username="admin1", email="admin1@example.com", password="x", first_name="Asha", last_name="Admin")
        self.admin.roles.add(Role.objects.get_or_create(role_name="Admin")[0])
        self.user = Account.objects.create_user(
            username="emp1", email="Emp.One@example.com", password="x", first_name="Ravi", last_name="Kumar")
        self.user.roles.add(Role.objects.get_or_create(role_name="Employee")[0])
        self.other = Account.objects.create_user(
            username="emp2", email="emp2@example.com", password="x", first_name="Other", last_name="Person")
        self.other.roles.add(Role.objects.get_or_create(role_name="Employee")[0])
        self.project = Project.objects.create(
            project_name="Apollo Portal", project_type="internal", engagement_type="fixed",
            start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
        )
        self.admin_api = APIClient()
        self.admin_api.force_authenticate(self.admin)
        self.user_api = APIClient()
        self.user_api.force_authenticate(self.user)

    def make_task(self, due=None, **kw):
        """A task assigned to self.user, due at `due` (aware datetime; default: an hour ago)."""
        due = (due or timezone.now() - timedelta(hours=1)).astimezone(ZoneInfo(TZ))
        values = dict(project=self.project, title="Write release notes", description="Notes for v2.1",
                      allocated_hours=Decimal("0"), assigned_to=self.user, assigned_by=self.admin,
                      created_by=self.admin, start_date=due.date() - timedelta(days=3),
                      due_date=due.date(), due_time=due.time().replace(microsecond=0), status="planned")
        values.update(kw)
        return Task.objects.create(**values)

    def overdue_notifications(self, task):
        return Notification.objects.filter(category="task", action="overdue", object_id=str(task.pk))


class AdminAssignmentTests(OverdueBase):
    def payload(self, **kw):
        data = {"title": "Prepare demo", "description": "Demo for the client", "project": self.project.pk,
                "status": "planned", "start_date": "2026-12-01", "end_date": "2026-12-20", "due_time": "17:30"}
        data.update(kw)
        return data

    def test_admin_assigns_by_registered_email(self):
        resp = self.admin_api.post("/api/tasks/", self.payload(assigned_to_email="emp.one@EXAMPLE.com"), format="json")
        self.assertEqual(resp.status_code, 201, resp.data)
        task = Task.objects.get(title="Prepare demo")
        self.assertEqual(task.assigned_to_id, self.user.pk)
        self.assertEqual(task.assigned_to_email, "Emp.One@example.com")  # the registered address
        self.assertEqual(task.assigned_by_id, self.admin.pk)
        self.assertEqual((task.due_date, task.due_time), (date(2026, 12, 20), time(17, 30)))
        self.assertEqual(task_deadline(task), datetime(2026, 12, 20, 17, 30, tzinfo=ZoneInfo(TZ)))
        data = resp.data["task"]
        self.assertEqual(data["assigned_to"]["id"], self.user.pk)
        self.assertEqual(data["assigned_to_email"], "Emp.One@example.com")
        self.assertEqual(data["assigned_by"]["name"], "Asha Admin")
        self.assertFalse(data["is_overdue"])

    def test_unknown_email_is_rejected(self):
        resp = self.admin_api.post("/api/tasks/", self.payload(assigned_to_email="nobody@example.com"), format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("assigned_to_email", resp.data["errors"])
        self.assertFalse(Task.objects.filter(title="Prepare demo").exists())

    def test_email_and_id_must_name_the_same_user(self):
        resp = self.admin_api.post("/api/tasks/", self.payload(assigned_to=self.other.pk, assigned_to_email="emp.one@example.com"), format="json")
        self.assertEqual(resp.status_code, 400)

    def test_due_time_defaults_to_end_of_day(self):
        data = self.payload(assigned_to=self.user.pk)
        del data["due_time"]
        resp = self.admin_api.post("/api/tasks/", data, format="json")
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(Task.objects.get(title="Prepare demo").due_time, time(23, 59))

    def test_empty_or_null_due_time_is_optional(self):
        for i, value in enumerate(("", None, "  ")):
            resp = self.admin_api.post("/api/tasks/", self.payload(title=f"No due time {i}", due_time=value), format="json")
            self.assertEqual(resp.status_code, 201, resp.data)
            self.assertEqual(Task.objects.get(title=f"No due time {i}").due_time, time(23, 59))

    def test_given_due_time_is_saved(self):
        resp = self.admin_api.post("/api/tasks/", self.payload(title="With due time", due_time="10:15"), format="json")
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(Task.objects.get(title="With due time").due_time, time(10, 15))

    def test_start_and_end_dates_are_still_required(self):
        for missing in ("start_date", "end_date"):
            data = self.payload(title=f"Missing {missing}")
            del data[missing]
            resp = self.admin_api.post("/api/tasks/", data, format="json")
            self.assertEqual(resp.status_code, 400, (missing, resp.data))

    def test_employee_cannot_create_or_reassign(self):
        resp = self.user_api.post("/api/tasks/", self.payload(assigned_to=self.user.pk), format="json")
        self.assertEqual(resp.status_code, 403)
        task = self.make_task(due=timezone.now() + timedelta(days=2))
        resp = self.user_api.put(f"/api/tasks/{task.pk}/", {"assigned_to": self.other.pk}, format="json")
        self.assertEqual(resp.status_code, 403)
        task.refresh_from_db()
        self.assertEqual(task.assigned_to_id, self.user.pk)

    def test_admin_reassigns_by_email(self):
        task = self.make_task(due=timezone.now() + timedelta(days=2))
        resp = self.admin_api.put(f"/api/tasks/{task.pk}/", {"assigned_to_email": "emp2@example.com"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        task.refresh_from_db()
        self.assertEqual((task.assigned_to_id, task.assigned_to_email), (self.other.pk, "emp2@example.com"))


class OverdueCheckTests(OverdueBase):
    def test_overdue_task_gets_one_notification_and_one_email(self):
        task = self.make_task()
        summary = check_overdue_tasks()
        self.assertEqual((summary["marked_overdue"], summary["notified"], summary["emails_sent"]), (1, 1, 1))

        task.refresh_from_db()
        self.assertIsNotNone(task.overdue_at)
        self.assertIsNotNone(task.overdue_notified_at)
        self.assertEqual(task.overdue_email_status, "sent")
        self.assertIsNotNone(task.overdue_email_sent_at)
        self.assertEqual(task.overdue_email_attempts, 1)
        self.assertTrue(task.is_overdue)
        self.assertEqual(task.status, "planned")  # the status itself is left alone

        note = self.overdue_notifications(task).get()
        self.assertEqual(note.recipient_id, self.user.pk)
        self.assertEqual(note.title, "Task overdue: Write release notes")
        self.assertIn("not completed", note.message)
        self.assertEqual(note.link, f"/task-management?taskId={task.pk}")
        self.assertFalse(note.is_read)

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["Emp.One@example.com"])
        self.assertEqual(message.subject, "Reminder: Your Assigned Task Is Overdue")
        self.assertEqual(message.subject, EMAIL_SUBJECT)
        for line in ("Hello Ravi Kumar,",
                     "You have an assigned task that has not been completed within the scheduled deadline.",
                     "Task Name: Write release notes", "Task Description: Notes for v2.1",
                     "Assigned By: Asha Admin", "Status: Overdue",
                     "Please complete the task as soon as possible and update its status.",
                     "Regards,\nTask Management System"):
            self.assertIn(line, message.body)
        self.assertIn(f"Due Date: {task.due_date.strftime('%d %b %Y')}", message.body)
        self.assertIn("Write release notes", message.alternatives[0][0])

    def test_reruns_send_nothing_more(self):
        self.make_task()
        check_overdue_tasks()
        for _ in range(3):
            summary = check_overdue_tasks()
            self.assertFalse(any(summary.values()), summary)
        self.assertEqual(Notification.objects.filter(action="overdue").count(), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_completed_and_not_yet_due_tasks_are_left_alone(self):
        done = self.make_task(status="completed", title="Done")
        later = self.make_task(due=timezone.now() + timedelta(minutes=30), title="Later today")
        unassigned = self.make_task(assigned_to=None, title="Nobody")
        check_overdue_tasks()
        for task in (done, later, unassigned):
            task.refresh_from_db()
            self.assertIsNone(task.overdue_at, task.title)
        self.assertFalse(Notification.objects.filter(action="overdue").exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_deadline_is_read_in_the_deadline_time_zone(self):
        now = datetime(2026, 12, 18, 12, 0, tzinfo=ZoneInfo(TZ))  # 06:30 UTC
        before = self.make_task(due=datetime(2026, 12, 18, 11, 59, tzinfo=ZoneInfo(TZ)), title="Due 11:59 IST")
        after = self.make_task(due=datetime(2026, 12, 18, 12, 1, tzinfo=ZoneInfo(TZ)), title="Due 12:01 IST")
        check_overdue_tasks(now=now)
        before.refresh_from_db(); after.refresh_from_db()
        self.assertIsNotNone(before.overdue_at)
        self.assertIsNone(after.overdue_at)

    def test_task_without_due_time_is_due_at_the_end_of_its_date(self):
        task = self.make_task(due=datetime(2026, 12, 18, 9, 0, tzinfo=ZoneInfo(TZ)), due_time=None)
        check_overdue_tasks(now=datetime(2026, 12, 18, 23, 0, tzinfo=ZoneInfo(TZ)))
        task.refresh_from_db()
        self.assertIsNone(task.overdue_at)
        check_overdue_tasks(now=datetime(2026, 12, 19, 0, 0, 1, tzinfo=ZoneInfo(TZ)))
        task.refresh_from_db()
        self.assertIsNotNone(task.overdue_at)

    def test_email_failure_keeps_the_notification_and_is_retried_but_never_marked_sent(self):
        task = self.make_task()
        error = smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")
        with mock.patch("Project.overdue.send_email", side_effect=error), self.assertLogs("Project.overdue", "WARNING") as logs:
            summary = check_overdue_tasks()
        self.assertEqual((summary["notified"], summary["emails_failed"]), (1, 1))
        task.refresh_from_db()
        self.assertEqual(self.overdue_notifications(task).count(), 1)
        self.assertEqual(task.overdue_email_status, "failed")
        self.assertEqual(task.overdue_email_error, "auth_failed")
        self.assertIsNone(task.overdue_email_sent_at)
        self.assertNotIn("Emp.One@example.com", "\n".join(logs.output))  # account id, not the address

        # Retried on later runs until the limit - then left as failed.
        with mock.patch("Project.overdue.send_email", side_effect=error):
            check_overdue_tasks()
            check_overdue_tasks()
            summary = check_overdue_tasks()
        self.assertEqual(summary["emails_failed"], 0)
        task.refresh_from_db()
        self.assertEqual((task.overdue_email_status, task.overdue_email_attempts), ("failed", 3))
        self.assertEqual(self.overdue_notifications(task).count(), 1)

    def test_retry_that_succeeds_is_sent_once(self):
        task = self.make_task()
        with mock.patch("Project.overdue.send_email", side_effect=OSError("network down")):
            check_overdue_tasks()
        check_overdue_tasks()
        check_overdue_tasks()
        task.refresh_from_db()
        self.assertEqual((task.overdue_email_status, task.overdue_email_attempts), ("sent", 2))
        self.assertEqual(len(mail.outbox), 1)

    def test_assignee_without_email_still_gets_the_notification(self):
        self.user.email = ""
        self.user.save()
        task = self.make_task()
        check_overdue_tasks()
        task.refresh_from_db()
        self.assertEqual(task.overdue_email_status, "skipped")
        self.assertEqual(self.overdue_notifications(task).count(), 1)
        self.assertEqual(len(mail.outbox), 0)

    def test_stale_save_does_not_clear_the_overdue_marker(self):
        task = self.make_task()
        stale = Task.objects.get(pk=task.pk)  # loaded before the check ran
        check_overdue_tasks()
        stale.description = "Edited elsewhere"
        stale.save()
        task.refresh_from_db()
        self.assertEqual(task.description, "Edited elsewhere")
        self.assertIsNotNone(task.overdue_at)
        self.assertEqual(task.overdue_email_status, "sent")
        check_overdue_tasks()
        self.assertEqual(len(mail.outbox), 1)

    def test_new_deadline_starts_a_new_overdue_event(self):
        task = self.make_task()
        check_overdue_tasks()
        new_due = timezone.now().astimezone(ZoneInfo(TZ)) + timedelta(days=1)
        resp = self.admin_api.patch(f"/api/tasks/{task.pk}/", {"end_date": new_due.date().isoformat(),
                                                             "due_time": new_due.strftime("%H:%M")}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        task.refresh_from_db()
        self.assertIsNone(task.overdue_at)
        self.assertEqual(task.overdue_email_status, "")
        self.assertFalse(resp.data["task"]["is_overdue"])
        # Not due yet: nothing. Once the new deadline passes: one more of each.
        check_overdue_tasks()
        self.assertEqual(len(mail.outbox), 1)
        check_overdue_tasks(now=new_due + timedelta(minutes=2))
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(self.overdue_notifications(task).count(), 2)

    def test_completing_the_task_clears_is_overdue(self):
        task = self.make_task()
        check_overdue_tasks()
        resp = self.user_api.patch(f"/api/tasks/{task.pk}/", {"status": "completed"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertFalse(resp.data["task"]["is_overdue"])

    def test_management_command(self):
        self.make_task()
        out = StringIO()
        call_command("check_overdue_tasks", stdout=out)
        self.assertIn("marked_overdue: 1", out.getvalue())
        self.assertEqual(len(mail.outbox), 1)

    def test_celery_task(self):
        from Project.tasks import check_overdue_tasks as celery_task
        self.make_task()
        self.assertEqual(celery_task()["emails_sent"], 1)


class OverdueVisibilityTests(OverdueBase):
    def setUp(self):
        super().setUp()
        self.mine = self.make_task(title="Mine")
        self.theirs = self.make_task(title="Theirs", assigned_to=self.other)
        check_overdue_tasks()

    def test_user_sees_only_their_notifications_and_reads_them(self):
        resp = self.user_api.get("/api/notifications/")
        self.assertEqual(resp.status_code, 200)
        titles = [n["title"] for n in resp.data["results"]]
        self.assertEqual(titles, ["Task overdue: Mine"])
        self.assertEqual(resp.data["unread_count"], 1)
        note = resp.data["results"][0]
        self.assertEqual(note["link"], f"/task-management?taskId={self.mine.pk}")

        # Someone else's notification can't be marked read.
        theirs = self.overdue_notifications(self.theirs).get()
        self.assertEqual(self.user_api.post(f"/api/notifications/{theirs.pk}/read/").status_code, 404)

        self.assertIn(self.user_api.post(f"/api/notifications/{note['id']}/read/").status_code, (200, 204))
        self.assertEqual(self.user_api.get("/api/notifications/").data["unread_count"], 0)

    def test_user_opens_the_task_from_the_notification(self):
        resp = self.user_api.get(f"/api/tasks/{self.mine.pk}/")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data["is_overdue"])
        self.assertEqual(resp.data["overdue_email_status"], "sent")
        self.assertEqual(self.user_api.get(f"/api/tasks/{self.theirs.pk}/").status_code, 403)

    def test_admin_lists_overdue_tasks_with_notification_status(self):
        Notification.objects.filter(object_id=str(self.mine.pk), action="overdue").update(is_read=True)
        resp = self.admin_api.get("/api/tasks/overdue/")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["count"], 2)
        rows = {r["title"]: r for r in resp.data["results"]}
        mine = rows["Mine"]
        self.assertEqual(mine["assigned_to"]["email"], "Emp.One@example.com")
        self.assertEqual(mine["assigned_by"]["name"], "Asha Admin")
        self.assertEqual(mine["email"]["status"], "sent")
        self.assertIsNotNone(mine["email"]["sent_at"])
        self.assertIsNotNone(mine["notification"]["created_at"])
        self.assertTrue(mine["notification"]["is_read"])
        self.assertFalse(rows["Theirs"]["notification"]["is_read"])

        resp = self.admin_api.get("/api/tasks/overdue/", {"email_status": "failed"})
        self.assertEqual(resp.data["count"], 0)

    def test_completed_tasks_drop_off_the_admin_list(self):
        Task.objects.filter(pk=self.mine.pk).update(status="completed")
        resp = self.admin_api.get("/api/tasks/overdue/")
        self.assertEqual([r["title"] for r in resp.data["results"]], ["Theirs"])

    def test_users_cannot_see_the_admin_list(self):
        self.assertEqual(self.user_api.get("/api/tasks/overdue/").status_code, 403)


class LoggedInWorkflowTests(OverdueBase):
    """The whole flow with real JWT logins (POST /api/accounts/login/), as the two screens use it."""
    PASSWORD = "Workflow-Test-Pass-1"

    def login(self, account):
        account.set_password(self.PASSWORD)
        account.save()
        client = APIClient()
        resp = client.post("/api/accounts/login/", {"identifier": account.username, "password": self.PASSWORD}, format="json")
        self.assertEqual(resp.status_code, 200, resp.content)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {resp.data['access_token']}")
        return client

    def test_admin_assigns_scheduler_notifies_user_reads(self):
        admin, user = self.login(self.admin), self.login(self.user)
        due = timezone.now().astimezone(ZoneInfo(TZ)) + timedelta(minutes=10)

        # Admin creates and assigns the task by the user's registered email.
        resp = admin.post("/api/tasks/", {
            "title": "Quarterly report", "description": "Q4 numbers", "project": self.project.pk,
            "status": "planned", "assigned_to_email": "emp.one@example.com",
            "start_date": (due.date() - timedelta(days=1)).isoformat(), "end_date": due.date().isoformat(),
            "due_time": due.strftime("%H:%M"),
        }, format="json")
        self.assertEqual(resp.status_code, 201, resp.data)
        task_id = resp.data["task"]["id"]
        before = user.get("/api/notifications/").data["unread_count"]  # the assignment notice
        # The existing "Task Assigned" email went out on create; only overdue emails count below.
        self.assertEqual([m.subject for m in mail.outbox], ["Task Assigned: Quarterly report"])
        mail.outbox.clear()

        # Not due yet.
        check_overdue_tasks()
        self.assertEqual(len(mail.outbox), 0)

        # Deadline passes: one notification and one email, however often the check runs.
        later = due + timedelta(minutes=1)
        for _ in range(3):
            check_overdue_tasks(now=later)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["Emp.One@example.com"])

        feed = user.get("/api/notifications/").data
        self.assertEqual(feed["unread_count"], before + 1)
        note = next(n for n in feed["results"] if n["title"] == "Task overdue: Quarterly report")
        self.assertEqual(note["link"], f"/task-management?taskId={task_id}")

        # The link opens the task, shown as overdue.
        detail = user.get(f"/api/tasks/{task_id}/")
        self.assertEqual(detail.status_code, 200)
        self.assertTrue(detail.data["is_overdue"])

        # Reading it lowers the badge count.
        user.post(f"/api/notifications/{note['id']}/read/")
        self.assertEqual(user.get("/api/notifications/").data["unread_count"], before)

        # Admin sees it with its notification status; the user can't open that list.
        rows = admin.get("/api/tasks/overdue/").data["results"]
        self.assertEqual([(r["id"], r["email"]["status"], r["notification"]["is_read"]) for r in rows], [(task_id, "sent", True)])
        self.assertEqual(user.get("/api/tasks/overdue/").status_code, 403)

        # The user completes it: no longer overdue, off the admin list, nothing more sent.
        self.assertEqual(user.patch(f"/api/tasks/{task_id}/", {"status": "completed"}, format="json").status_code, 200)
        self.assertEqual(admin.get("/api/tasks/overdue/").data["count"], 0)
        check_overdue_tasks(now=later + timedelta(hours=1))
        self.assertEqual(len(mail.outbox), 1)


@override_settings(TASK_OVERDUE_REMINDER_EVERY_HOURS=24, TASK_OVERDUE_MAX_REMINDERS=2,
                   FRONTEND_BASE_URL="https://budgeting.example.test")
class OverdueReminderScheduleTests(OverdueBase):
    """Follow-up reminders while an overdue task stays open, and who gets them."""

    def later(self, hours):
        return timezone.now() + timedelta(hours=hours)

    def test_completed_before_due_date_gets_nothing(self):
        task = self.make_task(due=self.later(2))
        self.user_api.patch(f"/api/tasks/{task.pk}/", {"status": "completed"}, format="json")
        for hours in (3, 30, 60):
            check_overdue_tasks(now=self.later(hours))
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(self.overdue_notifications(task).count(), 0)

    def test_email_and_notification_carry_the_task_details(self):
        milestone = Milestone.objects.create(project=self.project, name="Release 2.1", sequence=1)
        task = self.make_task(milestone=milestone)
        check_overdue_tasks()
        message = mail.outbox[0]
        self.assertEqual(message.subject, "Reminder: Your Assigned Task Is Overdue")
        for line in ("Project: Apollo Portal", "Milestone: Release 2.1", "Status: Overdue (Planned)",
                     f"Open the task: https://budgeting.example.test/task-management?taskId={task.pk}"):
            self.assertIn(line, message.body)
        html = message.alternatives[0][0]
        self.assertIn(f'href="https://budgeting.example.test/task-management?taskId={task.pk}"', html)
        note = self.overdue_notifications(task).get()
        self.assertIn("Apollo Portal", note.message)
        self.assertIn("Overdue", note.message)
        self.assertIn(task.due_date.strftime("%d %b %Y"), note.message)

    def test_follow_ups_on_schedule_without_duplicates(self):
        task = self.make_task()
        check_overdue_tasks()
        # Before the interval: nothing more, however often the check runs.
        for hours in (1, 12, 23):
            check_overdue_tasks(now=self.later(hours))
        self.assertEqual(len(mail.outbox), 1)

        summary = check_overdue_tasks(now=self.later(25))
        self.assertEqual((summary["reminders_due"], summary["notified"], summary["emails_sent"]), (1, 1, 1))
        check_overdue_tasks(now=self.later(26))  # same window again: no duplicate
        self.assertEqual(len(mail.outbox), 2)
        notes = self.overdue_notifications(task).order_by("id")
        self.assertEqual(notes.count(), 2)
        self.assertEqual(notes.last().title, "Reminder: task still overdue: Write release notes")
        self.assertIn("This is reminder 1 for this task.", mail.outbox[1].body)

        check_overdue_tasks(now=self.later(50))   # reminder 2 (the configured maximum)
        check_overdue_tasks(now=self.later(80))   # past the maximum: nothing
        check_overdue_tasks(now=self.later(200))
        self.assertEqual(len(mail.outbox), 3)
        task.refresh_from_db()
        self.assertEqual(task.overdue_reminder_count, 2)
        self.assertEqual(self.overdue_notifications(task).count(), 3)

    @override_settings(TASK_OVERDUE_MAX_REMINDERS=0)
    def test_follow_ups_can_be_switched_off(self):
        self.make_task()
        check_overdue_tasks()
        check_overdue_tasks(now=self.later(48))
        self.assertEqual(len(mail.outbox), 1)

    def test_completed_after_due_date_stops_reminders(self):
        task = self.make_task()
        check_overdue_tasks()
        resp = self.user_api.patch(f"/api/tasks/{task.pk}/", {"status": "completed"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        task.refresh_from_db()
        self.assertEqual(task.status, "completed")
        for hours in (25, 50, 75):
            check_overdue_tasks(now=self.later(hours))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.overdue_notifications(task).count(), 1)

    def test_deleted_task_gets_nothing_more(self):
        task = self.make_task()
        check_overdue_tasks()
        task.delete()
        check_overdue_tasks(now=self.later(25))
        self.assertEqual(len(mail.outbox), 1)

    def test_due_date_moved_later_follows_the_new_date(self):
        task = self.make_task()
        check_overdue_tasks()
        check_overdue_tasks(now=self.later(25))   # one follow-up on the old deadline
        self.assertEqual(len(mail.outbox), 2)
        new_due = (timezone.now() + timedelta(days=3)).astimezone(ZoneInfo(TZ))
        resp = self.admin_api.patch(f"/api/tasks/{task.pk}/", {"end_date": new_due.date().isoformat(),
                                                             "due_time": new_due.strftime("%H:%M")}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        task.refresh_from_db()
        self.assertEqual(task.overdue_reminder_count, 0)
        check_overdue_tasks(now=self.later(50))   # old schedule no longer applies
        check_overdue_tasks(now=new_due - timedelta(minutes=5))
        self.assertEqual(len(mail.outbox), 2)
        check_overdue_tasks(now=new_due + timedelta(minutes=5))
        self.assertEqual(len(mail.outbox), 3)

    def test_reassigned_task_reminds_only_the_new_assignee(self):
        task = self.make_task()
        check_overdue_tasks()
        resp = self.admin_api.patch(f"/api/tasks/{task.pk}/", {"assigned_to_email": "emp2@example.com"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        check_overdue_tasks()
        check_overdue_tasks(now=self.later(25))
        overdue_mail = [m.to for m in mail.outbox if m.subject == EMAIL_SUBJECT]  # not the assignment email
        self.assertEqual(overdue_mail, [["Emp.One@example.com"], ["emp2@example.com"], ["emp2@example.com"]])
        recipients = set(self.overdue_notifications(task).exclude(recipient=self.user).values_list("recipient_id", flat=True))
        self.assertEqual(recipients, {self.other.pk})
        self.assertEqual(self.overdue_notifications(task).filter(recipient=self.user).count(), 1)

    def test_follow_up_email_failure_is_logged_and_retried(self):
        task = self.make_task()
        check_overdue_tasks()
        error = smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        with mock.patch("Project.overdue.send_email", side_effect=error), \
                self.assertLogs("Project.overdue", "WARNING") as logs:
            summary = check_overdue_tasks(now=self.later(25))
        self.assertEqual((summary["notified"], summary["emails_failed"]), (1, 1))
        self.assertTrue(any("failed" in line for line in logs.output))
        task.refresh_from_db()
        self.assertEqual(task.overdue_email_status, "failed")
        summary = check_overdue_tasks(now=self.later(25.1))   # next run retries and succeeds
        self.assertEqual(summary["emails_sent"], 1)
        check_overdue_tasks(now=self.later(25.2))
        self.assertEqual(len(mail.outbox), 2)                  # first notice + the retried reminder
        self.assertEqual(self.overdue_notifications(task).count(), 2)

    def test_unassigned_task_gets_nothing(self):
        self.make_task(assigned_to=None)
        check_overdue_tasks()
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(Notification.objects.filter(action="overdue").count(), 0)

    def test_many_employees_and_tasks(self):
        a1 = self.make_task(title="Task A1")
        a2 = self.make_task(title="Task A2")
        b1 = self.make_task(title="Task B1", assigned_to=self.other)
        self.make_task(title="Task B2", assigned_to=self.other, status="completed")
        self.make_task(title="Task B3", assigned_to=self.other, due=self.later(100))  # not due yet
        summary = check_overdue_tasks()
        self.assertEqual(summary["emails_sent"], 3)
        sent = sorted((m.to[0], m.body.split("Task Name: ")[1].split("\n")[0]) for m in mail.outbox)
        self.assertEqual(sent, [("Emp.One@example.com", "Task A1"), ("Emp.One@example.com", "Task A2"),
                                ("emp2@example.com", "Task B1")])
        for task, person in ((a1, self.user), (a2, self.user), (b1, self.other)):
            self.assertEqual(list(self.overdue_notifications(task).values_list("recipient_id", flat=True)), [person.pk])
        check_overdue_tasks(now=self.later(25))
        self.assertEqual(len(mail.outbox), 6)
