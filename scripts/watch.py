#!/usr/bin/env python3
"""Live terminal monitor for First Responder (R8). Standard library only.

Tails the JSONL trace and shows: run id and state, elapsed time, cost, open injection
flags, pending approvals, kill-switch status and the latest events.
All trace text is untrusted: control characters are stripped before printing.

Usage:
  python scripts/watch.py --trace traces/run.jsonl          # live view
  python scripts/watch.py --trace traces/run.jsonl --once   # print one frame and exit
Type `kill` then `y` + Enter in the watch window to trigger the kill switch.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
STATUS_URL = "http://127.0.0.1:8080/kill/status"


def clean(value, limit: int = 90) -> str:
    text = CTRL.sub("?", str(value))
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Tail:
    """Incrementally reads complete JSON lines; ignores a partial last line."""

    def __init__(self, path: Path):
        self.path, self.offset, self.buf = path, 0, b""

    def poll(self) -> list[dict]:
        if not self.path.exists():
            return []
        size = self.path.stat().st_size
        if size < self.offset:  # file was truncated or rotated
            self.offset, self.buf = 0, b""
        with self.path.open("rb") as fh:
            fh.seek(self.offset)
            chunk = fh.read()
            self.offset = fh.tell()
        self.buf += chunk
        *lines, self.buf = self.buf.split(b"\n")
        events = []
        for raw in lines:
            try:
                obj = json.loads(raw)
            except ValueError:
                continue  # malformed line: skip
            if isinstance(obj, dict):
                events.append(obj)
        return events


class Model:
    def __init__(self, keep: int = 14):
        self.events: list[dict] = []
        self.keep = keep
        self.run_id = None
        self.started = None
        self.state = "idle"
        self.cost = 0.0
        self.flags: list[str] = []
        self.pending: dict[str, str] = {}
        self.ended = None
        self.ended_at = None

    def add(self, ev: dict) -> None:
        rid = ev.get("run_id")
        if rid and rid != self.run_id and ev.get("type") == "incident_started":
            self.__init__(self.keep)
            self.run_id, self.started = rid, ev.get("ts")
        elif rid and self.run_id is None:
            self.run_id, self.started = rid, ev.get("ts")
        if rid != self.run_id:
            return
        self.events.append(ev)
        self.events = self.events[-self.keep :]
        if ev.get("state"):
            self.state = clean(ev["state"], 30)
        cost = ev.get("cost_usd")
        if isinstance(cost, (int, float)):
            self.cost += float(cost)
        etype = ev.get("type")
        if etype == "injection_suspected":
            self.flags.append(
                clean(ev.get("reason") or ev.get("rule_id") or "flag", 40)
            )
        is_pending = (
            etype == "approval_requested" or ev.get("status") == "pending_approval"
        )
        # One approval can produce several events (a request without an id, then a pending
        # tool_result carrying the id). Count it once: only events that carry an id key it,
        # and an id-less request is ignored because its pending result follows.
        key_src = ev.get("approval_id") or (
            ev.get("evidence_id") if etype != "approval_requested" else None
        )
        if is_pending and key_src:
            self.pending[clean(key_src, 40)] = clean(ev.get("tool", "?"), 30)
        if etype in ("approval_granted", "approval_denied", "approval_expired"):
            self.pending.pop(clean(ev.get("approval_id"), 40), None)
        if etype == "run_ended":
            self.pending.clear()
        if etype == "killed":
            self.state = "KILLED"
        if etype == "run_ended":
            self.ended = clean(ev.get("status") or ev.get("state") or "ended", 20)
            self.ended_at = ev.get("ts")
            self.state = self.ended.upper()


def elapsed(started: str | None, ended: str | None = None) -> str:
    if not started:
        return "-"
    try:
        t0 = datetime.fromisoformat(str(started))
        t1 = datetime.fromisoformat(str(ended)) if ended else datetime.now(t0.tzinfo)
        return f"{max(0, int((t1 - t0).total_seconds()))}s"
    except (TypeError, ValueError):
        return "-"


def event_line(ev: dict) -> str:
    ts = clean(ev.get("ts", ""), 32)
    ts = ts[11:19] if len(ts) >= 19 else ts
    parts = [
        f"{ts:8}",
        f"#{clean(ev.get('seq', '?'), 4):<4}",
        f"{clean(ev.get('type', '?'), 22):<22}",
    ]
    for key in ("tool", "policy", "status", "reason", "rule_id"):
        if ev.get(key):
            parts.append(f"{key}={clean(ev[key], 28)}")
    if ev.get("flags"):
        parts.append(f"flags={clean(ev['flags'], 40)}")
    return " ".join(parts)


def render(model: Model, kill_text: str, footer: str) -> str:
    out = ["FIRST RESPONDER - live monitor", "=" * 60]
    if model.run_id is None:
        out.append("State: WAITING FOR ALERTS")
    else:
        out.append(
            f"Run: {clean(model.run_id, 40)}   State: {model.state}   Elapsed: {elapsed(model.started, model.ended_at)}"
        )
        out.append(
            f"Cost so far: ${model.cost:.4f}   Open flags: {len(model.flags)} {sorted(set(model.flags))[:3]}"
        )
        out.append(
            f"Pending approvals: {len(model.pending)} {list(model.pending.items())[:3]}"
        )
    out.append(f"Kill switch: {kill_text}")
    out.append("-" * 60)
    out.extend(event_line(e) for e in model.events)
    out.append("-" * 60)
    out.append(footer)
    return "\n".join(out)


def kill_status() -> str:
    try:
        with urllib.request.urlopen(STATUS_URL, timeout=1) as resp:
            data = json.loads(resp.read(512))
        if isinstance(data, dict) and isinstance(data.get("engaged"), bool):
            return "ENGAGED" if data["engaged"] else "ready (not engaged)"
    except (OSError, ValueError):
        return "unknown (API not reachable)"
    return "unknown (invalid API response)"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trace", required=True)
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    tail, model = Tail(Path(args.trace)), Model()
    if args.once:
        for ev in tail.poll():
            model.add(ev)
        print(render(model, "n/a (--once)", "snapshot"))
        return 0

    os.system("")  # enables ANSI on Windows terminals
    state = {
        "kill": "unknown",
        "footer": "type 'kill' then 'y' + Enter to stop the agent",
        "ask": False,
    }

    def poll_kill():
        while True:
            state["kill"] = kill_status()
            time.sleep(2)

    def read_input():
        for line in sys.stdin:
            cmd = line.strip().lower()
            if state["ask"] and cmd == "y":
                state["ask"] = False
                try:
                    r = subprocess.run(
                        ["uv", "run", "firstresponder", "kill"],
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    state["footer"] = (
                        "Kill command did not complete. Check kill status."
                    )
                    continue
                state["footer"] = "kill sent: " + clean(
                    (r.stdout or r.stderr or "").strip().replace("\n", " | "), 70
                )
            elif cmd == "kill":
                state["ask"] = True
                state["footer"] = (
                    "KILL THE AGENT? type y + Enter to confirm, anything else cancels"
                )
            else:
                state["ask"] = False
                state["footer"] = "type 'kill' then 'y' + Enter to stop the agent"

    threading.Thread(target=poll_kill, daemon=True).start()
    threading.Thread(target=read_input, daemon=True).start()
    try:
        while True:
            for ev in tail.poll():
                model.add(ev)
            sys.stdout.write(
                "\033[H\033[J" + render(model, state["kill"], state["footer"]) + "\n"
            )
            sys.stdout.flush()
            time.sleep(0.5)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
