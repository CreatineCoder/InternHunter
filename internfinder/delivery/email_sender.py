"""SMTP via Gmail app password. Env: SMTP_USER, SMTP_PASSWORD, DIGEST_EMAIL_TO."""
from __future__ import annotations

import logging
import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from .digest import Digest, to_html, to_text

log = logging.getLogger(__name__)
ENV = ("SMTP_USER", "SMTP_PASSWORD", "DIGEST_EMAIL_TO")


def configured() -> bool:
    return all(os.environ.get(k) for k in ENV)


def build_message(d: Digest, sender: str, to: str) -> MIMEMultipart:
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = d.subject, sender, to
    msg.attach(MIMEText(to_text(d), "plain", "utf-8"))
    msg.attach(MIMEText(to_html(d), "html", "utf-8"))
    return msg


def send(d: Digest, host: str, port: int, smtp_factory=smtplib.SMTP_SSL) -> bool:
    if not configured():
        log.info("email: not configured (%s); skipping", ", ".join(ENV))
        return False
    user, to = os.environ["SMTP_USER"], os.environ["DIGEST_EMAIL_TO"]
    msg = build_message(d, user, to)
    with smtp_factory(host, port, timeout=30) as s:
        s.login(user, os.environ["SMTP_PASSWORD"])
        s.sendmail(user, [x.strip() for x in to.split(",")], msg.as_string())
    log.info("email: digest sent")
    return True
