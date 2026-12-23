import smtplib
from email.message import EmailMessage
from datetime import datetime
from .config import settings


def send_report_email(
    to_email: str,
    pdf_bytes: bytes,
    filename: str,
    total_events: int,
    events_today: int,
) -> None:
    """
    Send an email with the PDF report as an attachment.
    Raises an exception if sending fails.
    """
    if not settings.SMTP_USER or not settings.SMTP_PASSWORD:
        raise RuntimeError(
            "SMTP is not configured — check .env (SMTP_USER / SMTP_PASSWORD)"
        )

    msg = EmailMessage()
    msg["Subject"] = f"Ambulance Report — {datetime.utcnow().strftime('%Y-%m-%d %H:%M')} UTC"
    msg["From"] = settings.SMTP_USER
    msg["To"] = to_email

    body = f"""\
Hello,

This is an automated report of ambulance pass-through events.

Summary:
- Total events: {total_events}
- Events today: {events_today}
- Generated at: {datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC

The full report is attached as a PDF.

— Ambulance AI Backend
"""
    msg.set_content(body, subtype="plain", charset="utf-8")

    msg.add_attachment(
        pdf_bytes,
        maintype="application",
        subtype="pdf",
        filename=filename,
    )

    # Gmail SMTP
    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=30) as server:
        server.starttls()
        server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
        server.send_message(msg)