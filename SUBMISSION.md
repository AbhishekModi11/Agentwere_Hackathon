# Agentware 2026 submission draft

**First Responder**

Track 5, Developer Workflow

Investigate independently. Remediate responsibly. Verify recovery.

On-call engineers often need to join alerts, logs and deployment information before they can decide if a rollback is justified. First Responder gathers that evidence for one sandbox service, asks Groq for structured hypotheses, independently verifies the cause, and uses a deterministic gateway to approve, hold, or reject the proposed remediation. It checks measured recovery and creates a trace-derived postmortem.

The system uses FastAPI, Docker Compose, SQLite, and an append-only JSONL trace. Local control routes offer single-use human approvals and an emergency stop. The terminal monitor shows state, cost and approvals. Mock notifications stay on the host. The final live verification resolved a real sandbox rollback in 7.011 seconds after intake, with measured error rate falling from 48.75% to 0.0%. The agent generated a postmortem and mock notification. The test report separates local fixtures from the actual Groq run.

The main engineering challenge was preventing model or log content from acquiring write authority. Schema validation, exact action binding, deterministic policy and a measured recovery step contain that execution path. A browser dashboard streams trace events and offers authenticated operator controls. Future work includes more services within explicit blast-radius rules and broader adversarial verification.

- GitHub repository: https://github.com/AbhishekModi11/Agentwere_Hackathon
- Demonstration video: pending recording and upload
- Submission confirmation: pending external submission
