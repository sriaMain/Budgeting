"""Green ticks in the Freelancer onboarding wizard: a step is completed only after Save & Next
recorded it (and it has no open submission issue) - never because its fields are merely valid."""
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import Account
from freelancer_onboarding import kyc
from freelancer_onboarding.models import Freelancer

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
URL = "/api/freelancer-onboarding/freelancers/"


@override_settings(CACHES=LOCMEM_CACHE)
class FreelancerStepCompletionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = Account.objects.create_superuser(username="fl-admin", email="fl-admin@example.com", password="x")
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    def create(self, **extra):
        resp = self.api.post(URL, {"first_name": "Ravi", "last_name": "Kumar", **extra}, format="json")
        self.assertEqual(resp.status_code, 201, resp.data)
        return resp.data

    def open_steps(self, freelancer_id):
        return {i["step"] for i in kyc.submission_issues(Freelancer.objects.get(pk=freelancer_id))}

    def clean_step(self, freelancer_id):
        """A step with nothing missing - before this fix it was ticked without being saved."""
        free = [s for s in kyc.STEP_KEYS if s not in self.open_steps(freelancer_id)]
        self.assertTrue(free, "expected at least one all-optional step")
        return free[0]

    def test_new_onboarding_has_no_ticks_and_zero_progress(self):
        data = self.create()
        self.assertEqual(data["completed_steps"], [])
        self.assertFalse(any(data["step_completion"].values()))
        # even the steps that already have nothing missing
        self.assertTrue(self.clean_step(data["id"]))

    def test_save_and_next_ticks_only_that_step(self):
        data = self.create()
        step = self.clean_step(data["id"])
        resp = self.api.patch(f"{URL}{data['id']}/", {"completed_onboarding_steps": [step]}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["completed_steps"], [step])
        self.assertEqual([s for s, done in resp.data["step_completion"].items() if done], [step])

    def test_completion_persists_and_merges(self):
        data = self.create()
        free = [s for s in kyc.STEP_KEYS if s not in self.open_steps(data["id"])]
        for step in free:
            self.api.patch(f"{URL}{data['id']}/", {"completed_onboarding_steps": [step]}, format="json")
        # a later ordinary save (Save Draft) doesn't wipe earlier completions
        self.api.patch(f"{URL}{data['id']}/", {"notes": "draft"}, format="json")
        fresh = self.api.get(f"{URL}{data['id']}/").data
        self.assertEqual(fresh["completed_steps"], [s for s in kyc.STEP_KEYS if s in free])
        self.assertEqual(Freelancer.objects.get(pk=data["id"]).completed_onboarding_steps,
                         [s for s in kyc.STEP_KEYS if s in free])

    def test_step_with_open_issue_is_not_ticked(self):
        data = self.create()
        Freelancer.objects.filter(pk=data["id"]).update(completed_onboarding_steps=["basic", "banking"])
        freelancer = Freelancer.objects.get(pk=data["id"])
        issues = [{"step": "banking", "key": "account_number", "message": "Account number is required."}]
        self.assertEqual(kyc.completed_steps(freelancer, issues), ["basic"])
        self.assertEqual(kyc.step_completion(freelancer, issues)["banking"], False)

    def test_unknown_step_rejected(self):
        data = self.create()
        resp = self.api.patch(f"{URL}{data['id']}/", {"completed_onboarding_steps": ["review", "nope"]}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("completed_onboarding_steps", resp.data.get("errors", resp.data))

    def test_submitted_or_approved_onboarding_is_fully_complete(self):
        data = self.create()
        Freelancer.objects.filter(pk=data["id"]).update(status="completed")
        fresh = self.api.get(f"{URL}{data['id']}/").data
        self.assertEqual(fresh["completed_steps"], list(kyc.STEP_KEYS) + ["review"])

    def test_clean_completed_steps_orders_and_dedupes(self):
        self.assertEqual(kyc.clean_completed_steps(["documents", "basic", "basic"], ["address"]),
                         ["basic", "address", "documents"])
        with self.assertRaises(ValueError):
            kyc.clean_completed_steps("basic")
