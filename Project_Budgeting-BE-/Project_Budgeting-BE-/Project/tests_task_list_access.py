"""Task Management list / board: who sees which tasks.

Root cause of "No tasks yet" for an account admin: the list checked role names only, so a
superuser with no Role rows got Task.objects.none() - while task creation (user_has_any_role)
already treated that superuser as Admin. Both now use the same rule.
"""
import json
from datetime import date
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import Account
from Project.models import Project, Task
from roles.models import Role

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def task_ids(response):
    """Task ids anywhere in the list response (it is grouped by project)."""
    ids = set()

    def walk(node):
        if isinstance(node, dict):
            if "allocated_hours" in node and "id" in node:
                ids.add(node["id"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(json.loads(json.dumps(response.data, default=str)))
    return ids


@override_settings(CACHES=LOCMEM)
class TaskListAccessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.superuser = Account.objects.create_superuser(username="root-tl", email="root-tl@example.com", password="x")
        self.employee = Account.objects.create_user(username="emp-tl", email="emp-tl@example.com", password="x")
        self.employee.roles.add(Role.objects.get_or_create(role_name="Employee")[0])
        self.other = Account.objects.create_user(username="other-tl", email="other-tl@example.com", password="x")
        self.other.roles.add(Role.objects.get_or_create(role_name="Employee")[0])
        self.no_role = Account.objects.create_user(username="norole-tl", email="norole-tl@example.com", password="x")
        project = Project.objects.create(project_name="Task List Test", project_type="internal",
                                         start_date=date(2026, 1, 1), end_date=date(2026, 12, 31))
        self.mine = Task.objects.create(title="Mine", project=project, assigned_to=self.employee,
                                        allocated_hours=Decimal("4"))
        self.theirs = Task.objects.create(title="Theirs", project=project, assigned_to=self.other,
                                          allocated_hours=Decimal("4"))
        self.unassigned = Task.objects.create(title="Unassigned", project=project, allocated_hours=Decimal("2"))
        self.api = APIClient()

    def list_as(self, user, url="/api/tasks/"):
        self.api.force_authenticate(user)
        response = self.api.get(url)
        self.assertEqual(response.status_code, 200, response.data)
        return task_ids(response)

    def test_superuser_without_roles_sees_every_task(self):
        self.assertEqual(self.list_as(self.superuser), {self.mine.id, self.theirs.id, self.unassigned.id})

    def test_employee_sees_only_their_own_tasks(self):
        self.assertEqual(self.list_as(self.employee), {self.mine.id})

    def test_user_with_no_role_still_sees_nothing(self):
        self.assertEqual(self.list_as(self.no_role), set())

    def test_task_board_follows_the_same_rule(self):
        self.assertEqual(self.list_as(self.superuser, "/api/tasks/grouped-by-status/"),
                         {self.mine.id, self.theirs.id, self.unassigned.id})
        self.assertEqual(self.list_as(self.employee, "/api/tasks/grouped-by-status/"), {self.mine.id})
