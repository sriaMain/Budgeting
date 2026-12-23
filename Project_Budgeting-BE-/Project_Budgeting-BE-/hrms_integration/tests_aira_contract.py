"""AIRA HRMS integration rules from AIRA's reply (PROJECT_BUDGETING_INTEGRATION.md):

- employees are read with include_inactive=true; a leaver comes back as is_active: false + exit_date,
  is never deleted here, loses access, gets no new assignments, and their open assignments are sent
  as completed / removed;
- an employee-ID change keeps the person and resends their full list under the new ID;
- every assignment / project change pushes the employee's complete current list;
- GET /api/v1/project-assignments/ and /resource-assignments/: API key, pagination, status=all.

All data here is synthetic (@example.com); nothing touches a real AIRA server.
"""
import json
from datetime import date
from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from hrms_integration import client
from hrms_integration.models import HrmsEmployee
from hrms_integration.services import sync_employees
from hrms_integration.tasks import push_account, render_push, send_push
from Project.models import Project, ResourceAssignment
from Project.serializers import ResourceAssignmentSerializer

Account = get_user_model()
WEBHOOK = "http://aira.test/api/external/project-assignments/"
PUSH_KEY = "test-push-key-not-real"
INBOUND_KEY = "test-inbound-key-not-real"


def person(eid, name, email, **extra):
    return {"employee_id": eid, "full_name": name, "email": email, "designation": "Engineer", **extra}


def reply(code, body):
    response = requests.Response()
    response.status_code = code
    response._content = body.encode()
    return response


class Base(TestCase):
    def setUp(self):
        self.account = Account.objects.create_user(username="asha", email="asha@example.com", password="x")
        self.employee = HrmsEmployee.objects.create(
            employee_id="EMP90001", full_name="Asha Test", email="asha@example.com", account=self.account,
        )
        self.project = Project.objects.create(
            project_name="Sync Test", project_type="internal", engagement_type="time_and_material", start_date=date(2026, 1, 1), end_date=date(2027, 12, 31),
        )

    def assign(self, start, end, status='active', **extra):
        return ResourceAssignment.objects.create(
            project=self.project, resource_type='employee', resource_id=self.account.pk,
            start_date=start, end_date=end, status=status, cost_rate=100, working_hours=10, **extra,
        )

    def sync(self, records):
        with mock.patch("hrms_integration.services.fetch_active_employees", return_value=records):
            run = sync_employees(triggered_by=None)
        self.assertEqual(run.status, "success", run.error_message)
        return run


class EmployeeFetchTests(TestCase):
    @override_settings(HRMS_EMPLOYEES_API_URL="http://aira.test/api/external/employees/", HRMS_API_KEY="k")
    def test_list_is_read_with_include_inactive_and_every_page(self):
        pages = [
            {"status": "success", "data": {"count": 2, "total_pages": 2, "results": [person("E1", "A", "a@example.com")]}},
            {"status": "success", "data": {"count": 2, "total_pages": 2,
                                           "results": [person("E2", "B", "b@example.com", is_active=False)]}},
        ]
        calls = []

        def fake_get(url, params, timeout):
            calls.append(params)
            return mock.Mock(status_code=200, json=lambda: pages[params['page'] - 1])

        with mock.patch("hrms_integration.client.requests.Session") as session_cls:
            session_cls.return_value.__enter__.return_value.get.side_effect = fake_get
            employees = client.fetch_active_employees()
        self.assertEqual([e["employee_id"] for e in employees], ["E1", "E2"])
        self.assertEqual([c["page"] for c in calls], [1, 2])
        self.assertTrue(all(c["include_inactive"] == "true" for c in calls))


class EmployeeSyncTests(Base):
    def test_new_employee_gets_a_record_and_a_resource_account(self):
        run = self.sync([person("EMP90001", "Asha Test", "asha@example.com"),
                         person("EMP90002", "Ravi Test", "ravi@example.com")])
        self.assertEqual(run.created_count, 1)
        new = HrmsEmployee.objects.get(employee_id="EMP90002")
        self.assertTrue(new.is_active_in_hrms)
        self.assertEqual(new.account.email, "ravi@example.com")
        self.assertFalse(new.account.is_active)  # resource record only, no login

    def test_employee_id_change_resends_the_full_list_under_the_new_id(self):
        self.assign(date(2026, 1, 1), date(2027, 6, 30))
        with mock.patch("hrms_integration.signals.queue_push") as queue_push:
            self.sync([person("EMP99001", "Asha Test", "asha@example.com")])
        self.employee.refresh_from_db()
        self.assertEqual((self.employee.employee_id, self.employee.account_id), ("EMP99001", self.account.pk))
        queue_push.assert_called_once_with([self.account.pk])
        self.assertEqual(json.loads(render_push(self.employee))["employee_id"], "EMP99001")


class LeaverTests(Base):
    def leave(self, exit_date="2026-12-15"):
        return self.sync([person("EMP90001", "Asha Test", "asha@example.com", is_active=False, exit_date=exit_date),
                          person("EMP90009", "Other Test", "other@example.com")])

    def test_leaver_is_kept_revoked_and_marked_with_exit_date(self):
        self.employee.is_eligible = True
        self.employee.save()
        self.account.is_active = True
        self.account.save()
        run = self.leave()
        self.employee.refresh_from_db()
        self.account.refresh_from_db()
        self.assertTrue(HrmsEmployee.objects.filter(pk=self.employee.pk).exists())  # never deleted
        self.assertFalse(self.employee.is_active_in_hrms)
        self.assertEqual(self.employee.exit_date, date(2026, 12, 15))
        self.assertFalse(self.employee.is_eligible)
        self.assertFalse(self.account.is_active)
        self.assertEqual((run.removed_count, run.access_revoked_count), (1, 1))

    def test_open_assignments_are_closed_completed_or_removed(self):
        started = self.assign(date(2026, 6, 1), date(2027, 6, 30))
        on_hold = self.assign(date(2026, 2, 1), date(2026, 5, 31), status='on_hold')
        future = self.assign(date(2027, 1, 1), date(2027, 3, 31))
        done = self.assign(date(2026, 1, 1), date(2026, 1, 31), status='completed')
        self.leave()
        for a in (started, on_hold, future, done):
            a.refresh_from_db()
        self.assertEqual((started.status, started.end_date), ('completed', date(2026, 12, 15)))
        self.assertEqual((on_hold.status, on_hold.end_date), ('completed', date(2026, 5, 31)))
        self.assertEqual(future.status, 'removed')
        self.assertEqual((done.status, done.end_date), ('completed', date(2026, 1, 31)))
        # Running the sync again changes nothing.
        before = list(ResourceAssignment.objects.order_by('pk').values_list('status', 'end_date', 'updated_at'))
        self.leave()
        self.assertEqual(before, list(ResourceAssignment.objects.order_by('pk').values_list('status', 'end_date', 'updated_at')))

    def test_no_new_assignment_for_a_leaver(self):
        self.leave()
        serializer = ResourceAssignmentSerializer(data={
            "resource_type": "employee", "resource_id": self.account.pk,
            "start_date": "2027-01-01", "end_date": "2027-02-01", "cost_rate": "100", "working_hours": "10",
        }, context={"project": self.project})
        self.assertFalse(serializer.is_valid())
        self.assertIn("resource_id", serializer.errors)

    @override_settings(AIRA_WEBHOOK_URL=WEBHOOK, AIRA_PUSH_API_KEY=PUSH_KEY)
    def test_leaver_final_list_is_pushed_but_someone_unknown_to_aira_is_not(self):
        self.assign(date(2026, 6, 1), date(2027, 6, 30))
        with mock.patch("hrms_integration.tasks.queue_employee_push"):
            self.leave()
        with mock.patch("hrms_integration.tasks.requests.post",
                        return_value=reply(200, '{"status": "success"}')) as post:
            self.assertEqual(push_account(self.account.pk).outcome, 'sent')
        body = json.loads(post.call_args.kwargs["data"])
        self.assertEqual([p["assignment_status"] for p in body["projects"]], ["completed"])

        # Absent from AIRA's list altogether (no exit_date): AIRA would reject it.
        HrmsEmployee.objects.filter(pk=self.employee.pk).update(exit_date=None)
        with mock.patch("hrms_integration.tasks.requests.post") as post:
            self.assertEqual(push_account(self.account.pk).outcome, 'skipped')
        post.assert_not_called()

    def test_detail_refresh_of_a_leaver_closes_assignments_too(self):
        from hrms_integration.services import refresh_employee
        a = self.assign(date(2026, 6, 1), date(2027, 6, 30))
        with mock.patch("hrms_integration.services.fetch_employee", return_value=person(
                "EMP90001", "Asha Test", "asha@example.com", is_active=False, exit_date="2026-12-15")):
            refresh_employee(self.employee)
        a.refresh_from_db()
        self.assertEqual((a.status, a.end_date), ('completed', date(2026, 12, 15)))


@override_settings(AIRA_WEBHOOK_URL=WEBHOOK, AIRA_PUSH_API_KEY=PUSH_KEY)
class PushOnChangeTests(Base):
    """Every change to what AIRA shows queues one push of the employee's complete list."""

    def queued(self, change):
        with mock.patch("hrms_integration.tasks.queue_employee_push") as queue, \
                self.captureOnCommitCallbacks(execute=True):
            change()
        return {i for call in queue.call_args_list for i in call.args[0]}

    def test_assignment_created(self):
        self.assertEqual(self.queued(lambda: self.assign(date(2026, 1, 1), date(2027, 6, 30))), {self.account.pk})

    def test_assignment_updated_and_allocation_changed(self):
        a = self.assign(date(2026, 1, 1), date(2027, 6, 30))

        def change():
            a.allocation_percent = 50
            a.role = "Developer"
            a.save()
        self.assertEqual(self.queued(change), {self.account.pk})

    def test_project_status_changed(self):
        self.assign(date(2026, 1, 1), date(2027, 6, 30))

        def change():
            self.project.status = "on_hold"
            self.project.save()
        self.assertEqual(self.queued(change), {self.account.pk})

    def test_assignment_completed_and_removed(self):
        a = self.assign(date(2026, 1, 1), date(2027, 6, 30))
        for status in ('completed', 'removed'):
            def change(status=status):
                a.status = status
                a.save()
            self.assertEqual(self.queued(change), {self.account.pk})

    def test_assignment_deleted(self):
        a = self.assign(date(2026, 1, 1), date(2027, 6, 30))
        self.assertEqual(self.queued(a.delete), {self.account.pk})

    def test_push_is_the_complete_list_including_removed(self):
        keep = self.assign(date(2026, 1, 1), date(2027, 6, 30))
        gone = self.assign(date(2025, 1, 1), date(2025, 6, 30), status='removed')
        body = json.loads(render_push(self.employee))
        self.assertEqual(body["event"], "employee.projects_changed")
        self.assertEqual({p["assignment_id"] for p in body["projects"]}, {keep.pk, gone.pk})
        row = body["projects"][0]
        for field in ("project_name", "project_status", "project_start_date", "project_end_date",
                      "assignment_start_date", "assignment_end_date", "assignment_status", "milestone_name",
                      "role", "allocation_percent"):
            self.assertIn(field, row)

    def test_role_and_allocation_use_airas_field_names(self):
        self.assign(date(2026, 1, 1), date(2027, 6, 30), role="Backend Developer", allocation_percent=50)
        row = json.loads(render_push(self.employee))["projects"][0]
        self.assertEqual((row["role"], row["allocation_percent"]), ("Backend Developer", 50))
        self.assertEqual(row["project_id"], self.project.project_no)  # integer project number, unchanged
        self.assertEqual(row["project_code"], f"PRJ-{self.project.project_no:03d}")

    def test_retry_after_a_failed_push_sends_the_same_assignments_once(self):
        self.assign(date(2026, 1, 1), date(2027, 6, 30))
        with mock.patch("hrms_integration.tasks.requests.post", side_effect=requests.ConnectionError):
            first = send_push(self.employee)
        with mock.patch("hrms_integration.tasks.requests.post",
                        return_value=reply(200, '{"status": "success"}')) as post:
            second = send_push(self.employee)
        self.assertEqual((first.outcome, second.outcome), ('retry', 'sent'))
        ids_first = [p["assignment_id"] for p in json.loads(first.payload)["projects"]]
        ids_second = [p["assignment_id"] for p in json.loads(post.call_args.kwargs["data"])["projects"]]
        self.assertEqual(ids_first, ids_second)
        self.assertEqual(len(ids_second), len(set(ids_second)))  # no duplicates
        self.assertEqual(post.call_args.kwargs["headers"]["X-API-Key"], PUSH_KEY)
        self.assertNotIn("Authorization", post.call_args.kwargs["headers"])  # no Bearer


@override_settings(AIRA_INBOUND_API_KEYS=[INBOUND_KEY])
class InboundApiTests(Base):
    def setUp(self):
        super().setUp()
        self.api = APIClient()
        self.rows = [self.assign(date(2026, m, 1), date(2026, m, 20)) for m in (1, 2, 3)]
        self.rows.append(self.assign(date(2025, 1, 1), date(2025, 1, 20), status='removed'))

    def get(self, url, key=INBOUND_KEY, **params):
        headers = {"HTTP_X_API_KEY": key} if key else {}
        return self.api.get(url, params, **headers)

    def test_api_key_required(self):
        for key in (None, "wrong-key"):
            for url in ("/api/v1/project-assignments/", "/api/v1/resource-assignments/"):
                self.assertIn(self.get(url, key=key, employee_id="EMP90001").status_code, (401, 403))
        self.assertEqual(self.get("/api/v1/project-assignments/", employee_id="EMP90001").status_code, 200)

    def test_pagination_and_status_all(self):
        resp = self.get("/api/v1/project-assignments/", employee_id="EMP90001", page=2, page_size=2)
        data = resp.data["data"]
        self.assertEqual((resp.data["status"], data["count"], data["page"], data["total_pages"], len(data["results"])),
                         ("success", 3, 2, 2, 1))  # removed one hidden by default
        self.assertEqual(self.get("/api/v1/project-assignments/", employee_id="EMP90001", status="all").data["data"]["count"], 4)
        self.assertEqual(self.get("/api/v1/project-assignments/", employee_id="EMP90001", page_size=101).status_code, 400)

    def test_employee_filter(self):
        self.assertEqual(self.get("/api/v1/project-assignments/", employee_id="NOPE").status_code, 404)
        self.assertEqual(self.get("/api/v1/project-assignments/").status_code, 400)
        data = self.get("/api/v1/resource-assignments/", resource_type="employee", status="all").data["data"]
        self.assertEqual(data["count"], 4)
        self.assertEqual({r["resource_code"] for r in data["results"]}, {"EMP90001"})

    def test_leaver_history_stays_readable(self):
        self.sync([person("EMP90001", "Asha Test", "asha@example.com", is_active=False, exit_date="2026-12-15"),
                   person("EMP90009", "Other Test", "other@example.com")])
        data = self.get("/api/v1/project-assignments/", employee_id="EMP90001", status="all").data["data"]
        self.assertEqual(data["count"], 4)


class ProjectCodeTests(TestCase):
    def make(self, name):
        return Project.objects.create(project_name=name, project_type="internal",
                                      start_date=date(2026, 1, 1), end_date=date(2026, 12, 31))

    def test_code_is_generated_once_and_stays_stable(self):
        project = self.make("Code Test")
        self.assertEqual(project.project_code, f"PRJ-{project.project_no:03d}")
        project.refresh_from_db()
        code = project.project_code
        project.project_name = "Code Test Renamed"
        project.status = "on_hold"
        project.save()
        project.refresh_from_db()
        self.assertEqual(project.project_code, code)
        self.assertNotEqual(self.make("Code Test 2").project_code, code)  # unique

    def test_code_cannot_be_set_through_the_api(self):
        from Project.serializers import ProjectCreateSerializer, ProjectListSerializer
        project = self.make("Code API Test")
        self.assertTrue(ProjectCreateSerializer().fields["project_code"].read_only)
        self.assertEqual(ProjectListSerializer(project).data["project_code"], project.project_code)
