"""Read the current deployment's published 60-second gauges (R2.1, R6.2)."""

import math
import re

from firstresponder.schemas.tool_args import ReadMetricsArgs
from firstresponder.schemas.tool_results import (
    MetricsOutput,
    MetricsPayload,
    ToolErrorCode,
)
from firstresponder.tools import DEMO_SERVICE, SandboxTool, error_payload

_SERIES = {
    "error_rate": "error_rate",
    "latency_p95": "latency_p95_seconds",
    "request_rate": "request_rate",
}
_SAMPLE = re.compile(
    r"([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?[ \t]+(\S+)(?:[ \t]+[+-]?[0-9]+)?"
)
_VERSION_LABEL = re.compile(r'version[ \t]*=[ \t]*"[A-Za-z0-9_-]{1,128}"')
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def gauge_value(text: str, name: str) -> float | None:
    """Accept only a single sample explicitly declared as a gauge (R6.2)."""
    declared = False
    value = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#"):
            parts = line[1:].split()
            if parts[:2] == ["TYPE", name]:
                if declared or parts != ["TYPE", name, "gauge"]:
                    raise ValueError("Invalid gauge declaration")
                declared = True
        if not line or line.startswith("#"):
            continue
        match = _SAMPLE.fullmatch(line)
        if match is None:
            raise ValueError("Malformed sample")
        metric, labels, sample = match.groups()
        if metric != name:
            float(sample)
            continue
        if (
            not declared
            or value is not None
            or _VERSION_LABEL.fullmatch((labels or "").strip()) is None
            or _NUMBER.fullmatch(sample) is None
        ):
            raise ValueError("Invalid gauge sample")
        value = float(sample)
        if (
            not math.isfinite(value)
            or value < 0
            or (name == "error_rate" and value > 1)
        ):
            raise ValueError("Gauge out of range")
    return value


class ReadMetrics(SandboxTool):
    name = "read_metrics"
    output_model = MetricsOutput

    async def run(self, args: dict[str, object]) -> dict[str, object]:
        query = ReadMetricsArgs.model_validate(args)
        if query.service != DEMO_SERVICE:
            return error_payload(ToolErrorCode.INVALID_ARGUMENT)
        if query.window_minutes != 1:
            return error_payload(ToolErrorCode.UNSUPPORTED_WINDOW)
        body = await self.get("/metrics")
        if isinstance(body, dict):
            return body
        try:
            value = gauge_value(body.decode("utf-8"), _SERIES[query.metric])
        except ValueError:
            return {}
        return MetricsPayload(
            metric=query.metric,
            window_minutes=1,
            value=value,
            truncated=False,
        ).model_dump(mode="json")
