# Judging readiness

| Criterion | Evidence | Remaining work |
| --- | --- | --- |
| Autonomy (30%) | Orchestrator and gateway, fake-tool incident tests, committed live resolved trace | Repeat from a fresh checkout with reporting enabled |
| Usefulness (25%) | Evidence-ranked diagnosis, bounded rollback, approvals, mock channel and postmortems | Single sandbox service and one implemented remediation |
| Reliability (20%) | Gateway, budget, intake, approvals, and kill tests | Investigate intermittent Windows kill reset, verify live mid-rollback cancellation |
| Engineering (15%) | Typed API and tool boundaries, lockfile, Compose sandbox, terminal monitor | Browser/SSE and all-in-Compose agent remain pending |
| Demonstration (10%) | Recorded outcome and a three-minute recording plan | Record and verify exact timing end to end |

Safety bonuses: guardrails are enforced in the gateway and policy; monitoring is delivered by the terminal; emergency stop is available through CLI/API/flag; the JSONL trace supports reconstruction. The test and security reports give the limits for each. This assessment assigns no official score.
