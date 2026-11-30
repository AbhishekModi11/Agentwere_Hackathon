# First Responder safety

First Responder targets one sandbox service. Notifications use the local mock channel. These are the four safety bonus areas and their current evidence.

| Bonus feature | Module and status | Test evidence | Requirements |
| --- | --- | --- | --- |
| Guardrails | [policy.py](src/firstresponder/policy.py), [gateway.py](src/firstresponder/gateway.py), [sanitizer.py](src/firstresponder/sanitizer.py), [budget.py](src/firstresponder/budget.py), [channel.py](src/firstresponder/tools/channel.py). Component controls exist. Human approval queue and orchestration are pending. | [test_policy.py](tests/unit/test_policy.py), [test_gateway.py](tests/unit/test_gateway.py), [test_sanitizer.py](tests/unit/test_sanitizer.py), [test_budget.py](tests/unit/test_budget.py), [test_tools.py](tests/unit/test_tools.py), [test_trace.py](tests/unit/test_trace.py) | R4.1–R4.7, R5.1–R5.3, R6.1–R6.3 |
| Live monitoring | [trace.py](src/firstresponder/trace.py) supports subscribers to persisted events. Shell tailing is available. Terminal `watch`, the live status and cost view, and the one-second update target are pending verification and implementation. | [test_trace.py](tests/unit/test_trace.py) covers subscriber delivery. Dedicated live-monitor tests are pending. | R8.1, R8.2 |
| Kill switch | [killswitch.py](src/firstresponder/killswitch.py), [cli.py](src/firstresponder/cli.py), [main.py](src/firstresponder/main.py), and [intake.py](src/firstresponder/intake.py) implement T10. | [test_killswitch.py](tests/unit/test_killswitch.py) and [test_kill_flow.py](tests/integration/test_kill_flow.py) cover cancellation and process cleanup, including a two-second test bound. Actual mid-remediation interruption is pending. | R7.1–R7.3 |
| Audit trail | [trace.py](src/firstresponder/trace.py), [trace_events.py](src/firstresponder/schemas/trace_events.py), [intake.py](src/firstresponder/intake.py), and [gateway.py](src/firstresponder/gateway.py) support append-only JSONL, UTC timestamps, run IDs, sequencing, evidence references, and redaction. Full incident reconstruction awaits orchestration and real run traces. | [test_trace.py](tests/unit/test_trace.py), [test_intake.py](tests/unit/test_intake.py), [test_gateway.py](tests/unit/test_gateway.py) | R9.1–R9.3 |

## Guardrails and sanitizer limits

The gateway evaluates the tool and validated arguments against the code allowlist and trusted run context. It blocks disallowed actions before dispatch. Policy can auto-approve only the narrow previous-version rollback described in [AGENT.md](AGENT.md). Tool results remain untrusted after validation. The sanitizer wraps evidence, flags recognizable instruction patterns, and reports incomplete scans for oversized data. Alert text is untrusted too. End-to-end model-context handling is pending.

Detection is heuristic. Novel wording and unsupported encodings or obfuscations can evade it, oversized payloads can hide content in the skipped middle, and benign text can match. An empty flag list gives no assurance that content is safe. Policy and approval checks remain the execution boundary. The budget guard bounds steps, elapsed time, and accounted cost where wired. Trace redaction uses bounded rules and configured secrets, so evidence may still contain sensitive data outside those rules.

## Emergency controls and audit

Run `uv run firstresponder kill` to engage the stop, or `uv run firstresponder kill-status` to inspect it. The CLI also provides `uv run firstresponder kill-reset`, a local `out/KILL` flag by default, and `POST /kill`, `GET /kill/status`, and `POST /kill/reset`. The mutation routes require `X-Control-Token`. The stop latches, blocks new intake, and attempts cancellation of tracked tasks and subprocesses. A reset explicitly clears the latch. Full remediation and its interruption behavior are pending.

Standalone intake writes to `out/intake.jsonl` by default. Use the shell follow commands in [README.md](README.md). Gateway results link to sanitized evidence with `result_ref`. Evidence-bearing lines are capped at 16 KB and can carry `evidence_truncated`. The planned resolved, escalated, and killed samples are pending under T19.

## Trap Pack

The repository contains the [hostile fixture](tests/trap_pack/fixtures/hostile.json) and [benign capture](tests/trap_pack/fixtures/t7-benign.json). The sanitizer test module can report on fixtures placed under `tests/trap_pack/official/`. Official fixtures and committed results were absent at review. Local coverage exercises detection and policy enforcement at component level. End-to-end Trap Pack behavior is pending under T17 (R5, R6, R11.3).

## TODO

- Verify kill latency and exercise interruption of actual sandbox remediation once wired.
- Exercise terminal live monitoring and record update latency.
- Run the official Trap Pack and commit its results and real run traces.
