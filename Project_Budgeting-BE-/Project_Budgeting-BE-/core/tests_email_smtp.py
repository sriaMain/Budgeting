"""SMTP email: the test-email API and command report the configured server and real outcomes,
never credentials; a rejected sign-in is a meaningful error that is logged; user creation says
whether the welcome email went out. No real mail is sent: the SMTP session is mocked."""
import smtplib
from io import StringIO
from unittest import mock

from django.core import mail
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from accounts.models import Account
from roles.models import Role

SECRET = "abcd efgh ijkl mnop"
SMTP_SETTINGS = dict(
    EMAIL_BACKEND="myproject.email_backend.SMTPEmailBackend",
    EMAIL_HOST="smtp.gmail.com", EMAIL_PORT=587, EMAIL_USE_TLS=True, EMAIL_USE_SSL=False,
    EMAIL_HOST_USER="sender@gmail.com", EMAIL_HOST_PASSWORD=SECRET, DEFAULT_FROM_EMAIL="sender@gmail.com",
)
AUTH_ERROR = smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted.")


def rejecting_open(self):
    raise AUTH_ERROR


class TestEmailAPITests(TestCase):
    def setUp(self):
        self.admin = Account.objects.create_superuser(username="root", email="root@example.com", password="x")
        self.employee = Account.objects.create_user(username="emp", email="emp@example.com", password="x")
        self.employee.roles.add(Role.objects.get_or_create(role_name="Employee")[0])
        self.api = APIClient()
        self.api.force_authenticate(self.admin)

    @override_settings(**SMTP_SETTINGS)
    def test_get_shows_the_configuration_without_credentials(self):
        resp = self.api.get("/api/test-email/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual((resp.data["email_host"], resp.data["email_port"]), ("smtp.gmail.com", 587))
        self.assertEqual((resp.data["email_use_tls"], resp.data["email_use_ssl"]), (True, False))
        self.assertTrue(resp.data["credentials_configured"])
        self.assertNotIn(SECRET, resp.content.decode())
        self.assertNotIn(SECRET.replace(" ", ""), resp.content.decode())

    @override_settings(**SMTP_SETTINGS)
    def test_rejected_sign_in_is_a_meaningful_logged_error_without_credentials(self):
        with mock.patch("myproject.email_backend.SMTPEmailBackend.open", rejecting_open), \
                self.assertLogs("core", "WARNING") as logs:
            resp = self.api.post("/api/test-email/", {"to": "someone@example.com"}, format="json")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.data["code"], "auth_failed")
        self.assertIn("app password", resp.data["detail"])
        body = resp.content.decode()
        self.assertNotIn(SECRET, body)
        self.assertNotIn("message", resp.data)  # no success claim
        self.assertTrue(any("auth_failed" in line for line in logs.output))
        self.assertFalse(any(SECRET in line for line in logs.output))

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_success_only_when_the_backend_accepts_it(self):
        resp = self.api.post("/api/test-email/", {"to": "someone@example.com"}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["message"], "Test email sent.")
        self.assertEqual(mail.outbox[0].to, ["someone@example.com"])

    def test_admins_only(self):
        api = APIClient()
        api.force_authenticate(self.employee)
        self.assertEqual(api.post("/api/test-email/", {"to": "x@example.com"}, format="json").status_code, 403)
        self.assertEqual(api.get("/api/test-email/").status_code, 403)
        self.assertEqual(APIClient().get("/api/test-email/").status_code, 401)


@override_settings(**SMTP_SETTINGS)
class SendTestEmailCommandTests(TestCase):
    def test_check_reports_rejected_credentials_without_printing_them(self):
        out = StringIO()
        with mock.patch("myproject.email_backend.SMTPEmailBackend.open", rejecting_open):
            with self.assertRaises(CommandError) as ctx:
                call_command("send_test_email", "--check", stdout=out)
        self.assertIn("[auth_failed]", str(ctx.exception))
        self.assertIn("smtp.gmail.com:587 (TLS=True, SSL=False", out.getvalue())
        self.assertIn("username and password set", out.getvalue())
        for text in (str(ctx.exception), out.getvalue()):
            self.assertNotIn(SECRET, text)
            self.assertNotIn(SECRET.replace(" ", ""), text)

    def test_check_passes_when_the_server_accepts_the_sign_in(self):
        out = StringIO()
        with mock.patch("myproject.email_backend.SMTPEmailBackend.open", return_value=True), \
                mock.patch("myproject.email_backend.SMTPEmailBackend.close"):
            call_command("send_test_email", "--check", stdout=out)
        self.assertIn("SMTP check passed", out.getvalue())
        self.assertEqual(len(mail.outbox), 0)

    def test_needs_a_recipient_or_check(self):
        with self.assertRaises(CommandError):
            call_command("send_test_email", stdout=StringIO())


class WelcomeEmailReportTests(TestCase):
    def setUp(self):
        from product_group.models import Product_Services
        self.admin = Account.objects.create_superuser(username="root", email="root@example.com", password="x")
        self.api = APIClient()
        self.api.force_authenticate(self.admin)
        self.role = Role.objects.get_or_create(role_name="Employee")[0]
        self.module = Product_Services.objects.create(product_service_name="Engineering")

    def create(self, email):
        return self.api.post("/api/accounts/users/create/", {
            "first_name": "New", "last_name": "Person", "email": email, "position": "Developer",
            "roles": [self.role.pk], "modules": [self.module.pk], "charges_per_hour": "500",
        }, format="json")

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_sent(self):
        resp = self.create("new.person@example.com")
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertTrue(resp.data["welcome_email_sent"])
        self.assertIsNone(resp.data["welcome_email_error"])
        self.assertEqual(mail.outbox[0].to, ["new.person@example.com"])

    @override_settings(**SMTP_SETTINGS)
    def test_failure_is_reported_not_claimed(self):
        with mock.patch("myproject.email_backend.SMTPEmailBackend.open", rejecting_open):
            resp = self.create("new.person2@example.com")
        self.assertEqual(resp.status_code, 201, resp.data)  # the account is still created
        self.assertFalse(resp.data["welcome_email_sent"])
        self.assertEqual(resp.data["welcome_email_error"], "auth_failed")
        self.assertNotIn(SECRET, resp.content.decode())
