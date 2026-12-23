"""NxERP Helpdesk (helpdesk X-API-Key): show each signed-in user the Budgeting tasks assigned to
their email, and look employees up by email / employee ID.

GET /api/v1/tasks/?assignee_email=<email>          tasks assigned to that employee / freelancer
GET /api/v1/projects/<id>/tasks/?assignee_email=   the same within one project
GET /api/v1/employees/?email=&employee_id=&search=&include_inactive=true
"""
from datetime import date
from decimal import Decimal

from django.test import override_settings
from rest_framework.test import APIClient

from hrms_integration.models import HrmsEmployee
from Project.models import Task
from Project.tests_resources import ResourceTabBase
from roles.models import Role

KEY = "hd_test_key_nxerp"
AIRA_KEY = "aira_test_key_not_helpdesk"


@override_settings(HELPDESK_INBOUND_API_KEYS=[KEY], AIRA_INBOUND_API_KEYS=[AIRA_KEY])
class NxerpTaskAndEmployeeApiTests(ResourceTabBase):
    def setUp(self):
        super().setUp()
        self.manager.roles.add(Role.objects.get_or_create(role_name="Admin")[0])
        self.hd = APIClient()
        self.hd.credentials(HTTP_X_API_KEY=KEY)
        # AIRA employee with no Budgeting login (assigned directly), with an AIRA email.
        self.cara = HrmsEmployee.objects.create(employee_id="30000001", full_name="Cara New", email="cara@example.com")
        self.t_cara = Task.objects.create(project=self.project, milestone=self.m2, title="Build API",
                                          allocated_hours=Decimal("0"), assigned_hrms_employee=self.cara,
                                          start_date=date(2026, 3, 1), due_date=date(2026, 3, 20), status="in_progress")
        # Employee with an account (email 20000001@example.com).
        self.t_bob = Task.objects.create(project=self.project, milestone=self.m1, title="Write spec",
                                         allocated_hours=Decimal("0"), assigned_to=self.bob,
                                         start_date=date(2026, 2, 1), due_date=date(2026, 2, 10), created_by=self.manager)
        # Freelancer task (fiona@example.com).
        self.t_free = Task.objects.create(project=self.project, milestone=self.m1, title="Design screens",
                                          allocated_hours=Decimal("0"), start_date=date(2026, 2, 1), due_date=date(2026, 2, 15))
        resp = self.api.patch(f"/api/tasks/{self.t_free.pk}/", {"freelancer": self.freelancer.pk}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.unassigned = Task.objects.create(project=self.project, title="Nobody yet", allocated_hours=Decimal("0"),
                                              start_date=date(2026, 2, 1), due_date=date(2026, 2, 5))

    def tasks(self, url="/api/v1/tasks/", **params):
        resp = self.hd.get(url, params)
        self.assertEqual(resp.status_code, 200, resp.data)
        return resp.data["data"]

    def ids(self, data):
        return {r["task_id"] for r in data["results"]}

    # --- authentication -------------------------------------------------------------------
    def test_helpdesk_key_required_and_aira_key_refused(self):
        for key in (None, "wrong", AIRA_KEY):
            client = APIClient()
            if key:
                client.credentials(HTTP_X_API_KEY=key)
            for url in ("/api/v1/tasks/", "/api/v1/employees/"):
                self.assertIn(client.get(url).status_code, (401, 403), (key, url))

    # --- tasks by email -------------------------------------------------------------------
    def test_tasks_by_email_for_each_kind_of_assignee(self):
        self.assertEqual(self.ids(self.tasks(assignee_email="CARA@example.com")), {self.t_cara.pk})
        self.assertEqual(self.ids(self.tasks(assignee_email="20000001@example.com")), {self.t_bob.pk})
        self.assertEqual(self.ids(self.tasks(assignee_email="fiona@example.com")), {self.t_free.pk})
        self.assertEqual(self.tasks(assignee_email="nobody@example.com")["count"], 0)

    def test_each_task_shows_the_assignee_email(self):
        rows = {r["task_id"]: r for r in self.tasks()["results"]}
        self.assertEqual(rows[self.t_cara.pk]["assignee"]["email"], "cara@example.com")
        self.assertEqual(rows[self.t_bob.pk]["assignee"]["email"], "20000001@example.com")
        self.assertEqual(rows[self.t_free.pk]["assignee"]["email"], "fiona@example.com")
        self.assertIsNone(rows[self.unassigned.pk]["assignee"])

    def test_email_filter_on_one_project_and_with_status(self):
        url = f"/api/v1/projects/{self.project.project_no}/tasks/"
        self.assertEqual(self.ids(self.tasks(url, assignee_email="cara@example.com")), {self.t_cara.pk})
        self.assertEqual(self.tasks(assignee_email="cara@example.com", status="completed")["count"], 0)

    def test_bad_email_is_rejected(self):
        self.assertEqual(self.hd.get("/api/v1/tasks/", {"assignee_email": "not-an-email"}).status_code, 400)

    def test_assignment_update_completion_and_removal_show_up(self):
        email = "cara@example.com"
        self.assertEqual(self.tasks(assignee_email=email)["results"][0]["status"], "in_progress")
        self.t_cara.title = "Build API v2"
        self.t_cara.status = "completed"
        self.t_cara.save()
        row = self.tasks(assignee_email=email)["results"][0]
        self.assertEqual((row["title"], row["status"]), ("Build API v2", "completed"))
        # Reassigned to someone else: no longer in Cara's list, now in Bob's.
        self.t_cara.assigned_hrms_employee = None
        self.t_cara.assigned_to = self.bob
        self.t_cara.save()
        self.assertEqual(self.tasks(assignee_email=email)["count"], 0)
        self.assertIn(self.t_cara.pk, self.ids(self.tasks(assignee_email="20000001@example.com")))
        # Deleted: gone from the list.
        self.t_cara.delete()
        self.assertNotIn(self.t_cara.pk if self.t_cara.pk else -1, self.ids(self.tasks(assignee_email="20000001@example.com")))

    # --- employees ------------------------------------------------------------------------
    def test_employee_lookup_by_email_and_id(self):
        data = self.tasks("/api/v1/employees/", email="Cara@Example.com")
        self.assertEqual(data["count"], 1)
        row = data["results"][0]
        self.assertEqual(set(row), {"employee_id", "full_name", "email", "department", "designation", "is_active", "updated_at"})
        self.assertEqual((row["employee_id"], row["email"], row["is_active"]), ("30000001", "cara@example.com", True))
        self.assertEqual(self.tasks("/api/v1/employees/", employee_id="20000001")["results"][0]["full_name"], "Bob Das")

    def test_inactive_employees_only_on_request_and_paging(self):
        active = self.tasks("/api/v1/employees/")["count"]
        everyone = self.tasks("/api/v1/employees/", include_inactive="true")["count"]
        self.assertEqual(everyone, active + 1)  # "Gone Person" left
        page = self.tasks("/api/v1/employees/", page=1, page_size=1)
        self.assertEqual((page["page_size"], len(page["results"]), page["total_pages"]), (1, 1, active))
        self.assertEqual(self.hd.get("/api/v1/employees/", {"page_size": 101}).status_code, 400)
