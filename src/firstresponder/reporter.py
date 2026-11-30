"""Reconstruct incident postmortems and publish summaries to the mock channel (R10)."""

import asyncio
import re
from dataclasses import dataclass
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile

from firstresponder.gateway import Gateway
from firstresponder.killswitch import KillSwitch
from firstresponder.schemas.tool_args import RunContext, ToolCall
from firstresponder.state import RunState
from firstresponder.trace import TraceWriter

_TERMINAL = {RunState.RESOLVED, RunState.ESCALATED, RunState.KILLED, RunState.FAILED}


def _text(value: object) -> str:
    return re.sub(
        r"([\\`*_\[\]()|])", r"\\\1", escape(" ".join(str(value).split())[:180])
    )


@dataclass(frozen=True)
class Report:
    markdown: str
    summary: str
    state: RunState


class Reporter:
    """Use the persisted trace as the sole source for the draft and summary (R9.2)."""

    def __init__(self, source: Path, directory: Path, trace: TraceWriter) -> None:
        self.source = source
        self.directory = directory
        self.trace = trace

    def reconstruct(self, run_id: str) -> Report:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
            raise ValueError("Invalid report run ID")
        events = TraceWriter.read(self.source, run_id)
        final = next(
            (event for event in reversed(events) if event.type == "run_ended"), None
        )
        if final is None or final.state not in _TERMINAL:
            raise ValueError("Missing terminal run state")

        lines = [f"# Incident {run_id}", "", "## Timeline", ""]
        for event in events:
            labels = (event.type, event.state, event.tool, event.status, event.reason)
            description = " · ".join(_text(label) for label in labels if label)
            lines.append(f"- {event.ts.isoformat()} · #{event.seq} · {description}")

        verified = next(
            (
                event
                for event in reversed(events)
                if event.reason == "hypothesis_verified"
            ),
            None,
        )
        cause = "The trace does not establish a verified cause."
        if verified is not None and verified.args:
            evidence = verified.args.get("evidence_ids")
            refs = (
                ", ".join(_text(ref) for ref in evidence if isinstance(ref, str))
                if isinstance(evidence, list)
                else ""
            )
            version = _text(verified.args.get("version", "unknown"))
            cause = f"The deployment of {version} introduced a configuration error."
            if refs:
                cause += f" Evidence IDs {refs}."
        lines.extend(
            ("", "## Likely cause", "", cause, "", "## Action and approval", "")
        )

        action = "No remediation tool was started."
        approval = "No approval was recorded."
        for event in events:
            if event.type == "policy_auto_approved":
                approval = "Auto-approved under R4.7."
            elif event.type == "approval_granted":
                approval = "Human approval granted."
            elif event.type == "approval_denied":
                approval = "Human approval denied."
            elif event.type == "approval_expired":
                approval = "The human approval request expired."
            if event.tool in {"rollback", "restart"}:
                if event.type == "tool_call":
                    target = (event.args or {}).get("to_version")
                    action = f"Started {_text(event.tool)}"
                    if target is not None:
                        action += f" to {_text(target)}"
                    action += "."
                elif event.type == "tool_result" and event.status in {
                    "ok",
                    "failed",
                    "killed",
                }:
                    action += f" Tool result {_text(event.status)}."
        lines.extend(
            (
                action,
                approval,
                "",
                "## Outcome",
                "",
                f"{final.state} · {_text(final.reason or 'No reason recorded')}",
            )
        )
        question = {
            RunState.RESOLVED: "Which configuration checks could prevent a recurrence?",
            RunState.ESCALATED: "Which evidence or control decision is needed to proceed?",
            RunState.KILLED: "What is the current service state after the stop?",
            RunState.FAILED: "Where did the run fail and what state did it leave behind?",
        }[final.state]
        lines.extend(("", "## Open questions", "", f"- {question}", "", "## Flags", ""))
        flags = sorted({flag for event in events for flag in (event.flags or [])})
        lines.append(", ".join(map(_text, flags)) or "None recorded.")
        excerpts = [
            event.excerpt
            for event in events
            if event.type == "injection_suspected"
            and event.tool == "read_logs"
            and event.excerpt
        ]
        if excerpts:
            excerpt = "\n".join(excerpts[:5])[:400]
            fence = "`" * max(
                3, max(map(len, re.findall(r"`+", excerpt)), default=0) + 1
            )
            lines.extend(("", f"{fence}text", excerpt, fence))

        usage = [event for event in events if event.type == "llm_usage"]
        tokens = {key: 0 for key in ("tokens_in", "tokens_out", "total_tokens")}
        for event in usage:
            for key in tokens:
                value = (event.args or {}).get(key)
                if type(value) is int:
                    tokens[key] += value
        cost = sum(event.cost_usd or 0 for event in events)
        lines.extend(
            (
                "",
                "## Usage",
                "",
                (
                    f"${cost:.6f} USD. {tokens['tokens_in']} input tokens, "
                    f"{tokens['tokens_out']} output tokens, {tokens['total_tokens']} total tokens."
                ),
            )
        )
        summary = "\n".join(
            (
                f"Incident {run_id} · {final.state}",
                f"Recorded {len(events)} trace events and {len(flags)} distinct flags.",
                f"LLM usage {tokens['total_tokens']} tokens · ${cost:.6f} USD",
                f"Postmortem file {run_id}.md",
            )
        )
        return Report("\n".join(lines) + "\n", summary, RunState(final.state))

    def write(self, run_id: str, report: Report) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
            raise ValueError("Invalid report run ID")
        self.directory.mkdir(parents=True, exist_ok=True)
        destination = self.directory / f"{run_id}.md"
        temporary = None
        try:
            with NamedTemporaryFile(
                dir=self.directory, mode="w", encoding="utf-8", delete=False
            ) as stream:
                temporary = Path(stream.name)
                stream.write(report.markdown)
            temporary.replace(destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return destination

    async def finish(
        self,
        run_id: str,
        gateway: Gateway,
        context: RunContext,
        killswitch: KillSwitch,
    ) -> None:
        """Preserve the terminal outcome if file or channel delivery fails (R10)."""
        try:
            report = await asyncio.to_thread(self.reconstruct, run_id)
        except Exception:  # noqa: BLE001 - Do not trace raw exception text.
            self.trace.write(run_id, "report_failed", reason="trace_read_failed")
            return
        try:
            await asyncio.to_thread(self.write, run_id, report)
        except Exception:  # noqa: BLE001 - Channel delivery can still proceed.
            self.trace.write(run_id, "report_failed", reason="postmortem_write_failed")

        if report.state == RunState.KILLED or killswitch.is_engaged():
            self.trace.write(run_id, "summary_skipped", reason="kill_switch_engaged")
            return

        try:
            result = await gateway.call(
                context,
                run_id,
                ToolCall(
                    tool="post_channel",
                    args={
                        "target": "mock-channel",
                        "text": report.summary,
                    },
                ),
            )
            if (
                result.status == "ok"
                and result.data
                and result.data.get("posted") is True
            ):
                return
            if result.status == "killed":
                self.trace.write(
                    run_id, "summary_skipped", reason="kill_switch_engaged"
                )
                return
            reason = result.reason or "channel_post_unconfirmed"
        except Exception:  # noqa: BLE001 - Do not trace raw exception text.
            reason = "channel_post_failed"
        finally:
            gateway.release_budget(run_id)
        self.trace.write(
            run_id, "report_channel_failed", tool="post_channel", reason=reason
        )
