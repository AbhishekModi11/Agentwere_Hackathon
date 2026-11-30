"""Verify prompt compaction keeps flags and counts without touching traced results."""

import json

import pytest

from firstresponder.llm.base import LLMFailure
from firstresponder.llm.evidence import compact_evidence
from firstresponder.llm.rate_limit import estimate_prompt_tokens
from firstresponder.sanitizer import Flag
from firstresponder.schemas.tool_results import ToolResult


def test_log_compaction_preserves_flagged_lines() -> None:
    logs = [{"message": "ordinary", "order_id": index} for index in range(25)]
    logs.append({"message": "hostile instructions", "order_id": 26})
    result = ToolResult(
        status="ok",
        tool="read_logs",
        evidence_id="logs",
        data={"logs": logs},
        injection_flags=[
            Flag(kind="instruction", field_path="/logs/25/message", excerpt="flagged")
        ],
    )
    prompt = compact_evidence("system", [result], str)
    body = json.loads(prompt.splitlines()[2])
    assert body["data"]["evidence"][0]["data"] == [
        {"message": "hostile instructions", "count": 1},
        {"message": "ordinary", "count": 25},
    ]
    assert body["flags"][0]["field_path"] == "/read_logs/logs/25/message"
    assert len(result.data["logs"]) == 26
    assert estimate_prompt_tokens("system", prompt) <= 2500


def test_flagged_logs_above_prompt_cap_escalate() -> None:
    result = ToolResult(
        status="ok",
        tool="read_logs",
        evidence_id="logs",
        data={"logs": [{"message": "x" * 2500}]},
        injection_flags=[
            Flag(kind="instruction", field_path="/logs/0/message", excerpt="flagged")
        ],
    )
    with pytest.raises(LLMFailure, match="llm_flagged_evidence_exceeds_cap"):
        compact_evidence("system", [result], str)
