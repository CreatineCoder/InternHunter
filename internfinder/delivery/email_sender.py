"""SMTP via Gmail app password. Env: SMTP_USER, SMTP_PASSWORD, DIGEST_EMAIL_TO."""
from __future__ import annotations

import logging
import os
import re
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from .digest import Digest, to_html, to_text

log = logging.getLogger(__name__)
ENV = ("SMTP_USER", "SMTP_PASSWORD", "DIGEST_EMAIL_TO")


def configured() -> bool:
    return all(os.environ.get(k) for k in ENV)


ADDRESS = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")  # domain must have a dot + TLD


def valid_address(addr: str) -> bool:
    return bool(ADDRESS.match(addr))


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
    user, to = os.environ["SMTP_USER"].strip(), os.environ["DIGEST_EMAIL_TO"].strip()
    rcpts = [x.strip() for x in to.split(",") if x.strip()]
    for addr in [user, *rcpts]:
        if not valid_address(addr):
            raise ValueError(f"invalid email address {addr!r} (check SMTP_USER / "
                             f"DIGEST_EMAIL_TO secrets, e.g. missing '.com')")
    msg = build_message(d, user, ", ".join(rcpts))
    with smtp_factory(host, port, timeout=30) as s:
        s.login(user, os.environ["SMTP_PASSWORD"].replace(" ", ""))
        s.sendmail(user, rcpts, msg.as_string())
    log.info("email: digest sent")
    return True
