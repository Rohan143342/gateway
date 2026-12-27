"""Transactional email delivery and disposable-email anti-farming checks."""

from __future__ import annotations

import asyncio
import logging
import smtplib
from email.message import EmailMessage
from typing import List, Protocol

from app.config import Settings

logger = logging.getLogger("gateway.email")

# High-abuse disposable domains blocked during public signup to prevent free-credit/trial farming
DISPOSABLE_EMAIL_DOMAINS = frozenset(
    {
        "mailinator.com",
        "guerrillamail.com",
        "10minutemail.com",
        "temp-mail.org",
        "tempmail.com",
        "yopmail.com",
        "trashmail.com",
        "getnada.com",
        "dispostable.com",
        "sharklasers.com",
    }
)


def is_disposable_email(email: str) -> bool:
    if "@" not in email:
        return True
    domain = email.rsplit("@", 1)[1].strip().lower()
    return domain in DISPOSABLE_EMAIL_DOMAINS


class EmailSender(Protocol):
    async def send(self, to_email: str, subject: str, text_body: str) -> None: ...


class RecordingEmailSender:
    """Dev/test email sender that avoids SMTP network calls and records messages safely in memory."""

    def __init__(self) -> None:
        self.sent: List[dict[str, str]] = []

    async def send(self, to_email: str, subject: str, text_body: str) -> None:
        self.sent.append({"to": to_email, "subject": subject, "body": text_body})
        logger.info("Dev email queued for %s (%s)", to_email, subject)


class SMTPEmailSender:
    """Production SMTP email sender (STARTTLS)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def send(self, to_email: str, subject: str, text_body: str) -> None:
        msg = EmailMessage()
        msg["From"] = self.settings.smtp_from_email
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.set_content(text_body)

        await asyncio.to_thread(self._send_sync, msg)

    def _send_sync(self, message: EmailMessage) -> None:
        with smtplib.SMTP(self.settings.smtp_host, self.settings.smtp_port, timeout=10) as smtp:
            if self.settings.smtp_starttls:
                smtp.starttls()
            if self.settings.smtp_user and self.settings.smtp_password:
                smtp.login(self.settings.smtp_user, self.settings.smtp_password)
            smtp.send_message(message)
