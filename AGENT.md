# First Responder agent

## Implemented components

[main.py](src/firstresponder/main.py) exposes local FastAPI intake. [intake.py](src/firstresponder/intake.py) authenticates the webhook, validates the alert, rejects services outside the configured sandbox set, deduplicates active runs per service, and traces intake. The standalone callback ends after intake. The gateway and tools can be exercised in tests.

[Gateway](src/firstresponder/gateway.py) accepts a `ToolCall` and trusted `RunContext` from the caller. It evaluates [policy](src/firstresponder/policy.py) before dispatch, validates tool results, applies timeouts, and retries eligible read failures with backoff up to twice. It treats malformed results as missing evidence and records potentially ambiguous write failures without retrying. Validated evidence returned by tools is sanitized and persisted with a trace reference.

| Tool | Arguments | Permission and availability |
| --- | --- | --- |
| `read_logs` | `service`, `since_minutes`, `limit`, optional `level` | Sandbox read, up to 60 minutes and 500 entries |
| `read_metrics` | `service`, `metric`, `window_minutes` | Sandbox read of error rate, p95 latency, or request rate. The sandbox adapter serves a 1-minute window |
| `list_deploys` | `service`, `limit` | Sandbox read, up to 20 entries |
| `get_deploy_diff` | `service`, `version` | Sandbox read |
| `post_channel` | `target=mock-channel`, `text` | Local file append, up to 2,000 characters |
| `rollback` | `service`, `to_version` | Policy rules and a separate sandbox operator CLI exist. Agent dispatch is pending |
| `restart` | `service` | Classified as requiring approval. No sandbox adapter |

[Tool schemas](src/firstresponder/schemas/tool_args.py) forbid extra fields. The [tool registry](src/firstresponder/tools/__init__.py) ships the read tools and local channel adapter. Policy blocks unknown tools and destructive action patterns. For automatic rollback approval, policy requires the same allowlisted run service, the exact previous version, a verified hypothesis, no open injection flags, and enabled auto-approval. The gateway can check approval through an injected interface and defaults to no approval. The persistent human queue and command are pending.

## Planned run

A Groq-backed orchestrator will observe, rank hypotheses with trace references, verify with read-only evidence, and propose one sandbox action or escalate. Gated remediation, recovery confirmation, escalation after unsuccessful recovery, and reporting are pending. Model proposals are intended to go through the gateway with policy and approval state supplied by application code.

## TODO

- Implement the structured model client and orchestrator.
- Wire rollback, CLI approval, recovery confirmation, and terminal monitoring.
- Connect final outcomes to postmortems and the mock channel.
