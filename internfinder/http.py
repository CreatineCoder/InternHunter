"""Shared HTTP layer: one client, browser UA, retries with backoff, per-host rate limiting.
All collectors MUST go through `get_client()`."""
from __future__ import annotations

import logging
import threading
import time
from urllib.parse import urlparse

import httpx
from tenacity import (
    retry,
    retry_if_exception,
    retry_if_result,
    stop_after_attempt,
    wait_exponential,
)

from .config import HttpConfig

log = logging.getLogger(__name__)

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en;q=0.9",
}
RETRY_STATUSES = {429, 500, 502, 503, 504}


class RateLimiter:
    def __init__(self, default_interval: float, per_host: dict[str, float]):
        self.default = default_interval
        self.per_host = per_host
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def interval_for(self, host: str) -> float:
        return self.per_host.get(host, self.default)

    def wait(self, host: str) -> None:
        with self._lock:
            last = self._last.get(host)
            interval = self.interval_for(host)
            if last is not None:
                # loop: on Windows sleep() can return a few ms early (coarse timer)
                while (remaining := interval - (time.monotonic() - last)) > 0:
                    time.sleep(remaining)
            self._last[host] = time.monotonic()


class PoliteClient:
    """Thin wrapper over httpx.Client adding rate limiting and retries."""

    def __init__(self, cfg: HttpConfig, transport: httpx.BaseTransport | None = None):
        self.cfg = cfg
        self.limiter = RateLimiter(cfg.default_min_interval_seconds,
                                   cfg.per_host_min_interval_seconds)
        self.client = httpx.Client(headers=DEFAULT_HEADERS, timeout=cfg.timeout_seconds,
                                   follow_redirects=True, transport=transport)
        self._request = retry(
            reraise=True,
            stop=stop_after_attempt(cfg.max_retries),
            wait=wait_exponential(multiplier=1, min=1, max=30),
            retry=(retry_if_result(lambda r: r.status_code in RETRY_STATUSES)
                   | retry_if_exception(lambda e: isinstance(e, httpx.TransportError))),
            retry_error_callback=lambda state: state.outcome.result(),
        )(self._do)

    def _do(self, method: str, url: str, **kw) -> httpx.Response:
        self.limiter.wait(urlparse(url).netloc)
        return self.client.request(method, url, **kw)

    def request(self, method: str, url: str, **kw) -> httpx.Response:
        return self._request(method, url, **kw)

    def get(self, url: str, **kw) -> httpx.Response:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw) -> httpx.Response:
        return self.request("POST", url, **kw)

    def close(self) -> None:
        self.client.close()


_client: PoliteClient | None = None


def get_client(cfg: HttpConfig) -> PoliteClient:
    global _client
    if _client is None:
        _client = PoliteClient(cfg)
    return _client


def set_client(client: PoliteClient | None) -> None:
    """Testing hook."""
    global _client
    _client = client
