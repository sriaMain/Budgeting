"""SMTP email backend + safe classification of email-sending errors.

SMTPEmailBackend is Django's SMTP backend with one change: it signs in with AUTH LOGIN when the
server offers it. Python's smtplib tries AUTH PLAIN first, and Gmail answers a *rejected*
AUTH PLAIN by dropping the connection - so a wrong / revoked App Password surfaced as a
misleading "SMTPServerDisconnected: Connection unexpectedly closed". With AUTH LOGIN Gmail
replies "535 5.7.8 Username and Password not accepted", which is raised as
SMTPAuthenticationError and reported as what it is. Both mechanisms run inside the same
STARTTLS/SSL session; nothing else about sending changes.

describe_email_error() turns an exception into a short, secret-free code + message that is safe
to store, log and show to an admin (never the password, API keys or invitation tokens).
"""
import smtplib
import socket

from django.core.mail.backends.smtp import EmailBackend as DjangoSMTPBackend


class _LoginFirstSMTP(smtplib.SMTP):
    def login(self, user, password, *, initial_response_ok=True):
        self.ehlo_or_helo_if_needed()
        if self.has_extn("auth") and "LOGIN" in self.esmtp_features["auth"].upper().split():
            self.user, self.password = user, password
            return self.auth("LOGIN", self.auth_login, initial_response_ok=initial_response_ok)
        return super().login(user, password, initial_response_ok=initial_response_ok)


class _LoginFirstSMTPSSL(smtplib.SMTP_SSL):
    login = _LoginFirstSMTP.login


class SMTPEmailBackend(DjangoSMTPBackend):
    @property
    def connection_class(self):
        return _LoginFirstSMTPSSL if self.use_ssl else _LoginFirstSMTP


def _server_reply(exc):
    """'535 5.7.8 Username and Password not accepted.' - first line of the SMTP reply, if any."""
    code = getattr(exc, "smtp_code", None)
    raw = getattr(exc, "smtp_error", b"")
    text = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw or "")
    first_line = text.strip().splitlines()[0].strip() if text.strip() else ""
    # Keep the first sentence only ("Username and Password not accepted."), not trailing help-link text.
    if ". " in first_line:
        first_line = first_line.split(". ", 1)[0] + "."
    return f"{code} {first_line}".strip() if code else first_line


def describe_email_error(exc):
    """(code, safe message) for an exception raised while sending email."""
    reply = _server_reply(exc)
    suffix = f" (server said: {reply[:120]})" if reply else ""

    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "auth_failed", (
            "The mail server rejected the sending account's sign-in - the email username or "
            "app password in the server settings is wrong or has been revoked" + suffix
        )
    if isinstance(exc, smtplib.SMTPSenderRefused):
        return "sender_rejected", "The mail server refused the sender (From) address" + suffix
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        replies = "; ".join(f"{code} {msg.decode(errors='replace') if isinstance(msg, bytes) else msg}".strip()
                            for code, msg in exc.recipients.values())[:120]
        return "recipient_rejected", f"The mail server refused the recipient address (server said: {replies})"
    code = getattr(exc, "smtp_code", None) or 0
    if isinstance(exc, smtplib.SMTPResponseException) and (code in (421, 450, 451, 452, 454) or "5.4.5" in reply or "rate" in reply.lower()):
        return "rate_limited", "The mail server is temporarily refusing mail (sending limit or rate limit) - try again later" + suffix
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return "disconnected", "The mail server closed the connection unexpectedly - check the email server settings and sign-in"
    if isinstance(exc, (smtplib.SMTPConnectError, socket.timeout, TimeoutError, ConnectionError, socket.gaierror)):
        return "connection_failed", "Could not reach the mail server (network error or timeout) - try again later"
    if isinstance(exc, smtplib.SMTPException):
        return "smtp_error", "The mail server did not accept the email" + suffix
    if isinstance(exc, OSError):
        return "connection_failed", "Could not reach the mail server (network error) - try again later"
    return "send_failed", f"The email could not be sent ({type(exc).__name__})"
