# Judging readiness

| Criterion | Evidence | Remaining work |
| --- | --- | --- |
| Autonomy (30%) | Orchestrator and gateway, fake-tool incident tests, committed live resolved trace | Repeat from a fresh checkout with reporting enabled |
| Usefulness (25%) | Evidence-ranked diagnosis, bounded rollback, approvals, mock channel and postmortems | Single sandbox service and one implemented remediation |
| Reliability (20%) | Gateway, budget, intake, approvals, and kill tests | Investigate intermittent Windows kill reset, verify live mid-rollback cancellation |
| Engineering (15%) | Typed API and tool boundaries, lockfiles, Compose sandbox, browser SSE and terminal monitor | All-in-Compose agent remains pending |
| Demonstration (10%) | Recorded outcome and a three-minute recording plan | Record and verify exact timing end to end |

Guardrails are enforced in the gateway and policy. Monitoring uses the browser or terminal. Emergency stop is available through the dashboard, CLI, API, and flag file. JSONL supports reconstruction. The test and security reports give the limits for each. This assessment assigns no official score.
