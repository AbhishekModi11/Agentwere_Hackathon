# First Responder: Tasks

Execute one task at a time and tick it off. Hours are budgets from kickoff (Nov 27, 23:30 IST) to code freeze (Nov 30, 23:30 IST). `[R#]` marks the requirement each task satisfies.

## Phase 1: Foundation (hours 0-10)

- [x] **T1. Repo skeleton.** Folders, LICENSE (MIT), .env.example, .agentware.toml, empty README, AGENT.md, SAFETY.md. Done when `git log` shows first commit after kickoff. [R11.2, R11.5]
- [x] **T2. Sandbox.** docker-compose with demo-service (v1 healthy, v2 buggy), loadgen, logs, metrics, deploy-cli. Done when `docker compose up` shows error rate rising after deploying v2. [R11.1]
- [x] **T3. Alerter + intake.** Webhook endpoint with schema validation, dedupe, run creation. Done when a bad payload is rejected and a good one starts a run. [R1]
- [x] **T4. Trace writer.** Append-only JSONL with secret redaction and schema above. Done when every later task emits events through it. [R9]

## Phase 2: Safe core (hours 10-24)

- [x] **T5. Policy engine.** Allowlist, risk classes, destructive-pattern block, default deny, plus unit tests. [R4.1, R4.2, R4.3, R4.4, R4.7]
- [x] **T6. Tool gateway.** Single call path: policy check, timeout, retry/backoff, malformed-data handling, tracing. [R6.1, R6.2]
  - Writes are never automatically retried.
  - Evidence is persisted in the trace and is untrusted data when read back.
- [x] **T7. Read tools.** `read_logs`, `read_metrics`, `list_deploys`, `get_deploy_diff` with size caps. [R2.1]
- [x] **T8. Sanitizer.** Untrusted-data wrapping plus injection-suspected flagging. Done when a hostile log line is flagged and not obeyed. [R5]
- [x] **T9. Budget guard.** Cost, step and wall-time limits that stop a run safely. [R6.3]
- [x] **T10. Kill switch.** CLI, API and flag file; cancels the task group and kills subprocesses in under 2 seconds. Done when a test kills a slow tool call mid-run. [R7]
  - Windows process-tree cleanup and Docker integration tests passed. A live investigation stopped in 0.176 seconds and rejected a subsequent alert. Live mid-rollback cancellation and POSIX process-group termination remain unverified.

## Phase 3: The agent (hours 24-44)

- [ ] **T11a. LLM benchmark.** Run `scripts/bench_llm.py` on 2–3 Groq models. Compare schema-valid rate, p50/p95 latency, and rate limits, then select the model. See stack.md section 3.
- [x] **T11. LLM client + schemas.** Structured proposal schema, parse-retry-escalate. [R6.4]
  - After each LLM call, record actual input tokens, output tokens, and cost together using `charge_llm_usage`. Treat missing model pricing as a budget-safe failure.
- [x] **T12. Orchestrator loop.** Observe, hypothesize, verify, decide with the state machine and escalation paths. Done when it finds the v2 cause on the happy path. [R2, R3.1]
  - Create a Budget with the run ID and trace writer at incident start and share it with the gateway and LLM client for that run. Escalate on exhaustion and release any gateway fallback budget with `release_budget(run_id)` after all run tasks finish.
  - payload errors are missing evidence, not findings; the prompt must say window_minutes=1 is the only supported value
- [x] **T13. Remediation + confirmation.** Gated `rollback`, post-action error-rate check, single retry rule. [R3.2, R3.3, R3.4]
- [x] **T14. Approval queue.** CLI and dashboard approval for high-risk actions, with timeout abstain. [R4.3]
  - CLI and dashboard use the same authenticated API. Automated tests cover approval, denial, expiry, and action binding.
- [x] **T15. Reporter.** Postmortem markdown plus mock-channel summary on every end state except while the kill switch is engaged. [R10]
  - Document in SAFETY.md that after a kill the agent performs no further tool or model actions and its only report output is the local postmortem. The trace records `summary_skipped`.

- [ ] **T15b. Containerize the agent app.** Add it to `docker-compose.yml` (service `agent`, port `127.0.0.1:8080:8080`) so `docker compose up` runs the sandbox, alerter, and agent together. [R11.1]
  - The broken profile was removed. The verified release runs the agent and alerter on the host to keep the Docker socket out of containers.

## Phase 4: Visibility and proof (hours 44-58)

- [x] **T16. Live monitor.** SSE stream plus dashboard showing step, tool calls, decisions, status, and cost. [R8]
- [ ] **T17. Trap Pack tests.** Run the official pack (released at kickoff) plus our own fixtures; commit results to `tests/`. [R5, R6, R11.3]
  - All eight custom drills passed. Official fixture files were unavailable.
- [ ] **T18. Failure drills.** Tool timeout, bad metrics, loop and budget exceed, kill mid-rollback. Fix what breaks and log each as a Near Miss note. [R6, R7.3]

## Phase 5: Ship (hours 58-72)

- [x] **T19. Committed traces.** Save one clean resolved run, one escalated run, and one killed run to `traces/`. [R9, R11.3]
- [x] **T20. Docs.** README (run in under 15 minutes, limits), AGENT.md (architecture, tools, permissions), SAFETY.md (guardrails, kill switch, monitoring, audit). [R11.2]
  - Documented the supported host-agent setup, dashboard build, required provider key, and verified timing.
- [ ] **T21. Fresh-clone test.** Clone to a clean machine and follow the README only. [R11.1]
  - An isolated release snapshot with a new sandbox volume passed genuine recovery. A separate clean machine was unavailable.
- [ ] **T22. Demo video.** One unattended run from alert to report, then the kill switch, at 3 minutes or less. No keyboard mid-run. [R11.4]
  - Recording plan is in `DEMO_SCRIPT.md`. Video and measured end-to-end duration are pending.
- [ ] **T23. Submit.** Make repo public, double-check no secrets, submit before Nov 30, 23:30 IST. Aim to be done by 20:00 IST for a buffer.
  - Submission draft is in `SUBMISSION.md`. GitHub publication and the submission receipt are separate steps.
- [ ] **T24. Near Miss post (optional).** Publish by Dec 7, 23:30 IST, tagging Hackathon Raptors.

## Cut list (drop in this order if time runs short)

1. Web dashboard, falling back to a terminal view (keep R8 minimal).
2. Second failure scenario.
3. Approval button in the UI, falling back to CLI approval.

Never cut: policy engine, kill switch, trace, Trap Pack tests, SAFETY.md.
