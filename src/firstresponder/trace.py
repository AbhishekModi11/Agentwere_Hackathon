"""Append-only incident traces with secret redaction (R9)."""

import os
import re
from asyncio import CancelledError
from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from pydantic import JsonValue, ValidationError

from firstresponder.schemas.trace_events import TraceEvent

_KEY_PATTERN = r"(?:gsk_|AIza|sk-)[A-Za-z0-9_-]+"
_SECRET_ENV_NAME = re.compile(r"KEY|TOKEN|SECRET", re.IGNORECASE)
_REDACTED = "[REDACTED]"
_EVIDENCE_LINE_LIMIT = 16 * 1024


def _encode_event(event: TraceEvent) -> bytes:
    return event.model_dump_json(exclude_none=True).encode("utf-8") + b"\n"


def _bound_evidence(event: TraceEvent, line: bytes) -> tuple[TraceEvent, bytes]:
    """Keep whole evidence fields within the redacted JSONL byte limit (R9.2)."""
    if event.evidence is None or len(line) <= _EVIDENCE_LINE_LIMIT:
        return event, line

    truncated = event.model_copy(update={"evidence": {}, "evidence_truncated": True})
    base_size = len(_encode_event(truncated))
    if base_size > _EVIDENCE_LINE_LIMIT:
        truncated = truncated.model_copy(update={"evidence": None})
        return truncated, _encode_event(truncated)

    remaining = _EVIDENCE_LINE_LIMIT - base_size
    kept: dict[str, JsonValue] = {}
    for key, value in event.evidence.items():
        field = truncated.model_copy(update={"evidence": {key: value}})
        field_size = len(_encode_event(field)) - base_size + bool(kept)
        if field_size <= remaining:
            kept[key] = value
            remaining -= field_size
    truncated = truncated.model_copy(update={"evidence": kept})
    return truncated, _encode_event(truncated)


class TraceWriter:
    """Persist and publish redacted trace events (R9.1–R9.3).

    Create one writer instance per trace file at startup. Sequence numbers are
    held in memory and restored from the existing file when the writer starts.
    """

    def __init__(self, path: Path, secrets: list[str] | None = None) -> None:
        self._path = path
        self._lock = Lock()
        self._subscribers: list[Callable[[TraceEvent], None]] = []
        self._sequences: dict[str, int] = {}

        known_secrets = set(secrets or ())
        known_secrets.update(
            value
            for name, value in os.environ.items()
            if len(value) >= 8 and _SECRET_ENV_NAME.search(name)
        )
        literals = sorted(known_secrets - {""}, key=len, reverse=True)
        self._secret_pattern = re.compile(
            "|".join([_KEY_PATTERN, *(re.escape(value) for value in literals)])
        )

        # Resume existing runs while preserving all existing bytes.
        for event in self._read_events(path, allow_bad_tail=False):
            self._sequences[event.run_id] = max(
                event.seq, self._sequences.get(event.run_id, 0)
            )

    def write(self, run_id: str, type: str, **fields: Any) -> TraceEvent:
        """Append, sync and publish a single redacted event (R9.1, R9.3)."""
        safe_run_id = self._redact_text(run_id)
        safe_fields = {name: self._redact(value) for name, value in fields.items()}
        if isinstance(excerpt := safe_fields.get("excerpt"), str):
            safe_fields["excerpt"] = excerpt[:80]
        with self._lock:
            seq = self._sequences.get(safe_run_id, 0) + 1
            event = TraceEvent(
                ts=datetime.now(UTC),
                run_id=safe_run_id,
                seq=seq,
                type=self._redact_text(type),
                **safe_fields,
            )
            event, line = _bound_evidence(event, _encode_event(event))
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a+b") as stream:
                stream.seek(0, os.SEEK_END)
                if stream.tell():
                    stream.seek(-1, os.SEEK_END)
                    if stream.read(1) != b"\n":
                        line = b"\n" + line
                stream.write(line)
                stream.flush()
                self._sequences[safe_run_id] = seq
                os.fsync(stream.fileno())
            subscribers = tuple(self._subscribers)

        for callback in subscribers:
            # Subscriber exceptions may contain secrets, so discard the details.
            with suppress(Exception, CancelledError):
                callback(event.model_copy(deep=True))
        return event

    def subscribe(self, callback: Callable[[TraceEvent], None]) -> None:
        """Register a callback for future persisted events (R9.1)."""
        with self._lock:
            self._subscribers.append(callback)

    @staticmethod
    def read(path: Path, run_id: str | None = None) -> list[TraceEvent]:
        """Read events in file order, optionally for one run (R9.2)."""
        return [
            event
            for event in TraceWriter._read_events(path, allow_bad_tail=True)
            if run_id is None or event.run_id == run_id
        ]

    @staticmethod
    def _read_events(path: Path, *, allow_bad_tail: bool) -> Iterator[TraceEvent]:
        """Recover complete events from a trace with an interrupted final write (R9.2)."""
        try:
            stream = path.open("rb")
        except FileNotFoundError:
            return
        with stream:
            for line_number, line in enumerate(stream, start=1):
                try:
                    yield TraceEvent.model_validate_json(line)
                except ValidationError:
                    if allow_bad_tail and not stream.peek(1):
                        return
                    raise ValueError(
                        f"Invalid trace event on line {line_number}"
                    ) from None

    def _redact_text(self, value: str) -> str:
        """Mask known secrets and key-shaped substrings (R9.3)."""
        return self._secret_pattern.sub(_REDACTED, value)

    def redact_text(self, value: str) -> str:
        """Redact diagnostics before callers clip or escape them (R9.3)."""
        return self._redact_text(value)

    def _redact(self, value: JsonValue) -> JsonValue:
        """Mask secrets in nested JSON keys and values (R9.3)."""
        if isinstance(value, str):
            return self._redact_text(value)
        if isinstance(value, dict):
            return {
                self._redact_text(key): self._redact(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [self._redact(item) for item in value]
        return value
