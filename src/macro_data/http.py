"""HTTP client: honest User-Agent, per-provider rate limit, backoff on 429/5xx (plan Task 7)."""

from __future__ import annotations

import json
import logging
import re
import time as _time
from collections.abc import Callable, Mapping
from email.utils import parsedate_to_datetime

import httpx

from macro_data import __version__

__all__ = ["USER_AGENT", "HttpError", "RateLimitedClient", "client"]

USER_AGENT = f"myopenfund-macro-data/{__version__} (+https://github.com/MyOpenFund/macro-data)"
MAX_ATTEMPTS = 5
BACKOFF_BASE_S = 2.0
BACKOFF_MAX_S = 120.0
TIMEOUT_S = 60.0
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})

# httpx and httpcore log every request URL at INFO/DEBUG; a key passed as a query parameter
# (FRED) would reach any log a host application configures. Keep them at WARNING.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)


class HttpError(RuntimeError):
    """A request failed after every retry (or with a non-retryable status)."""

    def __init__(self, message: str, status: int | None = None, detail: str | None = None):
        super().__init__(message)
        self.status = status
        self.detail = detail


DETAIL_MAX_CHARS = 300
_KEY_PARAM = re.compile(r"(api_key|apikey|key|token)=[^\s&;,]+", re.IGNORECASE)


def _detail(resp: httpx.Response, params: Mapping[str, str] | None) -> str | None:
    """The provider's error text (a JSON ``error_message``, else the body's start), with
    every secret query value and any ``api_key=...`` scrubbed."""
    try:
        doc = json.loads(resp.content)
        text = doc.get("error_message") if isinstance(doc, dict) else None
    except ValueError:
        text = None
    if not isinstance(text, str):
        text = resp.content[: DETAIL_MAX_CHARS * 4].decode("utf-8", "replace")
    text = " ".join(text.split())[:DETAIL_MAX_CHARS]
    for name, value in (params or {}).items():
        if value and name.lower() in ("api_key", "apikey", "key", "token") and len(value) >= 4:
            text = text.replace(value, "<redacted>")
    text = _KEY_PARAM.sub(lambda m: f"{m.group(1)}=<redacted>", text)
    return text or None


def _retry_after(value: str | None, now: float) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - now)
    except (TypeError, ValueError):
        return None


class RateLimitedClient:
    """GET with at most ``rate_per_min`` requests a minute, retrying 429 and 5xx."""

    def __init__(
        self,
        source_code: str,
        *,
        rate_per_min: int,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = _time.monotonic,
        sleep: Callable[[float], None] = _time.sleep,
        wall: Callable[[], float] = _time.time,
        user_agent: str | None = None,
    ) -> None:
        if rate_per_min <= 0:
            raise ValueError("rate_per_min must be positive")
        self.source_code = source_code
        self.interval = 60.0 / rate_per_min
        self._clock, self._sleep, self._wall = clock, sleep, wall
        self._next = None
        self._http = httpx.Client(
            transport=transport,
            # a provider that asks scripted clients for a contact (BLS) gets the operator's one
            headers={"User-Agent": user_agent or USER_AGENT},
            timeout=TIMEOUT_S,
            follow_redirects=True,
        )

    def _wait_turn(self) -> None:
        now = self._clock()
        if self._next is not None and now < self._next:
            self._sleep(self._next - now)
            now = self._next
        self._next = now + self.interval

    def get(
        self,
        url: str,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        last = None
        for attempt in range(MAX_ATTEMPTS):
            self._wait_turn()
            try:
                resp = self._http.get(url, params=params, headers=headers)
            except httpx.TransportError as exc:
                last = f"{type(exc).__name__}"
                delay = None
            else:
                if resp.status_code < 400:
                    return resp
                if resp.status_code not in RETRY_STATUSES:
                    detail = _detail(resp, params)
                    msg = f"{self.source_code}: HTTP {resp.status_code}"
                    raise HttpError(f"{msg}: {detail}" if detail else msg, resp.status_code, detail)
                last = f"HTTP {resp.status_code}"
                delay = _retry_after(resp.headers.get("Retry-After"), self._wall())
            if attempt == MAX_ATTEMPTS - 1:
                break
            if delay is None:
                delay = min(BACKOFF_MAX_S, BACKOFF_BASE_S * 2**attempt)
            self._sleep(delay)
        status = int(last.split()[1]) if last and last.startswith("HTTP") else None
        raise HttpError(
            f"{self.source_code}: gave up after {MAX_ATTEMPTS} attempts ({last})", status
        )

    def close(self) -> None:
        self._http.close()


def client(
    source_code: str,
    *,
    rate_per_min: int,
    transport: httpx.BaseTransport | None = None,
    user_agent: str | None = None,
) -> RateLimitedClient:
    return RateLimitedClient(
        source_code, rate_per_min=rate_per_min, transport=transport, user_agent=user_agent
    )
