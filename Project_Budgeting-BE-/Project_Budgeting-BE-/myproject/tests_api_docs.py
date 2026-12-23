"""OpenAPI schema (/api/schema/) and Swagger UI (/api/docs/)."""
from django.conf import settings
from django.test import TestCase, override_settings

from accounts.models import Account

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
MEMORY_LAYER = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


@override_settings(CACHES=LOCMEM, CHANNEL_LAYERS=MEMORY_LAYER, API_DOCS_PUBLIC=True)
class ApiDocsPublicTests(TestCase):
    def test_openapi_schema(self):
        response = self.client.get("/api/schema/?format=json")
        self.assertEqual(response.status_code, 200)
        schema = response.json()
        self.assertTrue(schema["openapi"].startswith("3."))
        self.assertIn("/api/projects/{project_id}/", schema["paths"])  # real parameter names
        self.assertIn("/api/vendor-onboarding/vendors/{pk}/", schema["paths"])
        self.assertNotIn("/api/schema/", schema["paths"])
        schemes = schema["components"]["securitySchemes"]
        self.assertIn("jwtAuth", schemes)
        self.assertEqual(schemes["ApiKeyAuth"]["name"], "X-API-Key")
        login = schema["paths"]["/api/accounts/login/"]["post"]
        self.assertEqual(login["tags"], ["Authentication"])
        self.assertEqual(schema["paths"]["/api/v1/projects/"]["get"]["security"], [{"ApiKeyAuth": []}])

    def test_yaml_schema_and_swagger_ui(self):
        self.assertEqual(self.client.get("/api/schema/").status_code, 200)
        swagger = self.client.get("/api/docs/")
        self.assertEqual(swagger.status_code, 200)
        self.assertContains(swagger, "swagger-ui")
        self.assertContains(swagger, "/api/schema/")

    def test_no_secrets_in_schema(self):
        blob = self.client.get("/api/schema/?format=json").content.decode()
        for value in (settings.SECRET_KEY, settings.EMAIL_HOST_PASSWORD, settings.DATABASES["default"].get("PASSWORD")):
            if value and len(value) >= 8:
                self.assertNotIn(value, blob)

    def test_health_route_is_gone(self):
        self.assertEqual(self.client.get("/api/health/").status_code, 404)


@override_settings(CACHES=LOCMEM, CHANNEL_LAYERS=MEMORY_LAYER, API_DOCS_PUBLIC=False)
class ApiDocsRestrictedTests(TestCase):
    URLS = ("/api/schema/", "/api/docs/")

    def test_anonymous_and_non_staff_are_refused(self):
        user = Account.objects.create_user(username="plain", email="plain@example.com", password="x")
        for client_user in (None, user):
            if client_user:
                self.client.force_login(client_user)
            for url in self.URLS:
                with self.subTest(url=url, user=client_user):
                    self.assertIn(self.client.get(url).status_code, (401, 403))

    def test_staff_can_read_docs(self):
        admin = Account.objects.create_superuser(username="admin", email="admin@example.com", password="x")
        self.client.force_login(admin)
        for url in self.URLS:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
