"""Compact sanitized evidence at the hosted model boundary (R2.2, R5, R6.3)."""

import json
import re
from collections.abc import Callable

from pydantic import JsonValue

from firstresponder.llm.base import LLMFailure
from firstresponder.llm.rate_limit import MAX_PROMPT_TOKENS, estimate_prompt_tokens
from firstresponder.sanitizer import Flag, wrap_for_prompt
from firstresponder.schemas.tool_results import ToolResult

_LOG_PATH = re.compile(r"/logs/(\d+)(?:/|$)")
_MAX_LINES = 20


def _redact(value: JsonValue, redact: Callable[[str], str]) -> JsonValue:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [_redact(item, redact) for item in value]
    if isinstance(value, dict):
        return {redact(key): _redact(item, redact) for key, item in value.items()}
    return value


def _log_groups(
    rows: list[JsonValue],
    flags: list[Flag],
) -> list[tuple[bool, dict[str, JsonValue]]]:
    flagged_rows = {
        int(match.group(1))
        for flag in flags
        if (match := _LOG_PATH.match(flag.field_path))
    }
    groups: dict[str, tuple[bool, dict[str, JsonValue]]] = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        text = {
            key: value
            for key, value in row.items()
            if key not in {"timestamp", "order_id"}
        }
        key = json.dumps(text, sort_keys=True, ensure_ascii=True)
        flagged, entry = groups.get(key, (False, {**text, "count": 0}))
        count = entry["count"]
        assert isinstance(count, int)
        entry["count"] = count + 1
        if "timestamp" not in entry and "timestamp" in row:
            entry["timestamp"] = row["timestamp"]
        groups[key] = (flagged or index in flagged_rows, entry)
    return sorted(groups.values(), key=lambda item: not item[0])


def compact_evidence(
    system: str,
    results: list[ToolResult],
    redact: Callable[[str], str],
) -> str:
    """Retain evidence IDs, flagged log lines, and a bounded sample of other lines."""
    records: list[JsonValue] = []
    flags: list[Flag] = []
    optional_rows: list[tuple[list[JsonValue], JsonValue]] = []
    for result in results:
        if result.flags and not result.injection_flags:
            flags.extend(
                Flag(kind=kind, field_path="", excerpt="") for kind in result.flags
            )
        flags.extend(
            flag.model_copy(
                update={
                    "field_path": f"/{result.tool}{flag.field_path}",
                    "excerpt": redact(flag.excerpt),
                }
            )
            for flag in result.injection_flags
        )
        if (
            result.status != "ok"
            or not result.data
            or "error" in result.data
            or not result.evidence_id
        ):
            continue
        original = result.data
        projected: JsonValue
        if result.tool == "read_logs" and isinstance(
            rows := original.get("logs"), list
        ):
            groups = _log_groups(rows, result.injection_flags)
            kept: list[JsonValue] = [
                _redact(row, redact) for flagged, row in groups if flagged
            ]
            if len(kept) > _MAX_LINES:
                raise LLMFailure("llm_flagged_evidence_exceeds_cap")
            optional_rows.extend(
                (kept, _redact(row, redact))
                for flagged, row in groups[:_MAX_LINES]
                if not flagged
            )
            projected = kept
        elif result.tool == "get_deploy_diff":
            diff = original.get("diff")
            projected = {
                "version": _redact(original.get("version"), redact),
                "diff": redact(diff)[:240] if isinstance(diff, str) else None,
            }
        elif result.tool == "list_deploys" and isinstance(
            deploys := original.get("deploys"), list
        ):
            projected = [
                {key: _redact(row.get(key), redact) for key in ("version", "timestamp")}
                for row in deploys[:2]
                if isinstance(row, dict)
            ]
        else:
            projected = _redact(original, redact)
        records.append(
            {"id": result.evidence_id, "tool": result.tool, "data": projected}
        )

    def render() -> str:
        return wrap_for_prompt("incident_evidence", {"evidence": records}, flags)

    evidence = render()
    if estimate_prompt_tokens(system, evidence) > MAX_PROMPT_TOKENS:
        raise LLMFailure(
            "llm_flagged_evidence_exceeds_cap" if flags else "llm_prompt_too_large"
        )
    for kept, row in optional_rows:
        kept.append(row)
        candidate = render()
        if estimate_prompt_tokens(system, candidate) <= MAX_PROMPT_TOKENS:
            evidence = candidate
        else:
            kept.pop()
    return evidence
