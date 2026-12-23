"""
Safe, one-off way to confirm the active EMAIL_BACKEND (SMTP, once
EMAIL_HOST_USER/EMAIL_HOST_PASSWORD are set) can actually deliver, without
touching any business-logic call site.

Usage:
    python manage.py send_test_email --check                 # connect + sign in only, nothing sent
    python manage.py send_test_email --to someone@example.com
    python manage.py send_test_email --to someone@example.com --from "Name <user@gmail.com>"

The settings are printed without the password. A failure exits non-zero with a short code
(auth_failed, connection_failed, ...) from myproject.email_backend.describe_email_error.
"""

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.management.base import BaseCommand, CommandError

from myproject.email_backend import describe_email_error


class Command(BaseCommand):
    help = "Check the SMTP sign-in (--check) or send a one-off test email through the configured EMAIL_BACKEND."

    def add_arguments(self, parser):
        parser.add_argument("--to", help="Recipient email address.")
        parser.add_argument(
            "--from",
            dest="from_email",
            default=None,
            help="Override the From address (defaults to settings.DEFAULT_FROM_EMAIL).",
        )
        parser.add_argument(
            "--check", action="store_true",
            help="Only connect and sign in to the mail server; send nothing.",
        )

    def handle(self, *args, **options):
        recipient = options["to"]
        if not recipient and not options["check"]:
            raise CommandError("Pass --to <address> to send a test email, or --check to test the sign-in only.")

        self.stdout.write(
            f"Backend: {settings.EMAIL_BACKEND}\n"
            f"Server:  {settings.EMAIL_HOST}:{settings.EMAIL_PORT} "
            f"(TLS={settings.EMAIL_USE_TLS}, SSL={settings.EMAIL_USE_SSL}, timeout={settings.EMAIL_TIMEOUT}s)\n"
            f"Sign-in: {'username and password set' if settings.EMAIL_HOST_USER and settings.EMAIL_HOST_PASSWORD else 'NOT configured (EMAIL_HOST_USER / EMAIL_HOST_PASSWORD)'}\n"
            f"From:    {options['from_email'] or settings.DEFAULT_FROM_EMAIL or '(not set)'}"
        )
        if "smtp" not in settings.EMAIL_BACKEND.lower():
            self.stdout.write(self.style.WARNING(
                "This backend does not send real email (set EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend)."))

        if options["check"]:
            connection = get_connection(fail_silently=False)
            try:
                connection.open()
            except Exception as exc:
                code, message = describe_email_error(exc)
                raise CommandError(f"SMTP check failed [{code}]: {message}") from None
            finally:
                try:
                    connection.close()
                except Exception:
                    pass
            self.stdout.write(self.style.SUCCESS("SMTP check passed: connected and signed in. Nothing was sent."))
            if not recipient:
                return

        from_email = options["from_email"] or settings.DEFAULT_FROM_EMAIL
        html = (
            "<p>This is a test email confirming the application's configured "
            f"<code>EMAIL_BACKEND</code> ({settings.EMAIL_BACKEND}) can deliver mail.</p>"
        )
        email = EmailMultiAlternatives(
            subject="Test email",
            body="This is a test email confirming the configured EMAIL_BACKEND can deliver mail.",
            from_email=from_email,
            to=[recipient],
        )
        email.attach_alternative(html, "text/html")

        try:
            email.send(fail_silently=False)
        except Exception as exc:
            code, message = describe_email_error(exc)
            raise CommandError(f"Send failed [{code}]: {message}") from None

        self.stdout.write(self.style.SUCCESS(
            f"The mail server accepted the test email for {recipient} via {settings.EMAIL_BACKEND}. "
            "Check that inbox (and spam) to confirm delivery."))
