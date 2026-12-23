"""Task Management > Additional Time Requests: who may list pending requests and approve / reject
them. Pending and Review use the same rule as History (accounts.permissions.user_has_any_role),
so a superuser with no Role rows - who gets the admin screens - is not refused with 403."""
from datetime import date
from decimal import Decimal

from rest_framework.test import APIClient, APITestCase

from accounts.models import Account
from Project.models import Project, Task, TaskExtraHoursRequest
from roles.models import Role

PENDING = "/api/tasks/extra-hours/pending/"
HISTORY = "/api/tasks/extra-hours/history/"


def review_url(request_id):
    return f"/api/tasks/extra-hours/{request_id}/review/"


class ExtraHoursReviewTests(APITestCase):
    def setUp(self):
        self.superuser = Account.objects.create_user(username="root", email="root@example.com", password="x",
                                                     is_superuser=True, is_staff=True)
        self.pm = self._user("pm", "Project Manager")
        self.admin = self._user("admin", "Admin")
        self.manager = self._user("manager", "Manager")
        self.employee = self._user("emp", "Employee")
        self.other_employee = self._user("emp2", "Employee")
        project = Project.objects.create(
            project_name="Hourly Support", project_type="internal", engagement_type="time_and_material",
            start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
        )
        self.task = Task.objects.create(project=project, title="Fix login", allocated_hours=Decimal("4.00"),
                                        assigned_to=self.employee)
        self.req = TaskExtraHoursRequest.objects.create(
            task=self.task, requested_by=self.employee, requested_hours=Decimal("2.00"),
            reason="Bigger than estimated", previous_allocated_hours=Decimal("4.00"),
        )

    @staticmethod
    def _user(username, role_name):
        user = Account.objects.create_user(username=username, email=f"{username}@example.com", password="x")
        user.roles.add(Role.objects.get_or_create(role_name=role_name)[0])
        return user

    def as_user(self, user):
        api = APIClient()
        api.force_authenticate(user)
        return api

    # --- Pending list -----------------------------------------------------------------

    def test_superuser_without_roles_sees_pending(self):
        # The reported bug: the admin got 403 here while History returned 200.
        api = self.as_user(self.superuser)
        resp = api.get(PENDING)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual([r["id"] for r in resp.data], [self.req.pk])
        self.assertEqual(resp.data[0]["task"], "Fix login")
        self.assertEqual(api.get(HISTORY).status_code, 200)

    def test_project_manager_and_admin_see_pending(self):
        for user in (self.pm, self.admin):
            resp = self.as_user(user).get(PENDING)
            self.assertEqual(resp.status_code, 200, user.username)
            self.assertEqual(len(resp.data), 1)

    def test_other_users_are_refused_with_a_reason(self):
        for user in (self.employee, self.manager):
            resp = self.as_user(user).get(PENDING)
            self.assertEqual(resp.status_code, 403, user.username)
            self.assertIn("Admin or Project Manager", resp.data["error"])

    def test_anonymous_is_refused(self):
        self.assertEqual(APIClient().get(PENDING).status_code, 401)

    def test_reviewed_requests_leave_the_pending_list(self):
        self.as_user(self.pm).post(review_url(self.req.pk), {"action": "reject"}, format="json")
        self.assertEqual(self.as_user(self.pm).get(PENDING).data, [])

    # --- History (unchanged rule, checked so both tabs agree) --------------------------

    def test_history_employee_sees_only_own(self):
        TaskExtraHoursRequest.objects.create(
            task=self.task, requested_by=self.other_employee, requested_hours=Decimal("1.00"),
            reason="x", previous_allocated_hours=Decimal("4.00"), status="approved",
        )
        self.req.status = "rejected"
        self.req.save()
        own = self.as_user(self.employee).get(HISTORY).data
        self.assertEqual([r["requested_by"] for r in own], ["emp"])
        self.assertEqual(len(self.as_user(self.superuser).get(HISTORY).data), 2)

    # --- Approve / reject -------------------------------------------------------------

    def test_superuser_approves_and_task_hours_grow(self):
        resp = self.as_user(self.superuser).post(review_url(self.req.pk), {"action": "approve"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["status"], "approved")
        self.task.refresh_from_db()
        self.req.refresh_from_db()
        self.assertEqual(self.task.allocated_hours, Decimal("6.00"))
        self.assertEqual((self.req.status, self.req.reviewed_by), ("approved", self.superuser))

    def test_approving_twice_does_not_add_hours_again(self):
        api = self.as_user(self.pm)
        self.assertEqual(api.post(review_url(self.req.pk), {"action": "approve"}, format="json").status_code, 200)
        resp = api.post(review_url(self.req.pk), {"action": "approve"}, format="json")
        self.assertEqual(resp.status_code, 409)
        self.task.refresh_from_db()
        self.assertEqual(self.task.allocated_hours, Decimal("6.00"))

    def test_reject_leaves_task_hours(self):
        resp = self.as_user(self.admin).post(review_url(self.req.pk), {"action": "reject"}, format="json")
        self.assertEqual((resp.status_code, resp.data["status"]), (200, "rejected"))
        self.task.refresh_from_db()
        self.assertEqual(self.task.allocated_hours, Decimal("4.00"))

    def test_employee_cannot_review(self):
        resp = self.as_user(self.employee).post(review_url(self.req.pk), {"action": "approve"}, format="json")
        self.assertEqual(resp.status_code, 403)
        self.req.refresh_from_db()
        self.task.refresh_from_db()
        self.assertEqual((self.req.status, self.task.allocated_hours), ("pending", Decimal("4.00")))

    def test_unknown_request_is_404(self):
        resp = self.as_user(self.pm).post(review_url(999999), {"action": "approve"}, format="json")
        self.assertEqual(resp.status_code, 404)
