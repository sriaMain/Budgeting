"""Vendor invitation email delivery: failures are recorded honestly with a safe
reason, resend works after a failure without duplicating the vendor, and the
SMTP backend / link configuration behave as documented."""
import smtplib
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import Account, Vendor
from myproject.email_backend import SMTPEmailBackend, _LoginFirstSMTP, _LoginFirstSMTPSSL, describe_email_error
from vendor_onboarding.checks import vendor_portal_url_check
from vendor_onboarding.models import VendorAccessToken, VendorEmailLog
from vendor_onboarding.serializers import email_error_message

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
BASE = "/api/vendor-onboarding"
SEND = "vendor_onboarding.tasks.EmailMultiAlternatives.send"
SECRET = "super-secret-app-password"


def gmail_rejects_login(*args, **kwargs):
    raise smtplib.SMTPAuthenticationError(
        535, b"5.7.8 Username and Password not accepted. For more information, go to\n5.7.8 https://support.google.com/mail")


@override_settings(CACHES=LOCMEM_CACHE, CELERY_TASK_ALWAYS_EAGER=True,
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   EMAIL_HOST_PASSWORD=SECRET,
                   VENDOR_PORTAL_URL="https://portal.example.test", COMPANY_SHORT_NAME="Sria Infotech")
class VendorInviteEmailTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = Account.objects.create_superuser(username="inviter", email="inviter@example.com", password="x")
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    def invite(self):
        payload = {"vendor_name": "Test Contact", "email": "contact@vendor.test", "company_name": "Test Vendor Pvt Ltd"}
        with self.captureOnCommitCallbacks(execute=True):
            return self.api.post(f"{BASE}/vendors/invite/", payload, format="json")

    def resend(self, vendor_id):
        with self.captureOnCommitCallbacks(execute=True):
            return self.api.post(f"{BASE}/vendors/{vendor_id}/resend-invite/", {}, format="json")

    def active_token(self, vendor_id):
        return VendorAccessToken.objects.get(vendor_id=vendor_id, is_active=True)

    # --- Test 1/2: success path, subject, link ---------------------------
    def test_successful_invite_is_logged_sent_with_spec_subject_and_token_link(self):
        resp = self.invite()
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data["email_delivery"], "sent")
        self.assertEqual(resp.data["email_error"], "")
        msg = mail.outbox[0]
        self.assertEqual(msg.subject, "Invitation to Complete Vendor Onboarding – Sria Infotech")
        html = msg.alternatives[0][0]
        token = self.active_token(resp.data["id"]).token
        self.assertIn(f"https://portal.example.test/vendor-onboarding/{token}", html)
        self.assertIn("Complete Vendor Onboarding", html)
        self.assertIn("Sria Infotech invites you to complete your vendor registration process.", html)
        self.assertIn("Please provide the required business information, identity details, address, banking "
                      "information, commercial details and supporting documents.", html)
        self.assertIn("Sria Infotech Team", html)
        log = VendorEmailLog.objects.get(vendor_id=resp.data["id"], template="vendor_invited.html")
        self.assertEqual(log.status, "sent")

    # --- Test 9: provider rejects -> failed, safe reason, vendor kept -----
    def test_rejected_credentials_mark_invite_failed_with_safe_reason(self):
        with mock.patch(SEND, side_effect=gmail_rejects_login), self.assertLogs("vendor_onboarding.tasks", "ERROR") as logs:
            resp = self.invite()
        self.assertEqual(resp.status_code, 201, resp.data)  # the request itself is saved
        self.assertTrue(Vendor.objects.filter(pk=resp.data["id"]).exists())
        self.assertEqual(resp.data["email_delivery"], "failed")
        self.assertIn("sign-in", resp.data["email_error"])
        log = VendorEmailLog.objects.get(vendor_id=resp.data["id"], template="vendor_invited.html")
        self.assertEqual(log.status, "failed")
        self.assertTrue(log.error.startswith("auth_failed:"))
        token = self.active_token(resp.data["id"]).token
        for text in (resp.data["email_error"], log.error, "\n".join(logs.output)):
            self.assertNotIn(SECRET, text)
            self.assertNotIn(token, text)
        detail = self.api.get(f"{BASE}/vendors/{resp.data['id']}/")
        self.assertEqual(detail.data["email_status"]["status"], "failed")
        self.assertIn("sign-in", detail.data["email_status"]["error"])

    def test_send_returning_zero_is_not_treated_as_sent(self):
        with mock.patch(SEND, return_value=0):
            resp = self.invite()
        self.assertEqual(resp.data["email_delivery"], "failed")
        self.assertEqual(VendorEmailLog.objects.get(vendor_id=resp.data["id"], template="vendor_invited.html").status, "failed")

    # --- Test 10/11: resend after failure ---------------------------------
    def test_resend_after_failure_is_allowed_immediately_and_reuses_vendor(self):
        with mock.patch(SEND, side_effect=gmail_rejects_login):
            vendor_id = self.invite().data["id"]
        old_token = self.active_token(vendor_id).token
        vendors_before = Vendor.objects.count()

        resp = self.resend(vendor_id)  # no cooldown: nothing reached the vendor
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["email_status"], "sent")
        self.assertEqual(resp.data["detail"], "Invitation resent.")
        self.assertEqual(Vendor.objects.count(), vendors_before)
        new_token = self.active_token(vendor_id).token
        self.assertNotEqual(new_token, old_token)
        self.assertFalse(VendorAccessToken.objects.get(token=old_token).is_active)
        invitations = [m for m in mail.outbox if m.subject == "Invitation to Complete Vendor Onboarding – Sria Infotech"]  # the admin's notice is separate
        self.assertIn(new_token, invitations[-1].alternatives[0][0])
        statuses = list(VendorEmailLog.objects.filter(vendor_id=vendor_id, template="vendor_invited.html")
                        .values_list("status", flat=True))
        self.assertEqual(statuses, ["sent", "failed"])  # history kept, newest first

    def test_failed_resend_reports_failure_not_success(self):
        with mock.patch(SEND, side_effect=gmail_rejects_login):
            vendor_id = self.invite().data["id"]
            resp = self.resend(vendor_id)
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(resp.data["email_status"], "failed")
        self.assertIn("could not be sent", resp.data["detail"])
        self.assertIn("sign-in", resp.data["email_error"])

    def test_resend_right_after_a_successful_send_hits_cooldown(self):
        vendor_id = self.invite().data["id"]
        resp = self.resend(vendor_id)
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(len([m for m in mail.outbox if m.subject == "Invitation to Complete Vendor Onboarding – Sria Infotech"]), 1)

    def test_queued_resend_does_not_report_previous_failure(self):
        with mock.patch(SEND, side_effect=gmail_rejects_login):
            vendor_id = self.invite().data["id"]
        # Production: the worker sends later, so this request sees no new log row yet.
        with mock.patch("vendor_onboarding.views.send_vendor_invited_notification.delay"):
            resp = self.resend(vendor_id)
        self.assertEqual(resp.data["email_status"], "queued")
        self.assertEqual(resp.data["email_error"], "")

    # --- Tests 4/5/6: public link ------------------------------------------
    def test_invalid_and_expired_links_return_clear_messages(self):
        vendor_id = self.invite().data["id"]
        token = self.active_token(vendor_id)
        ok = APIClient().get(f"{BASE}/public/{token.token}/")
        self.assertEqual(ok.status_code, 200)

        bad = APIClient().get(f"{BASE}/public/not-a-real-token/")
        self.assertEqual(bad.status_code, 404)
        self.assertIn("Invalid or unavailable", str(bad.data))

        VendorAccessToken.objects.filter(pk=token.pk).update(expires_at=timezone.now() - timedelta(minutes=1))
        expired = APIClient().get(f"{BASE}/public/{token.token}/")
        self.assertEqual(expired.status_code, 404)
        self.assertIn("expired", str(expired.data))


class EmailErrorClassificationTests(SimpleTestCase):
    def test_codes(self):
        cases = [
            (smtplib.SMTPAuthenticationError(535, b"5.7.8 BadCredentials"), "auth_failed"),
            (smtplib.SMTPSenderRefused(553, b"not owned", "from@example.com"), "sender_rejected"),
            (smtplib.SMTPRecipientsRefused({"x@example.com": (550, b"no such user")}), "recipient_rejected"),
            (smtplib.SMTPDataError(421, b"4.7.0 Try again later"), "rate_limited"),
            (smtplib.SMTPServerDisconnected("Connection unexpectedly closed"), "disconnected"),
            (TimeoutError(), "connection_failed"),
            (ConnectionRefusedError(), "connection_failed"),
        ]
        for exc, code in cases:
            with self.subTest(code=code):
                self.assertEqual(describe_email_error(exc)[0], code)

    def test_stored_error_messages(self):
        self.assertIn("sign-in", email_error_message("auth_failed: The email server rejected the sign-in"))
        self.assertTrue(email_error_message("SMTPServerDisconnected"))  # rows written before this change
        self.assertEqual(email_error_message(""), "")


class LoginFirstSMTPTests(SimpleTestCase):
    def test_uses_auth_login_when_offered(self):
        conn = _LoginFirstSMTP.__new__(_LoginFirstSMTP)
        conn.esmtp_features = {"auth": "LOGIN PLAIN XOAUTH2"}
        conn.ehlo_or_helo_if_needed = lambda: None
        conn.does_esmtp = True
        with mock.patch.object(_LoginFirstSMTP, "auth", return_value=(235, b"OK")) as auth:
            conn.login("user@example.com", SECRET)
        self.assertEqual(auth.call_args.args[0], "LOGIN")

    @override_settings(EMAIL_USE_SSL=False, EMAIL_USE_TLS=True)
    def test_backend_connection_class(self):
        self.assertIs(SMTPEmailBackend().connection_class, _LoginFirstSMTP)
        self.assertIs(SMTPEmailBackend(use_ssl=True, use_tls=False).connection_class, _LoginFirstSMTPSSL)


class VendorPortalUrlCheckTests(SimpleTestCase):
    @override_settings(DEBUG=False, VENDOR_PORTAL_URL="http://localhost:5173")
    def test_localhost_in_production_warns(self):
        self.assertEqual([w.id for w in vendor_portal_url_check(None)], ["vendor_onboarding.W002"])

    @override_settings(DEBUG=True, VENDOR_PORTAL_URL="http://localhost:5173")
    def test_localhost_in_debug_is_fine(self):
        self.assertEqual(vendor_portal_url_check(None), [])

    @override_settings(DEBUG=False, VENDOR_PORTAL_URL="https://project.example.com")
    def test_public_https_is_fine(self):
        self.assertEqual(vendor_portal_url_check(None), [])


class SMTPCredentialsCheckTests(SimpleTestCase):
    @override_settings(EMAIL_BACKEND="myproject.email_backend.SMTPEmailBackend", EMAIL_HOST_USER="", EMAIL_HOST_PASSWORD="")
    def test_missing_credentials_warn(self):
        from vendor_onboarding.checks import smtp_credentials_check
        self.assertEqual([w.id for w in smtp_credentials_check(None)], ["vendor_onboarding.W004"])

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend", EMAIL_HOST_USER="")
    def test_console_backend_needs_no_credentials(self):
        from vendor_onboarding.checks import smtp_credentials_check
        self.assertEqual(smtp_credentials_check(None), [])
