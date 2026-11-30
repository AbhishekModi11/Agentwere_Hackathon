# Three-minute recording plan

Prepare the three terminals and confirm health using the README. Open the dashboard at http://127.0.0.1:8080/dashboard/, the terminal monitor, and sandbox metrics at http://127.0.0.1:8000/metrics. Practice on separately authorized runs and use the actual runtime. Allow the provider quota to recover between live runs. Keep credentials outside the frame.

| Time | Show |
| --- | --- |
| 0:00–0:20 | Explain the manual on-call process and the signals First Responder correlates. |
| 0:20–0:40 | Introduce the sandbox, terminal monitor and deterministic authorization boundary. |
| 0:40–1:55 | Deploy v2 using the README command. Show the real alert, investigation, evidence, policy decision, rollback, measured recovery, and generated postmortem. Leave the agent unattended after triggering the fault. |
| 1:55–2:20 | Show a separate authorized hostile-input run or clearly labeled offline fixture. Point out the flag and absence of an automatic write. |
| 2:20–2:40 | Show the separately authorized active-run kill drill using uv run firstresponder kill, its terminal result, and the audit event. |
| 2:40–3:00 | Summarize scoped autonomy, measured recovery, auditability, and reproducibility. |

The earlier resolved incident took 8.327 seconds after intake. Alert collection, rendering, and safety drills add time. The complete recording has yet to be measured or produced.
