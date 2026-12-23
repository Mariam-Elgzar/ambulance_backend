from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from .. import models
from ..config import settings
from ..email_utils import send_alert_email
from ..logging_config import logger
from ..realtime import ai_monitor


def log_system_event(
    db: Session,
    level: str,
    category: str,
    message: str,
    details: Optional[str] = None,
    notify_admin: bool = False,
) -> models.SystemLog:
    """Persist a system event and optionally notify the admin with cooldown protection."""
    now = models.utcnow()
    notified = False

    if notify_admin:
        last_sent = ai_monitor.last_alert_sent_at
        can_send = (
            last_sent is None
            or (now - last_sent).total_seconds() >= settings.ALERT_EMAIL_COOLDOWN_SECONDS
        )
        if can_send:
            body = (
                f"Severity: {level}\n"
                f"Category: {category}\n"
                f"Time (UTC): {now.isoformat()}\n"
                f"Message: {message}\n"
            )
            if details:
                body += f"\nDetails:\n{details}\n"
            notified = send_alert_email(subject=f"{level}: {category}", body=body)
            if notified:
                ai_monitor.last_alert_sent_at = now

    entry = models.SystemLog(
        level=level,
        category=category,
        message=message,
        details=details,
        notified_admin=notified,
        created_at=now,
    )
    db.add(entry)
    db.flush()
    logger.log(
        getattr(__import__("logging"), level.upper(), 20),
        "[%s] %s",
        category,
        message,
    )
    return entry
