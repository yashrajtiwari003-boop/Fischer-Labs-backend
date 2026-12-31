"""
Fischer Labs automated email service.

Supports three providers via environment variables (zero hardcoded secrets):
1. Brevo HTTPS API  (BREVO_API_KEY)   — recommended on Render Free Tier (no custom domain required)
2. Resend HTTPS API (RESEND_API_KEY)  — HTTPS API (requires verified domain for external recipients)
3. Standard SMTP    (SMTP_HOST/PORT/USER/PASSWORD) — fallback for local testing or non-blocked hosts

Uses only Python's standard library (urllib + smtplib + email) so no extra packages are needed.
"""

from email.message import EmailMessage
import html
import json
import logging
import os
import smtplib
import ssl
from typing import Optional
import urllib.error
import urllib.request

logger = logging.getLogger("fischer_labs.mailer")

SITE_URL = "https://fischer-labs.vercel.app"
TIMEOUT_SECONDS = 12


def _env(key: str, default: str = "") -> str:
    return (os.getenv(key) or default).strip()


def get_active_provider() -> str:
    """Return active email provider name without exposing any secret values."""
    if _env("BREVO_API_KEY"):
        return "brevo"
    if _env("RESEND_API_KEY"):
        return "resend"
    if _env("SMTP_USER") and _env("SMTP_PASSWORD"):
        return "smtp"
    return "none"


def _get_sender() -> tuple[str, str]:
    name = _env("MAIL_FROM_NAME", "Fischer Labs")
    email = (
        _env("MAIL_FROM_EMAIL")
        or _env("SMTP_USER")
        or "onboarding@resend.dev"
    )
    return name, email


def _wrap_html(title: str, body_html: str) -> str:
    safe_title = html.escape(title)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width,initial-scale=1.0" />
<title>{safe_title}</title>
</head>
<body style="margin:0;padding:0;background-color:#020409;font-family:Inter,Segoe UI,Arial,sans-serif;color:#f4f8ff;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#020409;padding:36px 16px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:580px;background-color:#081226;border:1px solid #1e3b6d;border-radius:16px;overflow:hidden;">
          <tr>
            <td style="height:4px;background:linear-gradient(90deg,#0668f5,#1ea0ff,#5de4ff);"></td>
          </tr>
          <tr>
            <td style="padding:32px 32px 12px 32px;">
              <div style="font-size:13px;font-weight:700;letter-spacing:0.22em;color:#5de4ff;text-transform:uppercase;">FISCHER LABS</div>
              <div style="font-size:12px;color:#8ba6c7;margin-top:4px;">Benchmark Labs &middot; Technology Performance</div>
            </td>
          </tr>
          <tr>
            <td style="padding:12px 32px 28px 32px;font-size:15px;line-height:1.65;color:#dbe7f8;">
              {body_html}
              <p style="margin:24px 0 0 0;">
                <a href="{SITE_URL}" style="display:inline-block;padding:11px 22px;border-radius:999px;background-color:#1ea0ff;color:#03142e;font-weight:700;font-size:14px;text-decoration:none;">Visit Fischer Labs</a>
              </p>
            </td>
          </tr>
          <tr>
            <td style="padding:18px 32px;border-top:1px solid #182e54;font-size:12px;line-height:1.6;color:#7e96b8;">
              Thank you,<br />
              <strong style="color:#d6e6ff;">Team Fischer Labs</strong> &middot; Kolkata, India<br />
              <a href="{SITE_URL}" style="color:#5de4ff;text-decoration:none;">fischer-labs.vercel.app</a>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


def _send_via_brevo(
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    reply_to: Optional[str] = None,
) -> bool:
    api_key = _env("BREVO_API_KEY")
    sender_name, sender_email = _get_sender()
    payload = {
        "sender": {"name": sender_name, "email": sender_email},
        "to": [{"email": to_email}],
        "subject": subject,
        "textContent": text_body,
        "htmlContent": html_body,
    }
    if reply_to:
        payload["replyTo"] = {"email": reply_to}

    req = urllib.request.Request(
        url="https://api.brevo.com/v3/smtp/email",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "accept": "application/json",
            "api-key": api_key,
            "content-type": "application/json",
            "user-agent": "FischerLabsBackend/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
        return 200 <= resp.status < 300


def _send_via_resend(
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    reply_to: Optional[str] = None,
) -> bool:
    api_key = _env("RESEND_API_KEY")
    sender_name, sender_email = _get_sender()
    payload = {
        "from": f"{sender_name} <{sender_email}>",
        "to": [to_email],
        "subject": subject,
        "text": text_body,
        "html": html_body,
    }
    if reply_to:
        payload["reply_to"] = reply_to

    req = urllib.request.Request(
        url="https://api.resend.com/emails",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "FischerLabsBackend/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
        return 200 <= resp.status < 300


def _send_via_smtp(
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    reply_to: Optional[str] = None,
) -> bool:
    host = _env("SMTP_HOST", "smtp.gmail.com")
    port = int(_env("SMTP_PORT", "587"))
    user = _env("SMTP_USER")
    password = _env("SMTP_PASSWORD")
    sender_name, sender_email = _get_sender()

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"{sender_name} <{sender_email}>"
    msg["To"] = to_email
    if reply_to:
        msg["Reply-To"] = reply_to
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=context, timeout=TIMEOUT_SECONDS) as server:
            server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=TIMEOUT_SECONDS) as server:
            server.starttls(context=context)
            server.login(user, password)
            server.send_message(msg)
    return True


def send_email(
    to_email: str,
    subject: str,
    text_body: str,
    html_body: str,
    reply_to: Optional[str] = None,
) -> bool:
    """Send an email via the first configured provider. Never raises."""
    provider = get_active_provider()
    if provider == "none":
        logger.warning("Email skipped for %s (no email provider env vars configured).", to_email)
        return False

    try:
        if provider == "brevo":
            ok = _send_via_brevo(to_email, subject, text_body, html_body, reply_to)
        elif provider == "resend":
            ok = _send_via_resend(to_email, subject, text_body, html_body, reply_to)
        else:
            ok = _send_via_smtp(to_email, subject, text_body, html_body, reply_to)
        logger.info("Email sent via %s to %s (subject=%r, ok=%s)", provider, to_email, subject, ok)
        return ok
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")[:300]
        logger.error("Email HTTP error via %s to %s: %s %s", provider, to_email, exc.code, detail)
        return False
    except Exception as exc:
        logger.error("Email error via %s to %s: %s", provider, to_email, exc)
        return False


def send_waitlist_welcome_email(recipient_email: str) -> bool:
    subject = "Welcome to the Fischer Labs CamScore Early Access List!"
    text_body = (
        "Hi there,\n\n"
        "Thanks for joining the Fischer Labs CamScore early access list!\n\n"
        "You're officially on the list to be notified when CamScore v1.0 launches — "
        "bringing 60-second automated camera testing, 9-parameter optical evaluation, "
        "a 0-100% Camera Health Score, and QR-verifiable reports straight to your phone.\n\n"
        f"Explore the website: {SITE_URL}\n\n"
        "Thank you,\n"
        "Team Fischer Labs\n"
        "Kolkata, India\n"
    )
    body_html = """
      <h1 style="margin:0 0 14px 0;font-size:22px;line-height:1.25;color:#ffffff;">Thanks for joining CamScore Early Access!</h1>
      <p style="margin:0 0 14px 0;">Hi there,</p>
      <p style="margin:0 0 14px 0;">
        Thank you for joining the <strong style="color:#ffffff;">Fischer Labs CamScore</strong> early access list.
        You'll be among the first to know when <strong style="color:#5de4ff;">CamScore v1.0</strong> launches.
      </p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:18px 0;background-color:#0c1c38;border:1px solid #1e3b6d;border-radius:12px;">
        <tr>
          <td style="padding:16px 18px;font-size:13.5px;line-height:1.7;color:#cfe2ff;">
            <strong style="color:#ffffff;">What's coming with CamScore v1.0:</strong><br />
            &bull; 60-second automated live camera test<br />
            &bull; 9-parameter optical evaluation (zero lab equipment)<br />
            &bull; Transparent 0&ndash;100% Camera Health Score<br />
            &bull; Detailed reports &amp; QR-based verification certificates
          </td>
        </tr>
      </table>
      <p style="margin:0;">We're excited to have you with us on the journey.</p>
    """
    reply_to = _env("MAIL_REPLY_TO") or None
    return send_email(
        to_email=recipient_email,
        subject=subject,
        text_body=text_body,
        html_body=_wrap_html(subject, body_html),
        reply_to=reply_to,
    )


def send_contact_confirmation_email(name: str, recipient_email: str, message: str) -> bool:
    safe_name = html.escape(name)
    preview = message if len(message) <= 600 else f"{message[:597]}..."
    safe_preview = html.escape(preview).replace("\n", "<br />")

    subject = "Thanks for contacting Fischer Labs — we received your message"
    text_body = (
        f"Hi {name},\n\n"
        "Thanks for sending your message! Our team at Fischer Labs has received it "
        "and will look into it shortly.\n\n"
        "Your message:\n"
        f"{preview}\n\n"
        f"Explore our website: {SITE_URL}\n\n"
        "Thank you,\n"
        "Team Fischer Labs\n"
        "Kolkata, India\n"
    )
    body_html = f"""
      <h1 style="margin:0 0 14px 0;font-size:22px;line-height:1.25;color:#ffffff;">We received your message</h1>
      <p style="margin:0 0 14px 0;">Hi {safe_name},</p>
      <p style="margin:0 0 14px 0;">
        Thanks for sending your message! Our team at <strong style="color:#ffffff;">Fischer Labs</strong>
        will look into it and get back to you shortly.
      </p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:18px 0;background-color:#0c1c38;border-left:3px solid #1ea0ff;border-radius:8px;">
        <tr>
          <td style="padding:14px 18px;font-size:13.5px;line-height:1.6;color:#bfd5f2;">
            <div style="font-size:11px;font-weight:700;letter-spacing:0.14em;text-transform:uppercase;color:#5de4ff;margin-bottom:6px;">Your message</div>
            {safe_preview}
          </td>
        </tr>
      </table>
    """
    reply_to = _env("MAIL_REPLY_TO") or None
    return send_email(
        to_email=recipient_email,
        subject=subject,
        text_body=text_body,
        html_body=_wrap_html(subject, body_html),
        reply_to=reply_to,
    )


def send_admin_contact_alert(name: str, sender_email: str, message: str) -> bool:
    """Optional internal alert sent to ADMIN_NOTIFY_EMAIL so the team can reply directly."""
    admin_email = _env("ADMIN_NOTIFY_EMAIL")
    if not admin_email:
        return False

    safe_name = html.escape(name)
    safe_email = html.escape(sender_email)
    safe_msg = html.escape(message).replace("\n", "<br />")

    subject = f"New Fischer Labs message from {name}"
    text_body = (
        f"New contact form submission on {SITE_URL}\n\n"
        f"Name: {name}\n"
        f"Email: {sender_email}\n\n"
        f"Message:\n{message}\n"
    )
    body_html = f"""
      <h1 style="margin:0 0 14px 0;font-size:20px;color:#ffffff;">New Contact Form Message</h1>
      <p style="margin:0 0 8px 0;"><strong style="color:#5de4ff;">Name:</strong> {safe_name}</p>
      <p style="margin:0 0 16px 0;"><strong style="color:#5de4ff;">Email:</strong> <a href="mailto:{safe_email}" style="color:#a8dcff;">{safe_email}</a></p>
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#0c1c38;border:1px solid #1e3b6d;border-radius:10px;">
        <tr>
          <td style="padding:14px 18px;font-size:14px;line-height:1.65;color:#dbe7f8;">{safe_msg}</td>
        </tr>
      </table>
      <p style="margin:14px 0 0 0;font-size:12.5px;color:#8ba6c7;">Tip: hit Reply to respond directly to {safe_email}.</p>
    """
    return send_email(
        to_email=admin_email,
        subject=subject,
        text_body=text_body,
        html_body=_wrap_html(subject, body_html),
        reply_to=sender_email,
    )
