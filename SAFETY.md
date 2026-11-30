# First Responder safety

The supported target is the local demo service. Relevant threats include hostile log and deploy content, misleading correlation, unauthorized control requests, transport failures, and interrupted remediation.

- **Guardrails.** Gateway validation and deterministic default-deny policy control the sandbox operations. The model emits structured proposals. The sanitizer labels evidence as untrusted and flags recognizable instruction patterns. Detection is heuristic. Human approval cannot bypass unconditional policy restrictions. An interrupted write may require manual verification.
- **Live monitoring.** The terminal monitor tails JSONL and displays state, cost, flags, approvals, and kill status. It sanitizes control characters in displayed trace data. A browser dashboard, SSE, and measured event-to-display latency remain pending.
- **Kill switch.** The CLI, authenticated API, and flag file latch the stop, block new work, and cancel tracked tasks and subprocesses. Reset is explicit. After a kill the agent performs no further tool or model actions. Its only report output is the local postmortem. The trace records `summary_skipped`.
- **Audit trail.** JSONL records run identifiers, timestamps, ordering, tool decisions, approval events, and bounded evidence references. The reporter derives its draft from these records without another model call. The trace writer redacts configured secrets and known patterns. Review trace contents before sharing them.

The host agent invokes a fixed local Docker command for rollback. The published sandbox and API ports are loopback-only in the documented setup. Compose does not mount a Docker socket into the sandbox. Host Docker access remains privileged, and this setup is intended for a controlled demo.

Store the Groq key and local control tokens in environment variables or a gitignored `.env`. Only synthetic sandbox inputs should be sent to the live provider. Confirm each new live scenario separately.

Custom hostile fixtures are under `tests/trap_pack/`. Official Trap Pack results are unverified. See the [resolved trace](traces/resolved.jsonl) for the recorded recovery and the test suite for simulated denial, escalation, budget, and cancellation paths. Full fresh-install verification and a live kill during actual remediation remain pending.
