"""Telegram bot delivery. Env: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID."""
from __future__ import annotations

import logging
import os

import httpx

from .digest import Digest, to_text

log = logging.getLogger(__name__)
ENV = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")
API = "https://api.telegram.org/bot{token}/sendMessage"
LIMIT = 4000  # Telegram max is 4096 chars per message


def configured() -> bool:
    return all(os.environ.get(k) for k in ENV)


def chunks(text: str, limit: int = LIMIT) -> list[str]:
    out, cur = [], ""
    for block in text.split("\n"):
        while len(block) > limit:
            out.append(block[:limit])
            block = block[limit:]
        if len(cur) + len(block) + 1 > limit:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n{block}" if cur else block
    if cur:
        out.append(cur)
    return out


def send(d: Digest, client: httpx.Client | None = None) -> bool:
    if not configured():
        log.info("telegram: not configured (%s); skipping", ", ".join(ENV))
        return False
    c = client or httpx.Client(timeout=30)
    url = API.format(token=os.environ["TELEGRAM_BOT_TOKEN"])
    for part in chunks(to_text(d)):
        r = c.post(url, json={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": part,
                              "disable_web_page_preview": True})
        r.raise_for_status()
    log.info("telegram: digest sent")
    return True
