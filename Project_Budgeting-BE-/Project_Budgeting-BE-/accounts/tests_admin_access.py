"""Who can reach what: no public sign-up, admin-only account/role management,
employee login and self-service preserved, public portals and API-key
integrations unchanged.

Runs on Django's throwaway test database - no account is created in the real one.
"""
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from roles.models import Role

User = get_user_model()

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
PASSWORD = "Str0ng-test-Passw0rd!"


@override_settings(CACHES=LOCMEM)
class AdminOnlyAccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser(username="root", email="root@example.test", password=PASSWORD)
        cls.employee = User.objects.create_user(username="emp", email="emp@example.test", password=PASSWORD,
                                                first_name="Emp")
        cls.manager_role = Role.objects.get(role_name__iexact="manager")
        cls.employee.roles.add(cls.manager_role)
        cls.other = User.objects.create_user(username="other", email="other@example.test", password=PASSWORD)

    def login(self, identifier):
        client = APIClient()
        response = client.post("/api/accounts/login/", {"identifier": identifier, "password": PASSWORD}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.data['access_token']}")
        return client

    # --- logins -------------------------------------------------------------
    def test_admin_and_employee_can_log_in(self):
        self.login("root")
        self.login("emp")

    def test_wrong_password_rejected(self):
        response = APIClient().post("/api/accounts/login/", {"identifier": "emp", "password": "nope"}, format="json")
        self.assertIn(response.status_code, (400, 401))

    # --- no public sign-up / anonymous access -> 401 -------------------------
    def test_anonymous_requests_get_401(self):
        anon = APIClient()
        for method, url in [
            ("post", "/api/accounts/users/create/"),
            ("get", "/api/accounts/users/"),
            ("get", f"/api/accounts/users/{self.other.id}/"),
            ("put", f"/api/accounts/users/{self.other.id}/"),
            ("delete", f"/api/accounts/users/{self.other.id}/"),
            ("get", "/api/roles/roles/"),
            ("post", "/api/roles/roles/"),
            ("get", "/api/roles/permissions/"),
            ("get", "/api/pipeline-data/"),
            ("get", "/api/quotes/1/pdf/"),
            ("get", "/api/projects/"),
        ]:
            with self.subTest(method=method, url=url):
                self.assertEqual(getattr(anon, method)(url).status_code, 401)
        self.assertEqual(User.objects.count(), 3)

    # --- employees: allowed reads / self-service, denied admin actions -> 403 -
    def test_employee_cannot_create_users(self):
        client = self.login("emp")
        response = client.post("/api/accounts/users/create/", {"email": "x@example.test"}, format="json")
        self.assertEqual(response.status_code, 403)

    def test_employee_can_read_users_and_roles(self):
        client = self.login("emp")
        self.assertEqual(client.get("/api/accounts/users/").status_code, 200)
        self.assertEqual(client.get("/api/accounts/users/?employees=hrms").status_code, 200)
        self.assertEqual(client.get("/api/roles/roles/").status_code, 200)

    def test_employee_edits_own_profile_only(self):
        client = self.login("emp")
        own = client.put(f"/api/accounts/users/{self.employee.id}/", {"last_name": "Updated"}, format="json")
        self.assertEqual(own.status_code, 200, own.content)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.last_name, "Updated")
        other = client.put(f"/api/accounts/users/{self.other.id}/", {"last_name": "Hacked"}, format="json")
        self.assertEqual(other.status_code, 403)

    def test_employee_cannot_change_own_roles_or_active_flag(self):
        admin_role = Role.objects.get(role_name__iexact="admin")
        client = self.login("emp")
        for payload in ({"roles": [admin_role.id]}, {"is_active": False}):
            with self.subTest(payload=payload):
                response = client.put(f"/api/accounts/users/{self.employee.id}/", payload, format="json")
                self.assertEqual(response.status_code, 403)
        self.assertFalse(self.employee.roles.filter(pk=admin_role.pk).exists())

    def test_employee_cannot_deactivate_or_manage_roles(self):
        client = self.login("emp")
        self.assertEqual(client.delete(f"/api/accounts/users/{self.other.id}/").status_code, 403)
        self.assertEqual(client.post("/api/roles/roles/", {"role_name": "x"}, format="json").status_code, 403)
        self.assertEqual(client.delete(f"/api/roles/roles/{self.manager_role.id}/").status_code, 403)
        self.other.refresh_from_db()
        self.assertTrue(self.other.is_active)
        self.assertTrue(Role.objects.filter(pk=self.manager_role.pk).exists())

    # --- admin: full account management ---------------------------------------
    def test_admin_can_edit_role_and_deactivate(self):
        client = self.login("root")
        response = client.put(f"/api/accounts/users/{self.other.id}/", {"roles": [self.manager_role.id]}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(self.other.roles.filter(pk=self.manager_role.pk).exists())
        self.assertEqual(client.delete(f"/api/accounts/users/{self.other.id}/").status_code, 204)
        self.other.refresh_from_db()
        self.assertFalse(self.other.is_active)

    def test_admin_cannot_deactivate_self(self):
        client = self.login("root")
        self.assertEqual(client.delete(f"/api/accounts/users/{self.admin.id}/").status_code, 400)

    def test_admin_role_user_counts_as_admin(self):
        self.employee.roles.add(Role.objects.get(role_name__iexact="admin"))
        client = self.login("emp")
        self.assertEqual(client.delete(f"/api/accounts/users/{self.other.id}/").status_code, 204)

    def test_admin_create_validates_input(self):
        client = self.login("root")
        response = client.post("/api/accounts/users/create/", {}, format="json")
        self.assertEqual(response.status_code, 400)

    # --- unchanged public surfaces ---------------------------------------------
    def test_portal_support_endpoints_stay_public(self):
        anon = APIClient()
        self.assertEqual(anon.get("/api/country-codes/").status_code, 200)
        self.assertEqual(anon.get("/api/freelancer-onboarding/public/choices/").status_code, 200)
        self.assertEqual(anon.get("/api/freelancer-onboarding/public/not-a-real-token/").status_code, 404)

    def test_integration_endpoints_need_api_key(self):
        anon = APIClient()
        for url in ["/api/v1/project-assignments/", "/api/v1/projects/"]:
            with self.subTest(url=url):
                self.assertIn(anon.get(url).status_code, (401, 403))

    # --- screen choice: the frontend uses roles[0] -----------------------------
    def test_superuser_without_roles_gets_admin_screens(self):
        response = APIClient().post("/api/accounts/login/", {"identifier": "root", "password": PASSWORD}, format="json")
        self.assertEqual(response.data["user"]["roles"][0], "Admin")
        self.assertEqual(self.admin.roles.count(), 0)  # response only - nothing stored

    def test_refresh_keeps_admin_first_for_superuser(self):
        client = APIClient()
        client.post("/api/accounts/login/", {"identifier": "root", "password": PASSWORD}, format="json")
        response = client.post("/api/accounts/refresh/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.data["role"], "Admin")

    def test_employee_keeps_own_role(self):
        response = APIClient().post("/api/accounts/login/", {"identifier": "emp", "password": PASSWORD}, format="json")
        self.assertEqual([r.lower() for r in response.data["user"]["roles"]], ["manager"])
