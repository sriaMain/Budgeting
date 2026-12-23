"""Endpoint index at "/" and "/api/" (core/endpoint_index.py)."""
import re

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import URLPattern, URLResolver, get_resolver, resolve
from rest_framework.test import APIClient

from core.endpoint_index import discover_endpoints, discover_groups, endpoint_index_view

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def expected_routes():
    """Independent walk of the URLconf minus what the index leaves out, in Django's order."""
    excluded = [re.compile(rx) for rx in settings.ENDPOINT_INDEX_EXCLUDE]
    out = []

    def walk(patterns, prefix=""):
        for p in patterns:
            if isinstance(p, URLResolver):
                walk(p.url_patterns, prefix + str(p.pattern))
            elif isinstance(p, URLPattern):
                route = prefix + str(p.pattern)
                if (p.callback is endpoint_index_view or p.callback.__module__.startswith("django.views.static")
                        or any(rx.search(route) for rx in excluded)):
                    continue
                out.append(route)

    walk(get_resolver().url_patterns)
    return out


@override_settings(CACHES=LOCMEM, ENDPOINT_INDEX_ENABLED=True)
class EndpointIndexTests(TestCase):
    def test_root_and_api_return_200_html(self):
        for url in ("/", "/api/"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Type"], "text/html; charset=utf-8")
                self.assertContains(response, "Project Budgeting API")
                self.assertContains(response, "api/accounts/")
                self.assertNotContains(response, "<script")

    def test_json_via_format_parameter_and_accept_header(self):
        by_param = self.client.get("/?format=json")
        self.assertEqual(by_param.status_code, 200)
        data = by_param.json()  # valid JSON
        self.assertEqual(data["count"], len(data["endpoints"]))
        by_header = self.client.get("/", HTTP_ACCEPT="application/json")
        self.assertEqual(by_header.json(), data)
        self.assertEqual(self.client.get("/api/?format=json").json(), data)

    def test_lists_every_route_in_django_order(self):
        endpoints = self.client.get("/?format=json").json()["endpoints"]
        self.assertEqual([e["pattern"] for e in endpoints], expected_routes())
        self.assertEqual([e["number"] for e in endpoints], list(range(1, len(endpoints) + 1)))

    def test_admin_static_private_and_index_routes_are_skipped(self):
        patterns = [e["pattern"] for e in discover_endpoints()]
        self.assertFalse(any(p.startswith("admin/") for p in patterns))
        self.assertNotIn("", patterns)
        self.assertNotIn("api/", patterns)
        self.assertNotIn("api/test/", patterns)
        self.assertNotIn("api/roles/cache-test/", patterns)
        self.assertFalse(any("emails/preview" in p for p in patterns))
        self.assertFalse(any("(?P<path>" in p for p in patterns))  # DEBUG static/media serving

    def test_methods_auth_view_and_links(self):
        rows = {e["pattern"]: e for e in discover_endpoints()}
        login = rows["api/accounts/login/"]
        self.assertEqual((login["methods"], login["auth"]), (["POST"], "Public"))
        self.assertEqual(login["view"], "accounts.views.LoginView")
        self.assertEqual(login["name"], "login")
        self.assertEqual(login["url"], "/api/accounts/login/")

        projects = rows["api/projects/"]
        self.assertEqual(projects["auth"], "JWT")
        self.assertEqual(projects["url"], "/api/projects/")
        self.assertTrue({"GET", "POST"} <= set(projects["methods"]))

        task = rows["api/tasks/<int:task_id>/"]
        self.assertIn("DELETE", task["methods"])
        self.assertIsNone(task["url"])  # has a path parameter

        self.assertEqual(rows["api/v1/projects/"]["auth"], "API key")
        self.assertEqual(rows["api/vendor-onboarding/public/<str:token>/"]["auth"], "Public")
        # Read is public, writes need a permission: the index reports both.
        services = rows["api/product-services/"]
        self.assertEqual(services["auth_by_method"]["GET"], "JWT")
        for e in rows.values():
            for m in e["methods"]:
                self.assertIn(m, ("GET", "POST", "PUT", "PATCH", "DELETE", "ANY"))
            self.assertIn(e["auth_by_method"].get(e["methods"][0]), ("Public", "JWT", "API key"))

    def test_no_secrets_in_output(self):
        blob = self.client.get("/?format=json").content.decode() + self.client.get("/").content.decode()
        for value in (settings.SECRET_KEY, settings.EMAIL_HOST_PASSWORD, settings.DATABASES["default"].get("PASSWORD")):
            if value and len(value) >= 8:
                self.assertNotIn(value, blob)

    def test_read_only(self):
        self.assertEqual(self.client.post("/").status_code, 400)

    def test_parameterized_endpoint_opens_constructed_url(self):
        response = self.client.post(
            "/?prefix=api/projects/",
            {"_endpoint_template": "api/projects/<int:project_id>/", "project_id": "123"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/api/projects/123/")

    def test_non_parameterized_endpoint_links_directly_to_api(self):
        response = self.client.get("/?prefix=api/projects/")
        self.assertContains(response, 'href="/api/projects/"')
        self.assertContains(response, "api/projects/")

    @override_settings(DEBUG=False)
    def test_works_with_debug_off_when_enabled(self):
        self.assertEqual(self.client.get("/").status_code, 200)


@override_settings(CACHES=LOCMEM, ENDPOINT_INDEX_ENABLED=True)
class EndpointGroupTests(TestCase):
    """Main page = API groups; ?prefix=<group> = that group's endpoints."""

    def group_json(self, prefix):
        response = self.client.get("/", {"prefix": prefix, "format": "json"})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_main_page_lists_groups_not_endpoints(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        for prefix in ("api/accounts/", "api/client/", "api/projects/", "api/vendor-onboarding/", "api/v1/"):
            self.assertContains(response, f'href="/?prefix={prefix}">{prefix}</a>')
        self.assertNotContains(response, "api/accounts/login/")  # children only inside the group
        self.assertNotContains(response, "Back to API Index")

    def test_groups_come_from_the_urlconf(self):
        groups = {g["prefix"]: g for g in discover_groups()}
        # Includes with their own prefix are one group each, even when two share it (api/v1/).
        self.assertEqual(set(groups["api/v1/"]["apps"]), {"hrms_integration", "Project"})
        # Apps mounted at plain api/ are grouped by their routes' first segment.
        self.assertIn("api/tasks/", groups)
        self.assertIn("api/invoices/", groups)
        # Every endpoint is in exactly one group, in Django's order.
        flat = [e["pattern"] for g in groups.values() for e in g["endpoints"]]
        self.assertEqual(sorted(flat), sorted(e["pattern"] for e in discover_endpoints()))
        self.assertEqual(len(flat), len(set(flat)) + flat.count("api/tasks/grouped-by-status/") - 1)

    def test_accounts_group_shows_only_account_endpoints(self):
        data = self.group_json("api/accounts/")
        patterns = [e["pattern"] for e in data["endpoints"]]
        self.assertIn("api/accounts/login/", patterns)
        self.assertTrue(all(p.startswith("api/accounts/") for p in patterns))
        self.assertEqual(data["count"], len(patterns))

    def test_client_group_shows_only_client_endpoints(self):
        patterns = [e["pattern"] for e in self.group_json("api/client/")["endpoints"]]
        self.assertIn("api/client/", patterns)
        self.assertIn("api/client/<int:pk>/", patterns)
        self.assertTrue(all(p.startswith("api/client/") for p in patterns))
        self.assertNotIn("api/pocs/", patterns)

    def test_projects_group_shows_only_project_endpoints_with_parameters_kept(self):
        patterns = [e["pattern"] for e in self.group_json("api/projects/")["endpoints"]]
        self.assertIn("api/projects/", patterns)
        self.assertIn("api/projects/<int:project_no>/budget/", patterns)
        self.assertTrue(all(p.startswith("api/projects/") for p in patterns))
        self.assertNotIn("api/tasks/", patterns)

    def test_group_page_html_navigation(self):
        response = self.client.get("/", {"prefix": "api/projects/"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<a href="/">Back to API Index</a>')
        self.assertContains(response, 'aria-label="Breadcrumb"')
        self.assertContains(response, 'href="/api/projects/"')  # no parameters: opens the API
        self.assertContains(response, "api/projects/&lt;int:project_no&gt;/budget/")  # shown, not linked
        self.assertNotContains(response, 'href="/api/projects/<int')
        self.assertNotContains(response, "api/accounts/login/")
        self.assertNotContains(response, "<script")
        # Back link target is the main index.
        self.assertContains(self.client.get("/"), "API groups")

    def test_group_from_api_path_and_unknown_group(self):
        self.assertEqual(self.client.get("/api/", {"prefix": "api/accounts/"}).status_code, 200)
        self.assertEqual(self.client.get("/", {"prefix": "api/no-such-group/"}).status_code, 404)

    def test_main_json_nests_endpoints_in_groups(self):
        data = self.client.get("/", HTTP_ACCEPT="application/json").json()
        self.assertEqual(data["group_count"], len(data["groups"]))
        accounts = next(g for g in data["groups"] if g["prefix"] == "api/accounts/")
        self.assertEqual(accounts["count"], len(accounts["endpoints"]))
        self.assertEqual(sum(g["count"] for g in data["groups"]), data["count"])


@override_settings(CACHES=LOCMEM)
class EndpointIndexSettingTests(TestCase):
    @override_settings(ENDPOINT_INDEX_ENABLED=False)
    def test_disabled_returns_404(self):
        self.assertEqual(self.client.get("/").status_code, 404)
        self.assertEqual(self.client.get("/api/?format=json").status_code, 404)


@override_settings(CACHES=LOCMEM)
class ExistingRoutesUnchangedTests(TestCase):
    def test_existing_api_routes_still_resolve(self):
        self.assertEqual(resolve("/api/projects/").func.view_class.__name__, "ProjectAPIView")
        self.assertEqual(resolve("/api/accounts/login/").func.view_class.__name__, "LoginView")
        self.assertEqual(resolve("/api/vendor-onboarding/vendors/invite/").url_name, "vendor-onboarding-invite")

    def test_authentication_still_enforced(self):
        api = APIClient()
        self.assertEqual(api.get("/api/projects/").status_code, 401)
        self.assertEqual(api.get("/api/countries/").status_code, 200)
