"""Vendor onboarding workflow emails and statuses: the approve / reject / request-changes responses
say what really happened to the vendor's email, a failed approval email never undoes the
approval and can be resent, the email history, the seven workflow statuses, and duplicate
submissions or approvals."""
import smtplib
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Account, Vendor
from vendor_onboarding.models import VendorAccessToken, VendorApprovalHistory, VendorEmailLog
from vendor_onboarding.services import VendorAlreadySubmitted, complete_vendor_onboarding
from vendor_onboarding import tests_invite_approval as base  # module import: don't re-collect its tests

BASE, LOCMEM_CACHE = base.BASE, base.LOCMEM_CACHE

APPROVED_SUBJECT = "Your Vendor Registration Has Been Approved – Sria Infotech"
AUTH_ERROR = smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted.")


def run_on_commit_now(func, *args, **kwargs):
    """Outside tests these views run without a wrapping transaction, so on_commit callbacks run at
    once and the response can report the email's real outcome. Tests wrap every request in a
    transaction; this restores the real ordering."""
    func()


def failing_send(*args, **kwargs):
    raise AUTH_ERROR


@override_settings(CACHES=LOCMEM_CACHE, CELERY_TASK_ALWAYS_EAGER=True,
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   VENDOR_PORTAL_URL="https://portal.example.test")
class VendorWorkflowEmailTests(TestCase):
    setUp = base.VendorInviteApprovalTests.setUp
    invite = base.VendorInviteApprovalTests.invite
    token_for = base.VendorInviteApprovalTests.token_for
    submit_publicly = base.VendorInviteApprovalTests.submit_publicly
    invited_and_submitted = base.VendorInviteApprovalTests.invited_and_submitted
    invited_and_completed = base.VendorInviteApprovalTests.invited_and_completed

    def approve(self, vendor_id, api=None, send_fails=False):
        from contextlib import ExitStack
        with ExitStack() as stack:
            stack.enter_context(mock.patch("vendor_onboarding.views.vendor_requirement_issues", return_value=[]))
            stack.enter_context(mock.patch("vendor_onboarding.views.transaction.on_commit", run_on_commit_now))
            if send_fails:
                stack.enter_context(mock.patch("django.core.mail.EmailMultiAlternatives.send", failing_send))
            return (api or self.approver_api).post(f"{BASE}/vendors/{vendor_id}/approve/", {"comments": "ok"}, format="json")

    # --- approval email ----------------------------------------------------------
    def test_approval_reports_the_sent_email_with_the_spec_subject_and_body(self):
        vendor_id = self.invited_and_submitted()
        mail.outbox.clear()
        resp = self.approve(vendor_id)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["notification_email"]["status"], "sent")
        vendor = Vendor.objects.get(pk=vendor_id)
        self.assertEqual((vendor.status, vendor.approved_by), ("approved", self.approver))
        self.assertIsNotNone(vendor.approved_at)
        self.assertTrue(VendorApprovalHistory.objects.filter(vendor=vendor, action="approved", actor=self.approver).exists())
        message = next(m for m in mail.outbox if m.subject == APPROVED_SUBJECT)
        self.assertIn("asha.rao@vendor.test", message.to)
        html = message.alternatives[0][0]
        for text in ("Dear Rao Traders,", "Congratulations!",
                     "Your vendor registration with Sria Infotech has been successfully reviewed and approved.",
                     "Your vendor onboarding process is now complete.",
                     "Thank you for registering with Sria Infotech. We look forward to working with you.",
                     "Sria Infotech Team"):
            self.assertIn(text, html)
        self.assertEqual(resp.data["approval_email"]["status"], "sent")
        self.assertEqual((resp.data["workflow_status"], resp.data["workflow_status_display"]), ("approved", "Completed"))

    def test_failed_approval_email_keeps_the_approval_and_can_be_resent(self):
        vendor_id = self.invited_and_submitted()
        mail.outbox.clear()
        resp = self.approve(vendor_id, send_fails=True)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(Vendor.objects.get(pk=vendor_id).status, "approved")  # not rolled back
        outcome = resp.data["notification_email"]
        self.assertEqual(outcome["status"], "failed")
        self.assertIn("app password", outcome["error"])
        self.assertEqual(resp.data["approval_email"]["status"], "failed")
        log = VendorEmailLog.objects.get(vendor_id=vendor_id, template="vendor_fully_approved.html", recipient="asha.rao@vendor.test")
        self.assertEqual(log.status, "failed")

        # Resend: vendor only, and only once a minute.
        VendorEmailLog.objects.filter(pk=log.pk).update(created_at=timezone.now() - timedelta(minutes=2))
        resend = self.approver_api.post(f"{BASE}/vendors/{vendor_id}/resend-approval-email/")
        self.assertEqual(resend.status_code, 200, resend.data)
        self.assertEqual(resend.data["notification_email"]["status"], "sent")
        self.assertEqual(resend.data["message"], "Approval email sent.")
        resent = [m for m in mail.outbox if m.subject == APPROVED_SUBJECT]
        self.assertEqual([m.to for m in resent], [["asha.rao@vendor.test"]])
        again = self.approver_api.post(f"{BASE}/vendors/{vendor_id}/resend-approval-email/")
        self.assertEqual(again.status_code, 429)

    def test_resend_approval_email_that_fails_is_reported_as_failed(self):
        vendor_id = self.invited_and_submitted()
        self.approve(vendor_id)
        VendorEmailLog.objects.update(created_at=timezone.now() - timedelta(minutes=2))
        with mock.patch("django.core.mail.EmailMultiAlternatives.send", failing_send):
            resend = self.approver_api.post(f"{BASE}/vendors/{vendor_id}/resend-approval-email/")
        self.assertEqual(resend.status_code, 502)
        self.assertEqual(resend.data["notification_email"]["status"], "failed")
        self.assertEqual(resend.data["message"], "The approval email could not be sent. Please retry sending the email.")

    def test_resend_approval_email_rules(self):
        vendor_id = self.invited_and_submitted()
        resp = self.approver_api.post(f"{BASE}/vendors/{vendor_id}/resend-approval-email/")
        self.assertEqual(resp.status_code, 400)  # not approved yet
        plain = APIClient()
        plain.force_authenticate(self.plain)
        self.assertEqual(plain.post(f"{BASE}/vendors/{vendor_id}/resend-approval-email/").status_code, 403)
        self.assertEqual(self.public.post(f"{BASE}/vendors/{vendor_id}/resend-approval-email/").status_code, 401)

    # --- duplicate / unauthorized decisions ----------------------------------------
    def test_second_approval_is_refused_cleanly(self):
        vendor_id = self.invited_and_submitted()
        self.assertEqual(self.approve(vendor_id).status_code, 200)
        again = self.approve(vendor_id)
        self.assertEqual(again.status_code, 400)
        self.assertEqual(again.data["code"], "not_pending")
        self.assertEqual(VendorApprovalHistory.objects.filter(vendor_id=vendor_id, action="approved").count(), 1)

    def test_unauthorized_users_cannot_approve(self):
        vendor_id = self.invited_and_submitted()
        plain = APIClient()
        plain.force_authenticate(self.plain)
        self.assertEqual(self.approve(vendor_id, api=plain).status_code, 403)
        self.assertEqual(self.approve(vendor_id, api=self.public).status_code, 401)
        self.assertEqual(Vendor.objects.get(pk=vendor_id).status, "submitted")

    def test_duplicate_submission_is_refused(self):
        vendor_id = self.invite().data["id"]
        token = self.token_for(vendor_id)
        self.assertEqual(self.submit_publicly(vendor_id).status_code, 200)
        resp = self.public.post(f"{BASE}/public/{token}/submit/", {}, format="json")
        self.assertIn(resp.status_code, (400, 403, 404, 409))
        # Two submissions racing: the second finds the locked row already completed.
        vendor = Vendor.objects.get(pk=vendor_id)
        vendor.status = "draft"  # what the second request read before the first committed
        with self.assertRaises(VendorAlreadySubmitted):
            complete_vendor_onboarding(vendor)
        self.assertEqual(Vendor.objects.get(pk=vendor_id).versions.count(), 1)  # one submission recorded

    # --- reject / request changes ------------------------------------------------------
    def test_rejection_reports_its_email(self):
        vendor_id = self.invited_and_submitted()
        mail.outbox.clear()
        with mock.patch("vendor_onboarding.views.transaction.on_commit", run_on_commit_now):
            resp = self.approver_api.post(f"{BASE}/vendors/{vendor_id}/reject/", {"reason": "GST certificate missing"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["notification_email"]["status"], "sent")
        self.assertEqual(resp.data["workflow_status"], "rejected")
        vendor = Vendor.objects.get(pk=vendor_id)
        self.assertEqual((vendor.rejection_reason, vendor.rejected_by), ("GST certificate missing", self.approver))
        self.assertTrue(any("GST certificate missing" in m.alternatives[0][0] for m in mail.outbox))

    def test_request_changes_reopens_the_link_and_resubmission_completes_onboarding(self):
        vendor_id = self.invited_and_submitted()
        token = self.token_for(vendor_id)
        with mock.patch("vendor_onboarding.views.transaction.on_commit", run_on_commit_now):
            resp = self.approver_api.post(f"{BASE}/vendors/{vendor_id}/request-changes/", {
                "section": "bank_details", "required_changes": "Upload a cancelled cheque.",
            }, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["notification_email"]["status"], "sent")
        self.assertEqual((resp.data["workflow_status"], resp.data["workflow_status_display"]), ("action_required", "Action Required"))
        # The same link opens the form again, and the vendor resubmits.
        self.assertEqual(self.public.get(f"{BASE}/public/{token}/").status_code, 200)
        sub = self.submit_publicly(vendor_id)
        self.assertEqual(sub.status_code, 200, sub.data)
        detail = self.admin_api.get(f"{BASE}/vendors/{vendor_id}/").data
        self.assertEqual((detail["status"], detail["workflow_status"]), ("approved", "approved"))
        self.assertEqual(self.approver_api.get(f"{BASE}/approvals/queue/").data, [])
        self.assertFalse(Vendor.objects.get(pk=vendor_id).change_requests.filter(status="open").exists())

    # --- statuses, links, history -----------------------------------------------------
    def test_workflow_statuses(self):
        vendor_id = self.invite().data["id"]
        status_of = lambda: self.admin_api.get(f"{BASE}/vendors/{vendor_id}/").data["workflow_status_display"]
        self.assertEqual(status_of(), "Invited")
        Vendor.objects.filter(pk=vendor_id).update(status="draft")
        self.assertEqual(status_of(), "In Progress")
        VendorAccessToken.objects.filter(vendor_id=vendor_id).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(status_of(), "Expired")
        Vendor.objects.filter(pk=vendor_id).update(status="submitted")
        self.assertEqual(status_of(), "Pending Approval")

    def test_invalid_and_revoked_links_cannot_be_used(self):
        self.assertEqual(self.public.get(f"{BASE}/public/not-a-real-token/").status_code, 404)
        vendor_id = self.invite().data["id"]
        token = self.token_for(vendor_id)
        VendorAccessToken.objects.filter(token=token).update(is_active=False)
        self.assertEqual(self.public.get(f"{BASE}/public/{token}/").status_code, 404)
        self.assertEqual(self.public.post(f"{BASE}/public/{token}/submit/", {}, format="json").status_code, 404)

    def test_email_history_lists_attempts_without_tokens(self):
        vendor_id = self.invited_and_submitted()
        token = self.token_for(vendor_id)
        self.approve(vendor_id)
        resp = self.admin_api.get(f"{BASE}/vendors/{vendor_id}/email-history/")
        self.assertEqual(resp.status_code, 200)
        types = [row["email_type"] for row in resp.data]
        self.assertIn("Invitation", types)
        self.assertIn("Approval", types)
        self.assertTrue(all(row["status"] in ("sent", "failed") for row in resp.data))
        self.assertNotIn(token, str(resp.data))
        plain = APIClient()
        plain.force_authenticate(self.plain)
        self.assertEqual(plain.get(f"{BASE}/vendors/{vendor_id}/email-history/").status_code, 403)

    def test_failed_email_logs_do_not_contain_secrets(self):
        with self.settings(EMAIL_HOST_PASSWORD="abcd efgh ijkl mnop"), \
                mock.patch("django.core.mail.EmailMultiAlternatives.send", failing_send), \
                self.assertLogs("vendor_onboarding", "ERROR") as logs:
            resp = self.invite()
        self.assertEqual(resp.data["email_delivery"], "failed")
        token = self.token_for(resp.data["id"])
        text = "\n".join(logs.output)
        self.assertNotIn("abcd efgh ijkl mnop", text)
        self.assertNotIn(token, text)


@override_settings(CACHES=LOCMEM_CACHE, CELERY_TASK_ALWAYS_EAGER=True,
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   VENDOR_PORTAL_URL="https://portal.example.test", DEFAULT_FROM_EMAIL="sender@example.com")
class VendorInvitationRecipientAndLinkTests(TestCase):
    """Who each invitation email goes to, the link it carries, and correcting a wrong address."""
    setUp = base.VendorInviteApprovalTests.setUp
    invite = base.VendorInviteApprovalTests.invite
    token_for = base.VendorInviteApprovalTests.token_for

    INVITE_SUBJECT = "Invitation to Complete Vendor Onboarding – Sria Infotech"

    def test_invitation_goes_to_the_vendor_and_a_separate_notice_to_the_admin(self):
        resp = self.invite()
        self.assertEqual(resp.status_code, 201, resp.data)
        token = self.token_for(resp.data["id"])
        invitation = [m for m in mail.outbox if m.subject == self.INVITE_SUBJECT]
        self.assertEqual(len(invitation), 1)
        msg = invitation[0]
        # TO the address typed into the form - never the admin, the sender or the SMTP account.
        self.assertEqual(msg.to, ["asha.rao@vendor.test"])
        self.assertEqual((msg.cc, msg.bcc), ([], []))
        self.assertEqual(msg.from_email, "sender@example.com")
        self.assertIn(f"https://portal.example.test/vendor-onboarding/{token}", msg.alternatives[0][0])

        notice = [m for m in mail.outbox if m.subject == "Vendor Invitation Sent – Rao Traders"]
        self.assertEqual(len(notice), 1)
        self.assertEqual(notice[0].to, ["inviter@example.com"])
        self.assertNotIn(token, notice[0].alternatives[0][0] + notice[0].body)  # no personal link in the copy
        self.assertIn("asha.rao@vendor.test", notice[0].alternatives[0][0])
        self.assertEqual(len(mail.outbox), 2)

    def test_admin_notice_reports_a_failed_invitation(self):
        from django.core.mail import EmailMultiAlternatives
        real_send = EmailMultiAlternatives.send

        def vendor_address_rejected(message, *args, **kwargs):
            if "asha.rao@vendor.test" in message.to:
                raise smtplib.SMTPRecipientsRefused({"asha.rao@vendor.test": (550, b"5.1.1 The email account does not exist.")})
            return real_send(message, *args, **kwargs)

        with mock.patch.object(EmailMultiAlternatives, "send", autospec=True, side_effect=vendor_address_rejected):
            resp = self.invite()
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.data["email_delivery"], "failed")
        self.assertIn("refused the recipient", resp.data["email_error"])
        self.assertTrue(Vendor.objects.filter(pk=resp.data["id"]).exists())  # the record is kept
        notice = [m for m in mail.outbox if m.subject == "Vendor Invitation Not Delivered – Rao Traders"]
        self.assertEqual(len(notice), 1)
        self.assertEqual(notice[0].to, ["inviter@example.com"])
        self.assertIn("does not exist", notice[0].alternatives[0][0])

    def test_link_matches_the_frontend_route_and_opening_it_does_not_use_it_up(self):
        vendor_id = self.invite().data["id"]
        token = self.token_for(vendor_id)
        # App.tsx: <Route path="/vendor-onboarding/:token" element={<VendorPortalPage />} />
        from vendor_onboarding.services import build_onboarding_url
        self.assertEqual(build_onboarding_url(token), f"https://portal.example.test/vendor-onboarding/{token}")
        for _ in range(3):
            resp = self.public.get(f"{BASE}/public/{token}/")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.data["name"], "Rao Traders")  # this vendor's record (the portal hides ids)
        self.assertTrue(VendorAccessToken.objects.get(token=token).is_active)

    def test_resend_with_a_corrected_email(self):
        vendor_id = self.invite().data["id"]
        old_token = self.token_for(vendor_id)
        mail.outbox.clear()
        resp = self.admin_api.post(f"{BASE}/vendors/{vendor_id}/resend-invite/", {"email": " Asha.Correct@Vendor.test "}, format="json")
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual((resp.data["email"], resp.data["email_changed"], resp.data["email_status"]),
                         ("asha.correct@vendor.test", True, "sent"))
        self.assertEqual(Vendor.objects.get(pk=vendor_id).email, "asha.correct@vendor.test")
        invitation = next(m for m in mail.outbox if m.subject == self.INVITE_SUBJECT)
        self.assertEqual(invitation.to, ["asha.correct@vendor.test"])
        new_token = self.token_for(vendor_id)
        self.assertNotEqual(new_token, old_token)
        self.assertEqual(self.public.get(f"{BASE}/public/{old_token}/").status_code, 404)  # old link revoked
        self.assertEqual(self.public.get(f"{BASE}/public/{new_token}/").status_code, 200)

    def test_corrected_email_is_validated(self):
        vendor_id = self.invite().data["id"]
        other = self.invite(vendor_name="Ravi Kumar", email="ravi@vendor.test", company_name="Kumar Supplies").data["id"]
        self.assertNotEqual(vendor_id, other)
        bad = self.admin_api.post(f"{BASE}/vendors/{vendor_id}/resend-invite/", {"email": "not-an-email"}, format="json")
        self.assertEqual(bad.status_code, 400)
        taken = self.admin_api.post(f"{BASE}/vendors/{vendor_id}/resend-invite/", {"email": "RAVI@vendor.test"}, format="json")
        self.assertEqual(taken.status_code, 400)
        self.assertEqual(Vendor.objects.get(pk=vendor_id).email, "asha.rao@vendor.test")

    def test_dev_server_warns_when_links_point_elsewhere(self):
        from vendor_onboarding.checks import vendor_portal_url_check
        with self.settings(DEBUG=True, VENDOR_PORTAL_URL="https://project.example.com"):
            self.assertEqual([w.id for w in vendor_portal_url_check(None)], ["vendor_onboarding.W005"])
        for url in ("http://localhost:5173", "http://127.0.0.1:5173", "https://abc123.ngrok-free.app"):
            with self.settings(DEBUG=True, VENDOR_PORTAL_URL=url):
                self.assertEqual(vendor_portal_url_check(None), [], url)
        with self.settings(DEBUG=False, VENDOR_PORTAL_URL="https://project.example.com"):
            self.assertEqual(vendor_portal_url_check(None), [])
