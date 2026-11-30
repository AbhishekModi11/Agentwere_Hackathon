"""Reserve Groq request and token capacity across incident runs (R6.1, R6.3)."""

import re
from collections import deque
from dataclasses import dataclass
from math import isfinite

import httpx

_WINDOW_S = 60
_REQUESTS_PER_WINDOW = 30
_TOKENS_PER_WINDOW = 8000
MAX_PROMPT_TOKENS = 2500
MAX_COMPLETION_TOKENS = 600


def estimate_prompt_tokens(system: str, evidence: str) -> int:
    """Use UTF-8 bytes as a conservative estimate with chat framing headroom."""
    return len(system.encode()) + len(evidence.encode()) + 64


def header_seconds(value: str | None, fallback: float) -> float:
    """Read numeric seconds or Groq's composite reset durations."""
    try:
        delay = float(value or "")
    except ValueError:
        match = re.fullmatch(
            r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?", value or ""
        )
        if not match or not value:
            return fallback
        hours, minutes, seconds = (float(part or 0) for part in match.groups())
        delay = hours * 3600 + minutes * 60 + seconds
    return delay if isfinite(delay) and delay >= 0 else fallback


def header_count(headers: httpx.Headers, name: str) -> int | None:
    value = headers.get(name, "")
    return int(value) if re.fullmatch(r"[0-9]{1,12}", value) else None


@dataclass
class Reservation:
    started_at: float
    tokens: int


class RateWindow:
    """Combine a local rolling window with the provider's latest quota snapshot."""

    def __init__(self) -> None:
        self._requests: deque[Reservation] = deque()
        self._token_limit = _TOKENS_PER_WINDOW
        self._reported_tokens: int | None = None
        self._token_reset = 0.0
        self._request_reset = 0.0

    def delay(self, now: float, tokens: int) -> tuple[float, str]:
        while self._requests and self._requests[0].started_at <= now - _WINDOW_S:
            self._requests.popleft()
        if now < self._request_reset:
            return self._request_reset - now, "provider_request_quota"
        if (
            self._reported_tokens is not None
            and tokens > self._reported_tokens
            and now < self._token_reset
        ):
            return self._token_reset - now, "provider_token_quota"
        used = sum(reservation.tokens for reservation in self._requests)
        if self._requests and (
            len(self._requests) >= _REQUESTS_PER_WINDOW
            or used + tokens > self._token_limit
        ):
            return self._requests[0].started_at + _WINDOW_S - now, "rolling_window"
        return 0.0, ""

    def reserve(self, now: float, tokens: int) -> Reservation:
        reservation = Reservation(now, tokens)
        self._requests.append(reservation)
        return reservation

    def observe(self, now: float, headers: httpx.Headers) -> None:
        token_limit = header_count(headers, "x-ratelimit-limit-tokens")
        if token_limit:
            self._token_limit = min(_TOKENS_PER_WINDOW, token_limit)
        self._reported_tokens = header_count(headers, "x-ratelimit-remaining-tokens")
        self._token_reset = now + header_seconds(
            headers.get("x-ratelimit-reset-tokens"), 0
        )
        if header_count(headers, "x-ratelimit-remaining-requests") == 0:
            self._request_reset = now + header_seconds(
                headers.get("x-ratelimit-reset-requests"), 0
            )
