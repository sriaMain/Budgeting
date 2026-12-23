"""Vendor invitation -> self-service registration -> admin approve / reject, with the emails,
invitation status and bell notifications each step produces."""
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Account, Vendor
from core.models import Notification
from vendor_onboarding.models import (
    VendorAccessToken, VendorApprovalHistory, VendorApprovalInstance, VendorChangeRequest, VendorSubmissionVersion,
)
from vendor_onboarding.services import resolve_approval_chain

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
BASE = "/api/vendor-onboarding"


@override_settings(CACHES=LOCMEM_CACHE, CELERY_TASK_ALWAYS_EAGER=True,
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   VENDOR_PORTAL_URL="https://portal.example.test")
class VendorInviteApprovalTests(TestCase):
    def setUp(self):
        cache.clear()
        self.inviter = Account.objects.create_superuser(username="inviter", email="inviter@example.com", password="x")
        self.approver = Account.objects.create_superuser(username="approver", email="approver@example.com", password="x")
        self.plain = Account.objects.create_user(username="plain", email="plain@example.com", password="x")
        self.admin_api = APIClient()
        self.admin_api.force_authenticate(self.inviter)
        self.approver_api = APIClient()
        self.approver_api.force_authenticate(self.approver)
        self.public = APIClient()

    # --- helpers --------------------------------------------------------
    def invite(self, **overrides):
        payload = {"vendor_name": "Asha Rao", "email": "Asha.Rao@Vendor.test",
                   "company_name": "Rao Traders", "message": "Looking forward to working with you.", **overrides}
        with self.captureOnCommitCallbacks(execute=True):
            return self.admin_api.post(f"{BASE}/vendors/invite/", payload, format="json")

    def token_for(self, vendor_id):
        return VendorAccessToken.objects.filter(vendor_id=vendor_id, is_active=True).latest("created_at").token

    def submit_publicly(self, vendor_id):
        with mock.patch("vendor_onboarding.views._submission_blocked", return_value=None), \
                self.captureOnCommitCallbacks(execute=True):
            return self.public.post(f"{BASE}/public/{self.token_for(vendor_id)}/submit/", {}, format="json")

    def invited_and_completed(self):
        resp = self.invite()
        self.assertEqual(resp.status_code, 201, resp.data)
        vendor_id = resp.data["id"]
        sub = self.submit_publicly(vendor_id)
        self.assertEqual(sub.status_code, 200, sub.data)
        return vendor_id

    def invited_and_submitted(self):
        """A vendor submitted for approval before submission started completing onboarding - the
        only way a vendor can still be pending, and what approve / reject / request-changes act on."""
        resp = self.invite()
        self.assertEqual(resp.status_code, 201, resp.data)
        vendor = Vendor.objects.get(pk=resp.data["id"])
        config = resolve_approval_chain(vendor.company_code, vendor.plant, vendor.vendor_type)
        VendorApprovalInstance.objects.create(
            vendor=vendor, resolved_config=config,
            current_level_order=config.levels.order_by("level_order").first().level_order,
        )
        Vendor.objects.filter(pk=vendor.pk).update(status="submitted", submitted_at=timezone.now())
        return vendor.pk

    # --- 1-4: invite ----------------------------------------------------
    def test_invite_creates_vendor_and_emails_secure_link(self):
        resp = self.invite()
        self.assertEqual(resp.status_code, 201, resp.data)
        vendor = Vendor.objects.get(pk=resp.data["id"])
        self.assertEqual(vendor.status, "invited")
        self.assertEqual(vendor.name, "Rao Traders")
        self.assertEqual(vendor.contact_person_name, "Asha Rao")
        self.assertEqual(vendor.email, "asha.rao@vendor.test")
        self.assertEqual(resp.data["email_delivery"], "sent")
        self.assertEqual(resp.data["invitation_status"], "sent")

        invitations = [m for m in mail.outbox if m.subject == "Invitation to Complete Vendor Onboarding – Sria Infotech"]
        self.assertEqual(len(invitations), 1)  # plus the separate notice to the inviting admin
        sent = invitations[0]
        self.assertEqual(sent.subject, "Invitation to Complete Vendor Onboarding – Sria Infotech")
        self.assertEqual(sent.to, ["asha.rao@vendor.test"])
        html = sent.alternatives[0][0]
        token = self.token_for(vendor.pk)
        self.assertIn(f"https://portal.example.test/vendor-onboarding/{token}", html)
        self.assertIn("Looking forward to working with you.", html)
        self.assertIn("Dear Rao Traders,", html)  # the spec greets the vendor by its name
        self.assertNotIn(f"/vendor-onboarding/{vendor.pk}\"", html)  # link is the token, never the id

    def test_invite_validates_required_fields_and_email_format(self):
        for payload, field in (({"vendor_name": "", "email": "a@b.test"}, "vendor_name"),
                               ({"vendor_name": "A", "email": ""}, "email"),
                               ({"vendor_name": "A", "email": "not-an-email"}, "email")):
            with self.subTest(field=field):
                resp = self.admin_api.post(f"{BASE}/vendors/invite/", payload, format="json")
                self.assertEqual(resp.status_code, 400)
                self.assertIn(field, resp.data)
        self.assertFalse(Vendor.objects.exists())
        self.assertEqual(mail.outbox, [])

    def test_duplicate_active_invitation_refused(self):
        self.assertEqual(self.invite().status_code, 201)
        again = self.invite(company_name="Another Co", email="ASHA.RAO@vendor.test")
        self.assertEqual(again.status_code, 400)
        self.assertIn("already in progress", str(again.data["email"]))
        self.assertEqual(Vendor.objects.count(), 1)

    def test_invite_requires_vendor_create_permission(self):
        api = APIClient()
        api.force_authenticate(self.plain)
        resp = api.post(f"{BASE}/vendors/invite/", {"vendor_name": "X", "email": "x@x.test"}, format="json")
        self.assertEqual(resp.status_code, 403)

    def test_email_failure_is_reported_not_hidden(self):
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("smtp down")):
            resp = self.invite()
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["email_delivery"], "failed")
        self.assertEqual(resp.data["invitation_status"], "pending")

    # --- freelancer vendor type retired ---------------------------------
    def test_freelancer_vendor_type_not_offered_or_accepted(self):
        types = [t["value"] for t in self.admin_api.get(f"{BASE}/choices/").data["vendor_types"]]
        self.assertEqual(set(types), {"company", "partnership", "proprietorship", "llp", "government", "non_profit", "other"})
        raised = self.admin_api.post(f"{BASE}/vendors/raise/", {"first_name": "Solo", "vendor_type": "freelancer"},
                                     format="json")
        self.assertEqual(raised.status_code, 400)
        self.assertIn("vendor_type", raised.data)
        legacy = self.admin_api.get("/api/accounts/vendors/choices/")
        self.assertEqual(legacy.status_code, 200)
        self.assertNotIn("freelancer", [t["value"] for t in legacy.data["vendor_types"]])

    def test_existing_freelancer_vendor_keeps_its_type_when_edited(self):
        from vendor_onboarding.serializers import VendorIdentitySerializer

        vendor = Vendor.objects.create(name="Legacy Solo", first_name="Legacy Solo", vendor_type="freelancer")
        keep = VendorIdentitySerializer(vendor, data={"vendor_type": "freelancer", "phone": ""}, partial=True)
        self.assertTrue(keep.is_valid(), keep.errors)
        other = Vendor.objects.create(name="Co", first_name="Co", vendor_type="company")
        switch = VendorIdentitySerializer(other, data={"vendor_type": "freelancer"}, partial=True)
        self.assertFalse(switch.is_valid())
        self.assertIn("vendor_type", switch.errors)

    # --- 5-8: portal submission -----------------------------------------
    def test_public_submission_completes_onboarding_and_notifies_inviter(self):
        vendor_id = self.invite().data["id"]
        token = self.token_for(vendor_id)
        mail.outbox.clear()
        sub = self.submit_publicly(vendor_id)
        self.assertEqual(sub.status_code, 200, sub.data)
        # The confirmation screen gets the completed record.
        self.assertEqual((sub.data["status"], sub.data["status_display"]), ("approved", "Completed"))
        vendor = Vendor.objects.get(pk=vendor_id)
        self.assertEqual(vendor.status, "approved")
        self.assertIsNotNone(vendor.submitted_at)
        self.assertIsNotNone(vendor.approved_at)
        self.assertIsNone(vendor.approved_by)  # nobody approved it
        self.assertFalse(VendorApprovalInstance.objects.filter(vendor=vendor).exists())
        self.assertEqual(VendorSubmissionVersion.objects.filter(vendor=vendor).count(), 1)
        self.assertTrue(VendorApprovalHistory.objects.filter(vendor=vendor, action="submitted", new_status="approved").exists())
        # Onboarding is finished: the link is revoked, so it can't be edited or submitted again.
        self.assertEqual(self.public.get(f"{BASE}/public/{token}/").status_code, 404)
        self.assertEqual(self.public.post(f"{BASE}/public/{token}/submit/", {}, format="json").status_code, 404)
        # In-app notification to the inviting admin, with the spec's wording and a link.
        note = Notification.objects.get(recipient=self.inviter, category="vendor", action="onboarding_completed")
        self.assertEqual(note.title, "Vendor Onboarding Completed")
        self.assertEqual(note.message, "The vendor Rao Traders (asha.rao@vendor.test) has successfully completed and "
                                       "submitted the onboarding form. The vendor submission is available in the "
                                       "Vendor Management section.")
        self.assertEqual(note.link, f"/vendors/{vendor_id}")
        self.assertFalse(Notification.objects.filter(recipient__in=[self.approver, self.plain], action="onboarding_completed").exists())
        # Email to the inviting admin, with a link to the vendor's details; nothing goes to an approval queue.
        completed = [m for m in mail.outbox if m.subject == "Vendor Onboarding Completed – Rao Traders"]
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0].to, ["inviter@example.com"])
        body = completed[0].alternatives[0][0]
        self.assertIn("has successfully completed and submitted the onboarding form", body)
        self.assertIn(f"https://portal.example.test/vendors/{vendor_id}", body)
        self.assertEqual(self.approver_api.get(f"{BASE}/approvals/queue/").data, [])
        # Listed as Completed for the admin, with the submitted details viewable.
        detail = self.admin_api.get(f"{BASE}/vendors/{vendor_id}/")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual((detail.data["workflow_status"], detail.data["workflow_status_display"]), ("approved", "Completed"))

    def test_completion_notifies_vendor_admins_when_no_inviter(self):
        vendor_id = self.invite().data["id"]
        Vendor.objects.filter(pk=vendor_id).update(created_by=None)
        mail.outbox.clear()
        self.assertEqual(self.submit_publicly(vendor_id).status_code, 200)
        for admin in (self.inviter, self.approver):  # both superusers
            self.assertTrue(Notification.objects.filter(recipient=admin, action="onboarding_completed").exists())
        self.assertFalse(Notification.objects.filter(recipient=self.plain).exists())
        completed = [m for m in mail.outbox if m.subject.startswith("Vendor Onboarding Completed")]
        self.assertEqual(sorted(completed[0].to), ["approver@example.com", "inviter@example.com"])

    def test_admin_submission_on_vendors_behalf_also_completes(self):
        vendor_id = self.invite().data["id"]
        with mock.patch("vendor_onboarding.views._submission_blocked", return_value=None), \
                self.captureOnCommitCallbacks(execute=True):
            resp = self.approver_api.post(f"{BASE}/vendors/{vendor_id}/submit/", {}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["status"], "approved")
        self.assertTrue(Notification.objects.filter(recipient=self.inviter, action="onboarding_completed").exists())
        with mock.patch("vendor_onboarding.views._submission_blocked", return_value=None):
            again = self.approver_api.post(f"{BASE}/vendors/{vendor_id}/submit/", {}, format="json")
        self.assertIn(again.status_code, (403, 409))
        self.assertEqual(VendorSubmissionVersion.objects.filter(vendor_id=vendor_id).count(), 1)

    def test_incomplete_submission_is_refused_and_nothing_changes(self):
        vendor_id = self.invite(vendor_name="").data.get("id") or self.invite().data["id"]
        blocked = {"error": "x"}
        from rest_framework.response import Response
        with mock.patch("vendor_onboarding.views._submission_blocked", return_value=Response(blocked, status=400)):
            resp = self.public.post(f"{BASE}/public/{self.token_for(vendor_id)}/submit/", {}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Vendor.objects.get(pk=vendor_id).status, "invited")
        self.assertFalse(Notification.objects.filter(action="onboarding_completed").exists())

    def test_first_open_notifies_inviter_once(self):
        vendor_id = self.invite().data["id"]
        token = self.token_for(vendor_id)
        with self.captureOnCommitCallbacks(execute=True):
            self.public.get(f"{BASE}/public/{token}/")
        with self.captureOnCommitCallbacks(execute=True):
            self.public.get(f"{BASE}/public/{token}/")
        self.assertEqual(Notification.objects.filter(recipient=self.inviter, action="invitation_opened").count(), 1)

    # --- 9-13: approve --------------------------------------------------
    def test_approve_records_admin_emails_vendor_and_moves_to_approved(self):
        vendor_id = self.invited_and_submitted()
        token = self.token_for(vendor_id)
        mail.outbox.clear()
        with mock.patch("vendor_onboarding.views.vendor_requirement_issues", return_value=[]), \
                self.captureOnCommitCallbacks(execute=True):
            resp = self.approver_api.post(f"{BASE}/vendors/{vendor_id}/approve/", {"comments": "ok"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        vendor = Vendor.objects.get(pk=vendor_id)
        self.assertEqual(vendor.status, "approved")
        self.assertEqual(vendor.approved_by, self.approver)
        self.assertIsNotNone(vendor.approved_at)
        self.assertEqual(resp.data["approved_by_name"], "approver")
        self.assertEqual(resp.data["invitation_status"], "approved")
        approved_mail = [m for m in mail.outbox if m.subject == "Your Vendor Registration Has Been Approved – Sria Infotech"]
        self.assertEqual(len(approved_mail), 1)
        self.assertIn("asha.rao@vendor.test", approved_mail[0].to)
        self.assertTrue(Notification.objects.filter(recipient=self.inviter, action="approved").exists())
        # the link can't be reused
        self.assertEqual(self.public.get(f"{BASE}/public/{token}/").status_code, 404)
        approved = self.approver_api.get(f"{BASE}/approvals/queue/?status=approved")
        self.assertEqual([v["id"] for v in approved.data], [vendor_id])
        self.assertEqual(self.approver_api.get(f"{BASE}/approvals/queue/").data, [])

    def test_approve_blocked_while_requirements_missing(self):
        # KYC / bank verification no longer gate approval; an open change request still does.
        vendor_id = self.invited_and_submitted()
        VendorChangeRequest.objects.create(
            vendor_id=vendor_id, section="documents", required_changes="Upload the signed agreement",
            requested_by=self.approver,
        )
        resp = self.approver_api.post(f"{BASE}/vendors/{vendor_id}/approve/", {}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Vendor.objects.get(pk=vendor_id).status, "submitted")

    # --- 14-18: reject --------------------------------------------------
    def test_reject_requires_reason(self):
        vendor_id = self.invited_and_submitted()
        resp = self.approver_api.post(f"{BASE}/vendors/{vendor_id}/reject/", {"reason": "   "}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("reason", resp.data)
        self.assertEqual(Vendor.objects.get(pk=vendor_id).status, "submitted")

    def test_reject_records_reason_emails_vendor_and_notifies_inviter(self):
        vendor_id = self.invited_and_submitted()
        token = self.token_for(vendor_id)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.approver_api.post(f"{BASE}/vendors/{vendor_id}/reject/",
                                          {"reason": "GST certificate is invalid."}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        vendor = Vendor.objects.get(pk=vendor_id)
        self.assertEqual(vendor.status, "rejected")
        self.assertEqual(vendor.rejected_by, self.approver)
        self.assertEqual(vendor.rejection_reason, "GST certificate is invalid.")
        self.assertIsNotNone(vendor.rejected_at)
        self.assertTrue(VendorApprovalHistory.objects.filter(vendor=vendor, action="rejected",
                                                             comments="GST certificate is invalid.").exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("GST certificate is invalid.", mail.outbox[0].alternatives[0][0])
        self.assertIn("asha.rao@vendor.test", mail.outbox[0].to)
        self.assertTrue(Notification.objects.filter(recipient=self.inviter, action="rejected").exists())
        self.assertEqual(self.public.get(f"{BASE}/public/{token}/").status_code, 404)
        rejected = self.approver_api.get(f"{BASE}/approvals/queue/?status=rejected")
        self.assertEqual([v["id"] for v in rejected.data], [vendor_id])
        self.assertEqual(rejected.data[0]["rejection_reason"], "GST certificate is invalid.")

    def test_reject_only_by_an_approver_and_only_when_pending(self):
        vendor_id = self.invited_and_submitted()
        api = APIClient()
        api.force_authenticate(self.plain)
        self.assertEqual(api.post(f"{BASE}/vendors/{vendor_id}/reject/", {"reason": "x"}, format="json").status_code, 403)
        draft_id = self.invite(email="other@vendor.test", company_name="Other Co").data["id"]
        resp = self.approver_api.post(f"{BASE}/vendors/{draft_id}/reject/", {"reason": "x"}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_resend_after_rejection_reopens_and_allows_resubmission(self):
        vendor_id = self.invited_and_submitted()
        with self.captureOnCommitCallbacks(execute=True):
            self.approver_api.post(f"{BASE}/vendors/{vendor_id}/reject/", {"reason": "Fix bank"}, format="json")
        # past the resend cooldown
        Vendor.objects.get(pk=vendor_id).email_logs.update(created_at=timezone.now() - timedelta(minutes=5))
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):
            resend = self.admin_api.post(f"{BASE}/vendors/{vendor_id}/resend-invite/", {}, format="json")
        self.assertEqual(resend.status_code, 200, resend.data)
        self.assertEqual(resend.data["email_status"], "sent")
        vendor = Vendor.objects.get(pk=vendor_id)
        self.assertEqual(vendor.status, "invited")
        self.assertEqual(mail.outbox[0].subject, "Invitation to Complete Vendor Onboarding – Sria Infotech")
        again = self.submit_publicly(vendor_id)
        self.assertEqual(again.status_code, 200, again.data)
        vendor.refresh_from_db()
        # Resubmission completes onboarding too, and closes the old approval run.
        self.assertEqual(vendor.status, "approved")
        self.assertIsNotNone(vendor.approval_instance.completed_at)
        self.assertEqual(self.approver_api.get(f"{BASE}/approvals/queue/").data, [])

    def test_resend_blocked_while_awaiting_approval(self):
        vendor_id = self.invited_and_submitted()
        resp = self.admin_api.post(f"{BASE}/vendors/{vendor_id}/resend-invite/", {}, format="json")
        self.assertEqual(resp.status_code, 400)

    # --- status / expiry ------------------------------------------------
    def test_expired_link_reports_expired(self):
        vendor_id = self.invite().data["id"]
        token = self.token_for(vendor_id)
        VendorAccessToken.objects.filter(token=token).update(expires_at=timezone.now() - timedelta(minutes=1))
        resp = self.public.get(f"{BASE}/public/{token}/")
        self.assertEqual(resp.status_code, 404)
        self.assertIn("expired", str(resp.data).lower())
        detail = self.admin_api.get(f"{BASE}/vendors/{vendor_id}/")
        self.assertEqual(detail.data["invitation_status"], "expired")

    def test_fresh_invite_has_no_ticked_steps(self):
        vendor_id = self.invite().data["id"]
        portal = self.public.get(f"{BASE}/public/{self.token_for(vendor_id)}/").data
        statuses = portal["onboarding"]["step_statuses"]
        self.assertEqual([s for s, v in statuses.items() if v == "completed"], [])
        self.assertEqual(portal["onboarding"]["completed_steps"], 0)
        self.assertEqual(portal["email"], "asha.rao@vendor.test")
        self.assertEqual(portal["contact_person_name"], "Asha Rao")

    def test_tick_only_after_save_and_next_not_save_draft(self):
        vendor_id = self.invite().data["id"]
        url = f"{BASE}/public/{self.token_for(vendor_id)}/sections/"
        # Save Draft: data saved, step valid - still no tick.
        draft = self.public.patch(url, {"identity": {"contact_person_name": "Asha R."}, "last_saved_step": 1}, format="json")
        self.assertEqual(draft.status_code, 200, draft.data)
        self.assertNotEqual(draft.data["onboarding"]["step_statuses"]["basic"], "completed")
        self.assertEqual(draft.data["onboarding"]["completed_steps"], 0)
        # Save & Next on step 1.
        nxt = self.public.patch(url, {"completed_step": "basic", "last_saved_step": 2}, format="json")
        self.assertEqual(nxt.status_code, 200, nxt.data)
        statuses = nxt.data["onboarding"]["step_statuses"]
        self.assertEqual([s for s, v in statuses.items() if v == "completed"], ["basic"])
        # Moving on without saving step 2 leaves it unticked; the record keeps step 1 after a reload.
        again = self.public.get(f"{BASE}/public/{self.token_for(vendor_id)}/").data
        self.assertEqual(again["onboarding"]["step_statuses"]["basic"], "completed")
        self.assertNotEqual(again["onboarding"]["step_statuses"]["kyc"], "completed")

    def test_unknown_completed_step_rejected(self):
        vendor_id = self.invite().data["id"]
        resp = self.public.patch(f"{BASE}/public/{self.token_for(vendor_id)}/sections/",
                                 {"completed_step": "approved"}, format="json")
        self.assertEqual(resp.status_code, 400)
