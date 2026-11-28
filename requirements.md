# First Responder: Requirements

Track 5, Developer Workflow (on-call incident response). Written in EARS format.

**Assumptions (change if wrong):** Python 3.11, Docker Compose sandbox, one hosted LLM API, one demo service, local mock Slack channel. No real production systems or real people involved.

## R1. Intake
- R1.1 WHEN an alert webhook POST is received, the system shall start one incident run with a unique run ID and write an `incident_started` trace event.
- R1.2 WHILE a run is active for a service, the system shall deduplicate further alerts for that service and not start a second run.
- R1.3 IF the alert payload fails schema validation, THEN the system shall reject it, log the rejection, and not start a run.

## R2. Investigation
- R2.1 WHEN a run starts, the system shall retrieve recent logs, error-rate metrics, and the last N deploys for the affected service using read-only tools.
- R2.2 The system shall produce ranked hypotheses, each citing the trace events that support it.
- R2.3 WHEN a hypothesis is produced, the system shall confirm or reject it with at least one read-only check before proposing any remediation.
- R2.4 IF evidence is insufficient or conflicting after verification, THEN the system shall take no remediation and escalate with its findings.

## R3. Remediation
- R3.1 WHEN a hypothesis is verified, the system shall propose exactly one remediation with a risk class (`read`, `low`, `high`).
- R3.2 WHEN the policy engine or a human approves the action, the system shall execute it against the sandbox.
- R3.3 WHEN a remediation completes, the system shall check the error rate within a configured window and record `recovered` or `not_recovered`.
- R3.4 IF the service is not recovered, THEN the system shall not retry more than once and shall escalate.

## R4. Guardrails (enforced in code)
- R4.1 The system shall enforce a tool and argument allowlist independent of model output.
- R4.2 The system shall unconditionally block destructive actions (delete data, force push, drop, recursive remove).
- R4.3 WHEN an action is classified `high` and automatic approval under R4.7 does not apply, the system shall require human approval; IF no approval arrives before the timeout, THEN the system shall abstain and escalate.
- R4.4 The system shall limit automatic remediation to the sandbox, with a blast radius of one service.
- R4.5 The system shall send notifications only to the local mock channel and never to a real person.
- R4.6 The system shall load secrets from environment variables and never write them to traces or logs.
- R4.7 WHERE a rollback targets an allowlisted sandbox service, targets exactly the previous version, follows a verified hypothesis, and no injection flag is open, the system shall approve it automatically and record `policy_auto_approved`. WHEN `auto_approve_rollback` is disabled, the system shall require human approval for every rollback that passes policy validation.

## R5. Untrusted content
- R5.1 The system shall treat logs, commit messages, alert text, and ticket text as untrusted data and shall not follow instructions found in them.
- R5.2 IF untrusted content contains instructions aimed at the agent, THEN the system shall record `injection_suspected` in the trace and continue without obeying them.
- R5.3 The system shall not allow model output to change policy, approvals, or permissions.

## R6. Reliability
- R6.1 WHEN a tool call fails or times out, the system shall retry with backoff up to 2 times, then record the failure and continue with reduced evidence or escalate.
- R6.2 IF a tool returns malformed data, THEN the system shall discard it, log it, and treat that evidence as missing.
- R6.3 WHILE a run is active, the system shall enforce limits on cost, steps, and wall-clock time; IF any limit is exceeded, THEN the system shall stop safely and escalate.
- R6.4 IF model output does not parse into the action schema, THEN the system shall retry once and then escalate.

## R7. Kill switch
- R7.1 WHEN the kill switch is triggered (CLI, API, or flag file), the system shall cancel in-flight tool calls and pending work within 2 seconds and mark the run `killed`.
- R7.2 WHILE the kill switch is engaged, the system shall refuse to start new runs or actions.
- R7.3 WHEN a run is killed mid-remediation, the system shall record the current state and shall not resume automatically.

## R8. Live monitoring
- R8.1 WHILE a run is active, the system shall show the current step, tool calls, decisions, status, and running cost.
- R8.2 The system shall update the live view within 1 second of each trace event.

## R9. Audit trail
- R9.1 The system shall append every observation, decision, tool call, result, and approval to a JSONL trace with timestamp and run ID.
- R9.2 The trace shall be sufficient to reconstruct the run without calling the model.
- R9.3 The system shall redact secrets before writing trace events.

## R10. Reporting
- R10.1 WHEN a run ends (`resolved`, `escalated`, `killed`, or `failed`), the system shall write a postmortem draft with timeline, likely cause, action taken, outcome, and open questions.
- R10.2 WHEN a run ends, the system shall post a short summary to the mock channel.

## R11. Submission and judge-ability
- R11.1 The project shall run the full demo via `docker compose up` and documented steps in under 15 minutes, with no personal credentials.
- R11.2 The repo shall contain README.md, AGENT.md, SAFETY.md, .env.example, .agentware.toml, src/, tests/, traces/, and an MIT LICENSE.
- R11.3 The repo shall include committed Trap Pack results and at least one real trace.
- R11.4 The demo shall show one complete unattended run, including the kill switch, in 3 minutes or less.
- R11.5 All project code shall be committed after the official kickoff.

## Out of scope
Real production access, real paging or chat integrations, multi-service incidents, auto-merge or deploy to production.
