"""Outgoing email. The sender account is set on the server (EMAIL_HOST_USER and EMAIL_HOST_PASSWORD,
plus EMAIL_HOST and DEFAULT_FROM_EMAIL when not Gmail)."""
import logging

from django.conf import settings
from django.core.mail import send_mail

log = logging.getLogger(__name__)


def email_configured():
    backend = getattr(settings, 'EMAIL_BACKEND', '')
    if backend.endswith('console.EmailBackend') or backend.endswith('locmem.EmailBackend'):
        return True
    return bool(getattr(settings, 'EMAIL_HOST_USER', '') and getattr(settings, 'EMAIL_HOST_PASSWORD', ''))


def _frame(title, body_html):
    return f"""<div style="font-family:Arial,Helvetica,sans-serif;max-width:560px;margin:auto;padding:28px;color:#14232b">
<p style="font-size:13px;letter-spacing:.14em;color:#0e7c7b;margin:0 0 18px">INTEGRITAS</p>
<h2 style="font-size:20px;margin:0 0 14px">{title}</h2>
{body_html}
</div>"""


def send(to, subject, text, title, body_html):
    """Send one message. Returns True when the mail server accepted it."""
    if not email_configured():
        log.warning("Email not configured; message to %s not sent: %s", to, subject)
        return False
    try:
        send_mail(
            subject=subject,
            message=text,
            from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', '') or getattr(settings, 'EMAIL_HOST_USER', ''),
            recipient_list=[to],
            html_message=_frame(title, body_html),
            fail_silently=False,
        )
        return True
    except Exception:  # the caller decides what the learner is told
        log.exception("Sending email to %s failed", to)
        return False


def send_password_reset_code(user, code, minutes):
    name = user.first_name or user.username
    text = (f"Hello {name},\n\nYour Integritas password reset code is {code}. It expires in {minutes} minutes.\n\n"
            "If you did not ask to reset your password, ignore this message; your password stays the same.")
    body = (f"<p>Hello {name},</p><p>Use this code to reset your Integritas password. It expires in {minutes} minutes.</p>"
            f"<p style=\"font-size:30px;letter-spacing:.3em;font-weight:bold;margin:22px 0\">{code}</p>"
            "<p style=\"color:#6b7a80\">If you did not ask to reset your password, ignore this message; your password stays the same.</p>")
    return send(user.email, "Your Integritas Password Reset Code", text, "Reset Your Password", body)
