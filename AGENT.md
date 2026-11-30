# First Responder agent

The agent handles authenticated error-rate incidents for the sandbox. Intake validates alerts and deduplicates active runs by service. The Groq adapter returns schema-validated hypotheses and a decision. The orchestrator links hypotheses to trace evidence and independently verifies that the deployed version, configuration error, and measured error rate agree before proposing a rollback.

The normal state sequence is STARTED, INVESTIGATING, VERIFYING, PROPOSING, ACTING, CONFIRMING, then RESOLVED or ESCALATED. High-risk calls may enter AWAITING_APPROVAL. Runs can end KILLED or FAILED. Incomplete evidence, unconfirmed recovery, provider failure, and a breached budget can lead to escalation.

| Tool | Arguments | Access |
| --- | --- | --- |
| read_logs | service, since_minutes, limit, optional level | Bounded sandbox read |
| read_metrics | service, metric, window_minutes | Sandbox read, one-minute window |
| list_deploys | service, limit | Bounded sandbox read |
| get_deploy_diff | service, version | Sandbox read |
| get_current_version | service | Sandbox read |
| rollback | service, to_version | Policy-gated sandbox write |
| post_channel | target, text | Local mock channel, 2,000-character cap |

The gateway validates each action and applies policy. Automatic rollback requires an allowlisted service, its exact previous version, a verified hypothesis, enabled auto-approval, and no open injection flags. Intake scans alert text and records findings. A flagged alert can lead to independent evidence collection and verification, then escalates before a remediation proposal. Human approval uses a single-use SQLite record bound to the original validated action. The gateway rechecks policy and arguments on resume. The model has no approval authority. Restart has no registered adapter.

Set `LLM_PROVIDER=groq`, `LLM_MODEL`, and `GROQ_API_KEY` through the environment. The agent bounds steps, cost, tokens, wall time, and outbound call time. Eligible read failures can retry up to twice. Writes with ambiguous outcomes are checked without automatic replay. The terminal event drives a trace-derived postmortem and, when permitted, a local mock summary.
