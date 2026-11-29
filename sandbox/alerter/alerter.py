"""Poll the sandbox error-rate gauge and submit alert webhooks (R1.1)."""

import asyncio
import logging
import math
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic

import httpx

LOG = logging.getLogger("firstresponder.alerter")
_POLL_SECONDS = 2
_REQUIRED_SAMPLES = 3
_METRICS_WINDOW_SECONDS = 60
_GAUGE = re.compile(r"^error_rate(?:\{[^\n]*\})?\s+(\S+)(?:\s+\d+)?$", re.MULTILINE)


def error_rate(metrics: str) -> float | None:
    """Extract the sandbox's single active deployment gauge (R1.1)."""
    matches = _GAUGE.findall(metrics)
    if len(matches) != 1:
        return None
    try:
        value = float(matches[0])
    except ValueError:
        return None
    return value if 0 <= value <= 1 else None


@dataclass
class AlertTrigger:
    """Track a consecutive breach and rate-limit POST attempts (R1.1)."""

    threshold: float = 0.25
    cooldown: float = 60
    consecutive: int = 0
    next_alert_at: float = 0

    def ready(self, value: float | None, now: float) -> bool:
        """Ignore absent gauges and restart the streak on a low sample (R1.1)."""
        if value is None:
            return False
        self.consecutive = (
            min(self.consecutive + 1, _REQUIRED_SAMPLES)
            if value >= self.threshold
            else 0
        )
        if self.consecutive < _REQUIRED_SAMPLES or now < self.next_alert_at:
            return False
        self.next_alert_at = now + self.cooldown
        return True


async def poll(
    client: httpx.AsyncClient,
    metrics_url: str,
    intake_url: str,
    token: str,
    trigger: AlertTrigger,
) -> None:
    """Read the real gauge and POST one bounded alert attempt (R1.1)."""
    try:
        metrics = await client.get(metrics_url)
        metrics.raise_for_status()
    except httpx.HTTPError:
        LOG.warning("Could not read sandbox metrics")
        return
    value = error_rate(metrics.text)
    if value is None or not trigger.ready(value, monotonic()):
        return
    try:
        response = await client.post(
            intake_url,
            headers={"X-Alert-Token": token},
            json={
                "service": "demo-service",
                "metric": "error_rate",
                "value": value,
                "threshold": trigger.threshold,
                "window_seconds": _METRICS_WINDOW_SECONDS,
                "fired_at": datetime.now(UTC).isoformat(),
                "source": "alerter",
            },
        )
        response.raise_for_status()
    except httpx.HTTPError:
        LOG.warning("Sandbox alert webhook failed")
        return
    LOG.info("Sandbox alert webhook returned HTTP %d", response.status_code)


async def run() -> None:
    """Run the sandbox polling loop with bounded HTTP calls (R1.1)."""
    token = os.environ.get("ALERT_WEBHOOK_TOKEN")
    if not token:
        raise SystemExit("Set ALERT_WEBHOOK_TOKEN before starting the alerter")
    metrics_url = os.getenv("METRICS_URL", "http://demo-service:8000/metrics")
    intake_url = os.getenv("INTAKE_URL", "http://host.docker.internal:8080/alert")
    threshold = float(os.getenv("ALERTER_THRESHOLD", "0.25"))
    cooldown = float(os.getenv("ALERTER_COOLDOWN_SECONDS", "60"))
    if not 0 < threshold <= 1 or not math.isfinite(cooldown) or cooldown <= 0:
        raise SystemExit("Invalid alerter threshold or cooldown")
    trigger = AlertTrigger(threshold, cooldown)
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        while True:
            started = monotonic()
            await poll(client, metrics_url, intake_url, token, trigger)
            await asyncio.sleep(max(0, _POLL_SECONDS - (monotonic() - started)))


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    LOG.setLevel(logging.INFO)
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
