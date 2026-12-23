"""System checks for the vendor invitation link (python manage.py check / runserver start-up)."""
from urllib.parse import urlparse

from django.conf import settings
from django.core.checks import Warning, register

LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}
# Tunnels that forward to a local dev server (for testing a link from another device).
TUNNEL_SUFFIXES = (".ngrok-free.app", ".ngrok-free.dev", ".ngrok.io", ".ngrok.app", ".trycloudflare.com", ".loca.lt")


def _is_tunnel(hostname):
    return bool(hostname) and hostname.endswith(TUNNEL_SUFFIXES)


@register()
def vendor_portal_url_check(app_configs, **kwargs):
    url = getattr(settings, "VENDOR_PORTAL_URL", "") or ""
    parsed = urlparse(url)
    problems = []
    if not parsed.scheme or not parsed.netloc:
        problems.append(Warning(
            "VENDOR_PORTAL_URL is not a full URL, so vendor invitation links will not open.",
            hint="Set VENDOR_PORTAL_URL (or FRONTEND_BASE_URL) to the frontend's public address, e.g. https://project.example.com.",
            id="vendor_onboarding.W001",
        ))
    elif not settings.DEBUG and (parsed.hostname or "") in LOCAL_HOSTS:
        problems.append(Warning(
            f"VENDOR_PORTAL_URL points at {parsed.hostname} in production: vendors would receive links they cannot open.",
            hint="Set VENDOR_PORTAL_URL to the public frontend address.",
            id="vendor_onboarding.W002",
        ))
    elif settings.DEBUG and (parsed.hostname or "") not in LOCAL_HOSTS and not _is_tunnel(parsed.hostname):
        # A development server keeps its tokens in its own database: a link to another site
        # (e.g. production) opens a frontend whose API has never seen the token - "Link not available".
        problems.append(Warning(
            f"VENDOR_PORTAL_URL points at {parsed.hostname} while this is a development server (DEBUG=True): "
            "invitation links it emails will open that site, which does not know this server's tokens.",
            hint="For local testing set VENDOR_PORTAL_URL=http://localhost:5173 (the Vite dev server, which proxies "
                 "/api to this backend). Keep the production address in production's own environment.",
            id="vendor_onboarding.W005",
        ))
    elif not settings.DEBUG and parsed.scheme != "https":
        problems.append(Warning(
            "VENDOR_PORTAL_URL is not HTTPS in production.",
            hint="Use the https:// address of the frontend.",
            id="vendor_onboarding.W003",
        ))
    return problems


@register()
def smtp_credentials_check(app_configs, **kwargs):
    """Real SMTP sending without a mailbox/App Password can only fail; say so at start-up."""
    backend = getattr(settings, "EMAIL_BACKEND", "")
    if not backend.endswith(("smtp.EmailBackend", "SMTPEmailBackend")):
        return []
    if settings.EMAIL_HOST_USER and settings.EMAIL_HOST_PASSWORD:
        return []
    return [Warning(
        "SMTP email is enabled but EMAIL_HOST_USER or EMAIL_HOST_PASSWORD is empty, so vendor invitations "
        "and other emails will fail to send.",
        hint="Set both in .env (EMAIL_HOST_PASSWORD is a Google App Password) - see .env.example.",
        id="vendor_onboarding.W004",
    )]
