import smtplib
from email.message import EmailMessage
from typing import Optional

from .config import settings
from .logging_config import logger


def send_alert_email(
    subject: str,
    body: str,
    to_email: Optional[str] = None,
) -> bool:
    """Send an operational alert email to admin. Returns True if sent, False if skipped/failed."""
    recipient = to_email or settings.ADMIN_EMAIL
    if not recipient or not settings.SMTP_USER or not settings.SMTP_PASSWORD:
        logger.warning("Skipping admin alert email (%s): SMTP or ADMIN_EMAIL not configured", subject)
        return False

    msg = EmailMessage()
    msg["Subject"] = f"[Ambulance AI Alert] {subject}"
    msg["From"] = settings.SMTP_USER
    msg["To"] = recipient
    msg.set_content(body, subtype="plain", charset="utf-8")

    try:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15) as server:
            server.starttls()
            server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            server.send_message(msg)
        logger.info("Admin alert email sent: %s", subject)
        return True
    except Exception as exc:
        logger.error("Failed to send admin alert email (%s): %s", subject, type(exc).__name__)
        return False
