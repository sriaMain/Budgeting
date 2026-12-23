"""Task timer Stop (POST /api/tasks/<id>/timer/stop/): stopping a running timer closes its open
TaskTimerLog, and the day's timesheet entry holds the day's time once."""
from datetime import date, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Account
from Project.models import Project, Task, TaskTimerLog, TimesheetEntry


# Stop / Start read and write markers in Redis directly: keep them out of the dev cache (db 4).
TEST_CACHES = {"default": {"BACKEND": "django_redis.cache.RedisCache", "LOCATION": "redis://127.0.0.1:6379/15",
                           "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient"}}}


@override_settings(CACHES=TEST_CACHES)
class TimerStopTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = Account.objects.create_user(username="worker", email="worker@example.com", password="x")
        self.project = Project.objects.create(
            project_name="Timer Project", project_type="internal", engagement_type="time_and_material",
            start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
        )
        self.task = Task.objects.create(project=self.project, title="Timed work", allocated_hours=Decimal("8"),
                                        assigned_to=self.user, start_date=date(2026, 1, 1), due_date=date(2026, 12, 31))
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def start(self):
        resp = self.api.post(f"/api/tasks/{self.task.pk}/timer/start/")
        self.assertIn(resp.status_code, (200, 201), resp.data)

    def backdate_open_log(self, minutes):
        """Pretend the running timer started `minutes` ago."""
        TaskTimerLog.objects.filter(task=self.task, user=self.user, is_active=True).update(
            start_time=timezone.now() - timedelta(minutes=minutes))

    def entry_hours(self):
        return TimesheetEntry.objects.get(task=self.task, timesheet__user=self.user, date=timezone.now().date()).hours

    def test_stop_without_pause_closes_the_running_log(self):
        self.start()
        self.backdate_open_log(30)
        resp = self.api.post(f"/api/tasks/{self.task.pk}/timer/stop/")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertFalse(TaskTimerLog.objects.filter(task=self.task, user=self.user, is_active=True).exists())
        log = TaskTimerLog.objects.get(task=self.task, user=self.user)
        self.assertIsNotNone(log.end_time)
        self.assertAlmostEqual(float(self.entry_hours()), 0.5, places=2)

    def test_pause_then_stop_counts_the_time_once(self):
        self.start()
        self.backdate_open_log(60)
        self.assertEqual(self.api.post(f"/api/tasks/{self.task.pk}/timer/pause/").status_code, 200)
        self.assertAlmostEqual(float(self.entry_hours()), 1.0, places=2)
        resp = self.api.post(f"/api/tasks/{self.task.pk}/timer/stop/")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertAlmostEqual(float(self.entry_hours()), 1.0, places=2)

    def test_resume_then_stop_without_pause(self):
        self.start()
        self.backdate_open_log(60)
        self.api.post(f"/api/tasks/{self.task.pk}/timer/pause/")
        self.start()
        self.backdate_open_log(30)
        resp = self.api.post(f"/api/tasks/{self.task.pk}/timer/stop/")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertFalse(TaskTimerLog.objects.filter(task=self.task, user=self.user, is_active=True).exists())
        self.assertAlmostEqual(float(self.entry_hours()), 1.5, places=2)

    def test_stop_with_nothing_recorded_still_refuses(self):
        resp = self.api.post(f"/api/tasks/{self.task.pk}/timer/stop/")
        self.assertEqual(resp.status_code, 400)
