"""Keyword matching shared by normalize / filters / scorer."""
from __future__ import annotations

import re
from functools import lru_cache


@lru_cache(maxsize=4096)
def kw_pattern(kw: str) -> re.Pattern:
    """Whole-word match that tolerates simple plural/-ship suffixes:
    'product intern' matches 'Product Internship'; 'staff' does NOT match 'staffing'."""
    kw = kw.lower().replace("’", "'")
    return re.compile(r"(?<![\w])" + re.escape(kw) + r"(?:s|ship|ships)?(?![\w])")


def clean(text: str | None) -> str:
    return (text or "").lower().replace("’", "'")


def find_kw(text: str | None, keywords) -> str | None:
    t = clean(text)
    for kw in keywords:
        if kw_pattern(kw).search(t):
            return kw
    return None
