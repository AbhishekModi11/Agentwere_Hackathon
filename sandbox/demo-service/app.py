"""R11.1: Serve a reproducible deployment incident and real request metrics."""

import json
import os
import random
from collections import deque
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from fastapi import FastAPI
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
        self.samples: deque[tuple[float, bool]] = deque()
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
        if len(self.samples) >= MIN_REQUESTS:
            value = sum(failed for _, failed in self.samples) / len(self.samples)
            gauge = GaugeMetricFamily(
                "error_rate",
                "Fraction of failed work requests in active deployment",
                labels=["version"],
            )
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
    deployment.samples.append((finished, status == 500))
    return JSONResponse(payload, status_code=status)


@app.get("/metrics")
async def metrics() -> Response:
    return Response(
        generate_latest(registry), headers={"Content-Type": CONTENT_TYPE_LATEST}
    )
