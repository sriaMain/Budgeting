"""Editing a project created from a Confirmed quotation: updates in place, keeps the statuses."""
from rest_framework.test import APIClient

from accounts.models import Account
from Project.models import Project
from roles.models import Role

from .tests_quote_project_sync import _ProjectFromQuoteTestCase


class ConfirmedProjectEditTests(_ProjectFromQuoteTestCase):
    def setUp(self):
        super().setUp()
        self.project = self.create_project()
        self.status_before = self.project.status

    def edit_payload(self, **extra):
        """What the Edit Project form sends (AddQuotePage, project mode) when the status is untouched."""
        return {
            "project_name": "Website build - phase 1",
            "start_date": "2026-01-05",
            "end_date": "2026-06-30",
            "client": self.client_company.pk,
            "client_poc": None,
            **extra,
        }

    def api_for(self, role_name=None):
        user = Account.objects.create_user(username=f"u-{role_name or 'plain'}", email=f"{role_name or 'plain'}@example.com", password="x")
        if role_name:
            user.roles.set([Role.objects.get_or_create(role_name=role_name)[0]])
        api = APIClient()
        api.force_authenticate(user)
        return api

    def assert_confirmed_and_unchanged_status(self):
        self.quote.refresh_from_db()
        self.project.refresh_from_db()
        self.assertEqual(self.quote.status, "Confirmed")
        self.assertEqual(self.project.status, self.status_before)

    def test_admin_edit_updates_the_same_project_and_keeps_confirmed(self):
        count = Project.objects.count()
        resp = self.api.put(f"/api/projects/{self.project.pk}/", self.edit_payload(), format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(Project.objects.count(), count)  # no duplicate
        self.assert_confirmed_and_unchanged_status()
        self.assertEqual(self.project.project_name, "Website build - phase 1")
        self.assertEqual(str(self.project.end_date), "2026-06-30")
        # What the details page and the list read back after a refresh.
        detail = self.project_detail(self.project)
        self.assertEqual((detail["project_name"], detail["end_date"]), ("Website build - phase 1", "2026-06-30"))
        self.assertEqual(detail["status"], self.status_before)
        quote = self.api.get(f"/api/quotes/{self.quote.pk}/").data
        self.assertEqual(quote["status"], "Confirmed")

    def test_patch_is_supported(self):
        resp = self.api.patch(f"/api/projects/{self.project.pk}/", {"project_name": "Renamed"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.project.refresh_from_db()
        self.assertEqual(self.project.project_name, "Renamed")
        self.assert_confirmed_and_unchanged_status()

    def test_status_changes_only_when_sent_explicitly(self):
        resp = self.api.put(f"/api/projects/{self.project.pk}/", self.edit_payload(status="development"), format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.project.refresh_from_db()
        self.assertEqual(self.project.status, "development")
        self.quote.refresh_from_db()
        self.assertEqual(self.quote.status, "Confirmed")

    def test_project_manager_can_edit_like_an_admin(self):
        resp = self.api_for("Project Manager").put(f"/api/projects/{self.project.pk}/", self.edit_payload(), format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.project.refresh_from_db()
        self.assertEqual(self.project.project_name, "Website build - phase 1")
        self.assert_confirmed_and_unchanged_status()

    def test_user_without_a_manager_role_cannot_edit(self):
        api = self.api_for()
        for method in ("put", "patch"):
            resp = getattr(api, method)(f"/api/projects/{self.project.pk}/", self.edit_payload(), format="json")
            self.assertEqual(resp.status_code, 403)
        self.project.refresh_from_db()
        self.assertEqual(self.project.project_name, "Website build")
        self.assert_confirmed_and_unchanged_status()
