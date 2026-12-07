"""Outgoing mail over SMTP (Gmail with an App Password, or any other server).

Used only for sign-in codes (login_guard.py). The settings live in the database and are
entered by the owner in the admin panel; the password is write-only there and never
returned or logged.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from . import branding
from .db import Database

log = logging.getLogger("mailer")

TIMEOUT = 20


class MailError(Exception):
    """The message was not handed to the mail server. The text is safe to show the owner."""


def _settings(db: Database) -> dict:
    s = db.get_settings()
    user = (s.get("smtp_user") or "").strip()
    try:
        port = int((s.get("smtp_port") or "587").strip())
    except ValueError:
        port = 587
    return {"host": (s.get("smtp_host") or "").strip(), "port": port, "user": user,
            "password": s.get("smtp_password") or "",
            "from": (s.get("smtp_from") or "").strip() or user}


def configured(db: Database) -> bool:
    c = _settings(db)
    return bool(c["host"] and c["user"] and c["password"] and c["from"])


def send(db: Database, to: str, subject: str, text: str) -> None:
    """Sends a plain-text message. Blocking: call it from a thread. Raises MailError."""
    c = _settings(db)
    if not (c["host"] and c["user"] and c["password"] and c["from"]):
        raise MailError("mail sender is not set up")
    msg = EmailMessage()
    msg["From"] = formataddr((branding.BRAND_NAME, c["from"]))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=c["from"].rsplit("@", 1)[-1] or None)
    msg.set_content(text)
    context = ssl.create_default_context()
    try:
        if c["port"] == 465:
            with smtplib.SMTP_SSL(c["host"], c["port"], timeout=TIMEOUT, context=context) as s:
                s.login(c["user"], c["password"])
                s.send_message(msg)
        else:
            with smtplib.SMTP(c["host"], c["port"], timeout=TIMEOUT) as s:
                s.starttls(context=context)
                s.login(c["user"], c["password"])
                s.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        log.warning("mail not sent: the server refused the login (%s)", e.smtp_code)
        raise MailError("the mail server refused the login: check the user and the App Password") from None
    except (smtplib.SMTPException, OSError) as e:
        log.warning("mail not sent: %s", type(e).__name__)
        raise MailError(f"the mail server could not be reached or refused the message ({type(e).__name__})") from None
