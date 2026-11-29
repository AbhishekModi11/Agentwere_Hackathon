"""R11.1: Serve a reproducible deployment incident and real request metrics."""

import json
import math
import os
import random
import re
from collections import deque
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)
from prometheus_client.core import GaugeMetricFamily

DATA = Path("/data")
VERSION_FILE = DATA / "current_version"
LOG_FILE = DATA / "logs" / "app.log"
SURCHARGE_CENTS = {"v1": "250", "v2": "2.50"}
WINDOW_SECONDS = 60
MIN_REQUESTS = 20


class Deployment:
    """R11.1: Track requests belonging to the currently observed activation."""

    def __init__(self) -> None:
        self.read_after = 0.0
        self.identity: tuple[int, int] | None = None
        self.version = ""
        self.activated_at = 0.0
        self.samples: deque[tuple[float, bool, float]] = deque()
        self.random = random.Random(42)

    def current(self, now: float) -> str:
        if now >= self.read_after:
            with VERSION_FILE.open(encoding="utf-8") as version_file:
                version = version_file.read().strip()
                metadata = os.fstat(version_file.fileno())
            identity = (metadata.st_ino, metadata.st_mtime_ns)
            if identity != self.identity:
                self.identity = identity
                self.version = version
                self.activated_at = now
                self.random.seed(42)
            self.read_after = now + 1
        return self.version

    def expire(self, now: float) -> None:
        while self.samples and (
            self.samples[0][0] < self.activated_at
            or self.samples[0][0] <= now - WINDOW_SECONDS
        ):
            self.samples.popleft()

    def collect(self) -> Iterator[GaugeMetricFamily]:
        """Use up to 60 seconds of real work since the observed activation."""
        now = monotonic()
        version = self.current(now)
        self.expire(now)
        count = len(self.samples)
        if count < MIN_REQUESTS:
            return
        durations = sorted(duration for _, _, duration in self.samples)
        values = (
            (
                "error_rate",
                "Fraction of failed work requests",
                sum(failed for _, failed, _ in self.samples) / count,
            ),
            (
                "latency_p95_seconds",
                "95th percentile work latency",
                durations[math.ceil(0.95 * count) - 1],
            ),
            ("request_rate", "Work requests per second", count / WINDOW_SECONDS),
        )
        for name, description, value in values:
            gauge = GaugeMetricFamily(name, description, labels=["version"])
            gauge.add_metric([version], value)
            yield gauge


deployment = Deployment()
registry = CollectorRegistry()
registry.register(deployment)
requests = Counter("work_requests", "Work requests", ["version"], registry=registry)
errors = Counter("work_errors", "Failed work requests", ["version"], registry=registry)
latency = Histogram(
    "work_latency_seconds", "Work latency", ["version"], registry=registry
)
for registered_version in SURCHARGE_CENTS:
    requests.labels(registered_version)
    errors.labels(registered_version)
    latency.labels(registered_version)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """R11.1: Initialize local state and retain deployments across restarts."""
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    LOG_FILE.touch(exist_ok=True)
    deploys = DATA / "deploys.json"
    if not deploys.exists():
        deploys.write_bytes(Path(__file__).with_name("deploys.json").read_bytes())
    if not VERSION_FILE.exists():
        VERSION_FILE.write_text("v1\n", encoding="utf-8")
    yield


app = FastAPI(lifespan=lifespan)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"version": deployment.current(monotonic())}


@app.get("/work")
async def work(order_id: int = 0) -> JSONResponse:
    start = monotonic()
    version = deployment.current(start)
    status = 200
    payload: dict[str, str | int] = {"version": version, "shipping_cents": 500}
    log = {
        "timestamp": datetime.now(UTC).isoformat(),
        "version": version,
        "event": "work",
        "order_id": order_id,
    }
    try:
        if deployment.random.random() < 0.4:
            payload["shipping_cents"] = 500 + int(SURCHARGE_CENTS[version])
    except ValueError:
        status = 500
        payload = {"version": version, "error": "ConfigError"}
        log.update(
            event="ConfigError", message="EXPRESS_SURCHARGE_CENTS must be an integer"
        )
    with LOG_FILE.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({**log, "status": status}) + "\n")
    finished = monotonic()
    requests.labels(version).inc()
    if status == 500:
        errors.labels(version).inc()
    latency.labels(version).observe(finished - start)
    deployment.expire(finished)
    deployment.samples.append((finished, status == 500, finished - start))
    return JSONResponse(payload, status_code=status)


@app.get("/metrics")
async def metrics() -> Response:
    return Response(
        generate_latest(registry), headers={"Content-Type": CONTENT_TYPE_LATEST}
    )


# Leave room for the gateway's evidence wrapper and JSONL metadata.
OPS_RESPONSE_BYTES = 6 * 1024
LOG_SCAN_BYTES = 512 * 1024
DEPLOYS_SCAN_BYTES = 128 * 1024
LogLevel = Literal["debug", "info", "warn", "error"]


def capped_records(
    key: str,
    rows: list[dict[str, object]],
    *,
    truncated: bool = False,
) -> JSONResponse:
    """Keep complete entries and report omissions due to the byte cap (R2.1)."""
    kept: list[dict[str, object]] = []
    for row in rows:
        kept.append(row)
        if len(JSONResponse({key: kept, "truncated": False}).body) > OPS_RESPONSE_BYTES:
            kept.pop()
            truncated = True
            break
    return JSONResponse({key: kept, "truncated": truncated})


def read_log_tail() -> tuple[list[bytes], bool]:
    """Read a bounded snapshot without a partial leading record (R2.1)."""
    with LOG_FILE.open("rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        start = max(0, size - LOG_SCAN_BYTES)
        handle.seek(max(0, start - 1))
        raw = handle.read(size - max(0, start - 1))
    if start and not raw.startswith(b"\n"):
        raw = raw.partition(b"\n")[2]
    if not raw.endswith(b"\n"):
        raw = raw.rpartition(b"\n")[0]
    return raw.splitlines(), start > 0


@app.get("/ops/logs")
def ops_logs(
    since_minutes: Annotated[int, Query(ge=1, le=60)],
    limit: Annotated[int, Query(ge=1, le=500)],
    level: LogLevel | None = None,
) -> JSONResponse:
    """Return newest matching parsed log lines without changing their content (R2.1)."""
    try:
        lines, truncated = read_log_tail()
    except FileNotFoundError:
        return JSONResponse({}, status_code=404)

    cutoff = datetime.now(UTC) - timedelta(minutes=since_minutes)
    rows: list[dict[str, object]] = []
    try:
        for line in reversed(lines):
            row = json.loads(line)
            timestamp = datetime.fromisoformat(row["timestamp"])
            if timestamp.utcoffset() is None:
                raise ValueError("Expected a timestamp with a UTC offset")
            status = row["status"]
            if type(status) is not int:
                raise TypeError("Invalid status")
            if not 100 <= status <= 599:
                raise ValueError("Status outside HTTP range")
            actual_level = row.get(
                "level",
                "error" if status >= 500 else "warn" if status >= 400 else "info",
            )
            if actual_level == "warning":
                actual_level = "warn"
            if timestamp >= cutoff and (level is None or level == actual_level):
                rows.append(row)
                if len(rows) == limit:
                    break
        return capped_records("logs", rows, truncated=truncated)
    except (KeyError, TypeError, ValueError):
        return JSONResponse({}, status_code=422)


def read_deploys() -> list[dict[str, object]]:
    """Load the bounded sandbox deployment manifest (R2.1)."""
    with (DATA / "deploys.json").open("rb") as handle:
        raw = handle.read(DEPLOYS_SCAN_BYTES + 1)
    if len(raw) > DEPLOYS_SCAN_BYTES:
        raise OverflowError("Deployment manifest exceeds scan budget")
    deploys = json.loads(raw)
    if not isinstance(deploys, list) or any(
        not isinstance(row, dict) for row in deploys
    ):
        raise ValueError("Invalid deployment manifest")
    return deploys


@app.get("/ops/deploys")
def ops_deploys(limit: Annotated[int, Query(ge=1, le=20)]) -> JSONResponse:
    """Return the newest registered deployments with their metadata (R2.1)."""
    try:
        rows = read_deploys()
        rows = sorted(
            rows, key=lambda row: datetime.fromisoformat(row["timestamp"]), reverse=True
        )
        fields = ("version", "timestamp", "author", "commit_message")
        return capped_records(
            "deploys", [{key: row[key] for key in fields} for row in rows[:limit]]
        )
    except FileNotFoundError:
        return JSONResponse({}, status_code=404)
    except OverflowError:
        return JSONResponse({"error": "response_too_large", "truncated": True})
    except (KeyError, TypeError, ValueError):
        return JSONResponse({}, status_code=422)


@app.get("/ops/deploys/{version}/diff")
def ops_deploy_diff(version: str) -> JSONResponse:
    """Return a registered deployment's textual diff within the byte cap (R2.1)."""
    if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", version) is None:
        return JSONResponse({}, status_code=404)
    try:
        diff = next(row["diff"] for row in read_deploys() if row["version"] == version)
        if not isinstance(diff, str):
            raise TypeError("Invalid deployment diff")
        response = JSONResponse({"version": version, "diff": diff, "truncated": False})
        if len(response.body) <= OPS_RESPONSE_BYTES:
            return response
        # Find the longest whole-character prefix whose serialized payload fits.
        low, high = 0, len(diff)
        while low < high:
            mid = (low + high + 1) // 2
            candidate = JSONResponse(
                {"version": version, "diff": diff[:mid], "truncated": True}
            )
            if len(candidate.body) <= OPS_RESPONSE_BYTES:
                low = mid
            else:
                high = mid - 1
        return JSONResponse({"version": version, "diff": diff[:low], "truncated": True})
    except (FileNotFoundError, StopIteration):
        return JSONResponse({}, status_code=404)
    except OverflowError:
        return JSONResponse({"error": "response_too_large", "truncated": True})
    except (KeyError, TypeError, ValueError):
        return JSONResponse({}, status_code=422)
