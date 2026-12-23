"""Bell notifications: the notify_event() helper (actor excluded, de-duplicated, after commit),
the list / read APIs, and the per-module recipient rules."""
from datetime import date, timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import Account
from core import activity
from core.models import Notification

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@override_settings(CACHES=LOCMEM_CACHE)
class NotifyEventTests(TestCase):
    def setUp(self):
        cache.clear()
        self.alice = Account.objects.create_user(username="alice", email="a@example.com", password="x")
        self.bob = Account.objects.create_user(username="bob", email="b@example.com", password="x")

    def fire(self, recipients, actor=None, **kw):
        with self.captureOnCommitCallbacks(execute=True):
            activity.notify_event(recipients, "Thing happened", module="project", action="updated",
                                  object_id=7, link="/projects/7", actor=actor, **kw)

    def test_actor_is_never_notified_of_own_action(self):
        self.fire([self.alice, self.bob], actor=self.alice)
        self.assertEqual(list(Notification.objects.values_list("recipient__username", flat=True)), ["bob"])
        note = Notification.objects.get()
        self.assertEqual((note.category, note.action, note.object_id, note.actor), ("project", "updated", "7", self.alice))

    def test_same_event_is_not_duplicated(self):
        self.fire([self.bob, self.bob])
        self.fire([self.bob])
        self.assertEqual(Notification.objects.filter(recipient=self.bob).count(), 1)

    def test_rolled_back_action_notifies_nobody(self):
        with self.captureOnCommitCallbacks(execute=False):
            activity.notify_event(self.bob, "Never", module="project", action="x", object_id=1)
        self.assertFalse(Notification.objects.exists())

    def test_inactive_users_skipped(self):
        self.bob.is_active = False
        self.bob.save()
        self.fire([self.bob])
        self.assertFalse(Notification.objects.exists())


@override_settings(CACHES=LOCMEM_CACHE)
class NotificationApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = Account.objects.create_user(username="u1", email="u1@example.com", password="x")
        self.other = Account.objects.create_user(username="u2", email="u2@example.com", password="x")
        self.api = APIClient()
        self.api.force_authenticate(self.user)
        for i in range(25):
            Notification.objects.create(recipient=self.user, title=f"N{i}",
                                        category="vendor" if i % 5 == 0 else "project")
        Notification.objects.create(recipient=self.other, title="private")

    def test_list_is_paged_latest_first_and_only_mine(self):
        page = self.api.get("/api/notifications/?limit=10&offset=0").data
        self.assertEqual(page["total"], 25)
        self.assertEqual(page["unread_count"], 25)
        self.assertEqual(len(page["results"]), 10)
        self.assertEqual(page["results"][0]["title"], "N24")
        rest = self.api.get("/api/notifications/?limit=10&offset=20").data
        self.assertEqual(len(rest["results"]), 5)
        self.assertNotIn("private", [n["title"] for n in rest["results"]])

    def test_module_filter_and_fields(self):
        data = self.api.get("/api/notifications/?module=vendor").data
        self.assertEqual(data["total"], 5)
        self.assertEqual(set(data["results"][0]), {"id", "category", "module", "action", "object_id", "actor_name",
                                                   "title", "message", "link", "is_read", "created_at"})

    def test_mark_read_and_mark_all(self):
        first = Notification.objects.filter(recipient=self.user).first()
        self.assertEqual(self.api.post(f"/api/notifications/{first.pk}/read/").status_code, 200)
        self.assertEqual(self.api.get("/api/notifications/").data["unread_count"], 24)
        theirs = Notification.objects.get(recipient=self.other)
        self.assertEqual(self.api.post(f"/api/notifications/{theirs.pk}/read/").status_code, 404)
        self.api.post("/api/notifications/mark-all-read/")
        self.assertEqual(self.api.get("/api/notifications/").data["unread_count"], 0)
        self.assertFalse(Notification.objects.get(recipient=self.other).is_read)


@override_settings(CACHES=LOCMEM_CACHE)
class ModuleRuleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = Account.objects.create_superuser(username="boss", email="boss@example.com", password="x")
        self.pm = Account.objects.create_user(username="pm", email="pm@example.com", password="x")
        self.sales = Account.objects.create_user(username="sales", email="s@example.com", password="x")
        self.bystander = Account.objects.create_user(username="other", email="o@example.com", password="x")

    def test_project_rules(self):
        from Project.models import Project

        project = Project.objects.create(project_name="Portal", project_type="internal", start_date=date.today(),
                                         end_date=date.today() + timedelta(days=30), project_manager=self.pm)
        with self.captureOnCommitCallbacks(execute=True):
            activity.project_created(project, self.sales)
        self.assertTrue(Notification.objects.filter(recipient=self.pm, action="assigned").exists())
        self.assertTrue(Notification.objects.filter(recipient=self.admin, action="created").exists())

        before = activity.project_snapshot(project)
        project.status = "testing"
        project.save()
        with self.captureOnCommitCallbacks(execute=True):
            activity.project_updated(project, self.admin, before)
        self.assertTrue(Notification.objects.filter(recipient=self.pm, action="status_changed").exists())
        self.assertFalse(Notification.objects.filter(recipient=self.admin, action="status_changed").exists())
        self.assertFalse(Notification.objects.filter(recipient=self.bystander).exists())

    def test_quote_rules_and_drafts_stay_silent(self):
        from types import SimpleNamespace
        from decimal import Decimal

        draft = SimpleNamespace(pk=5, quote_name="Site", status="Draft", total_amount=Decimal("10"),
                                created_by=self.sales, author=self.sales)
        with self.captureOnCommitCallbacks(execute=True):
            activity.quote_created(draft, self.sales)
        self.assertFalse(Notification.objects.exists())

        quote = SimpleNamespace(pk=5, quote_name="Site", status="Proposal", total_amount=Decimal("12"),
                                created_by=self.sales, author=self.sales)
        with self.captureOnCommitCallbacks(execute=True):
            activity.quote_updated(quote, self.admin, {"status": "Scoping", "total_amount": Decimal("10")})
        owner = Notification.objects.filter(recipient=self.sales)
        self.assertEqual(set(owner.values_list("action", flat=True)), {"status_changed", "amount_changed"})
        self.assertEqual(owner.first().link, "/pipeline/quote/5")
        self.assertFalse(Notification.objects.filter(recipient=self.bystander).exists())
