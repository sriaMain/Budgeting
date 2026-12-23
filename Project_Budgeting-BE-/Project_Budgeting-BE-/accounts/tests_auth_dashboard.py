"""Dashboard role access (401 vs 403), refresh-cookie flow, logout revocation,
and the service endpoints (/ endpoint index, /favicon.ico).

Runs on Django's throwaway test database - nothing touches the real one.
"""
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from roles.models import Role

User = get_user_model()

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
MEMORY_LAYER = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
PASSWORD = "Str0ng-test-Passw0rd!"

ORG = "/api/dashboard/org-overview/"
ADMIN = "/api/dashboard/admin-overview/"
WEEKLY = "/api/timesheet/weekly-summary/"


@override_settings(CACHES=LOCMEM, CHANNEL_LAYERS=MEMORY_LAYER)
class DashboardRoleAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        def user(name, role=None, **extra):
            u = User.objects.create_user(username=name, email=f"{name}@example.test", password=PASSWORD, **extra)
            if role:
                u.roles.add(Role.objects.get_or_create(role_name=role)[0])
            return u

        # A superuser with no Role rows - exactly the local accounts that hit 403.
        cls.superuser = User.objects.create_superuser(username="root", email="root@example.test", password=PASSWORD)
        cls.admin = user("adm", "Admin")
        cls.manager = user("mgr", "Manager")
        cls.pm = user("pm", "Project Manager")
        cls.employee = user("emp", "Employee")
        cls.no_role = user("norole")

    def client_for(self, username):
        client = APIClient()
        response = client.post("/api/accounts/login/", {"identifier": username, "password": PASSWORD}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access_token']}")
        return client

    def assert_statuses(self, username, expected):
        client = self.client_for(username)
        for url, code in expected.items():
            with self.subTest(user=username, url=url):
                response = client.get(url)
                self.assertEqual(response.status_code, code, response.content[:300])
                if code == 403:
                    self.assertIn("error", response.json())

    def test_unauthenticated_gets_401(self):
        client = APIClient()
        for url in (ORG, ADMIN, WEEKLY):
            with self.subTest(url=url):
                self.assertEqual(client.get(url).status_code, 401)

    def test_invalid_token_gets_401(self):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION="Bearer not-a-token")
        self.assertEqual(client.get(ORG).status_code, 401)

    def test_superuser_without_roles_is_admin(self):
        self.assert_statuses("root", {ORG: 200, ADMIN: 200, WEEKLY: 200})

    def test_admin_role(self):
        self.assert_statuses("adm", {ORG: 200, ADMIN: 200, WEEKLY: 200})

    def test_manager_sees_dashboards_but_not_timesheet_review(self):
        # Timesheet summary keeps its existing rule: Project Manager / Admin only.
        self.assert_statuses("mgr", {ORG: 200, ADMIN: 200, WEEKLY: 403})

    def test_project_manager(self):
        self.assert_statuses("pm", {ORG: 200, ADMIN: 200, WEEKLY: 200})

    def test_employee_and_roleless_user_are_denied(self):
        self.assert_statuses("emp", {ORG: 403, ADMIN: 403, WEEKLY: 403})
        self.assert_statuses("norole", {ORG: 403, ADMIN: 403, WEEKLY: 403})

    def test_inactive_admin_role_does_not_grant_access(self):
        role = Role.objects.get(role_name="Admin")
        role.is_active = False
        role.save(update_fields=["is_active"])
        try:
            self.assert_statuses("adm", {ORG: 403})
        finally:
            role.is_active = True
            role.save(update_fields=["is_active"])


@override_settings(CACHES=LOCMEM, CHANNEL_LAYERS=MEMORY_LAYER)
class RefreshCookieTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser(username="root", email="root@example.test", password=PASSWORD)

    def login(self, client):
        response = client.post("/api/accounts/login/", {"identifier": "root", "password": PASSWORD}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("access_token", response.data)
        cookie = response.cookies["refresh_token"]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(int(cookie["max-age"]), 24 * 60 * 60)  # == REFRESH_TOKEN_LIFETIME
        return response

    def test_refresh_without_cookie_is_401(self):
        response = APIClient().post("/api/accounts/refresh/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["code"], "refresh_missing")

    def test_refresh_with_valid_cookie(self):
        client = APIClient()
        self.login(client)
        response = client.post("/api/accounts/refresh/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data["role"], "Admin")
        # The new access token works on a protected endpoint.
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access_token']}")
        self.assertEqual(client.get(ORG).status_code, 200)

    def test_stale_bearer_header_does_not_break_refresh(self):
        client = APIClient()
        self.login(client)
        client.credentials(HTTP_AUTHORIZATION="Bearer expired-or-garbage")
        self.assertEqual(client.post("/api/accounts/refresh/").status_code, 200)

    def test_invalid_cookie_is_401_and_cleared(self):
        client = APIClient()
        client.cookies["refresh_token"] = "garbage"
        response = client.post("/api/accounts/refresh/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["code"], "refresh_invalid")
        self.assertEqual(response.cookies["refresh_token"].value, "")

    def test_inactive_user_cannot_refresh(self):
        client = APIClient()
        self.login(client)
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        response = client.post("/api/accounts/refresh/")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["code"], "account_inactive")

    def test_logout_revokes_refresh_token(self):
        client = APIClient()
        self.login(client)
        token = client.cookies["refresh_token"].value
        # Logout works without an access token (e.g. it has already expired).
        response = client.post("/api/accounts/logout/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.cookies["refresh_token"].value, "")
        # Replaying the old cookie is refused: the token is blacklisted.
        replay = APIClient()
        replay.cookies["refresh_token"] = token
        self.assertEqual(replay.post("/api/accounts/refresh/").status_code, 401)


@override_settings(CACHES=LOCMEM, CHANNEL_LAYERS=MEMORY_LAYER)
class ServiceEndpointTests(TestCase):
    @override_settings(ENDPOINT_INDEX_ENABLED=True)
    def test_root_is_the_endpoint_index(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Project Budgeting API")

    def test_health_route_removed(self):
        self.assertEqual(self.client.get("/api/health/").status_code, 404)

    def test_favicon(self):
        self.assertEqual(self.client.get("/favicon.ico").status_code, 204)
