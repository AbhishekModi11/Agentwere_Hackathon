# Final project selection

**First Responder — Configuration Cascade Recovery**

Agentware 2026 · Track 5, Developer Workflow

First Responder investigates and recovers a configuration cascade in an isolated Docker sandbox. A metadata visibility change produces a 240-entry candidate for a proxy service with a 200-feature limit. The guardian rejects the bad configuration by default. A deliberate sandbox test bypass demonstrates why that guard matters: proxy replicas return HTTP 503, and the failure propagates to authentication and the application API.

The agent checks observed HTTP failures, generator diagnostics, and the configuration registry before proposing a typed rollback. The existing gateway and policy authorize recovery for one logical proxy service. The controller pauses distribution, quarantines the candidate, restores one canary, checks its HTTP and security responses, then restores the remaining replicas. The downstream services are verified through actual HTTP probes. A failed canary stops the rollout and leaves distribution paused.

## Verified demo evidence

- The guardian blocked the 240-entry candidate while the application stayed healthy.
- With the controlled bypass, the proxy and application returned HTTP 503.
- One dashboard-triggered incident resolved automatically, the application returned HTTP 200, and the dashboard served a trace-derived postmortem.
- A failed canary escalated, with the remaining replicas unchanged.
- A containment attempt using the operator credential returned HTTP 401.

The cascade scenario uses deterministic verification of sandbox evidence. It makes no live model calls. The original demo remains available separately and includes the recorded Groq recovery in [the original resolved trace](traces/resolved.jsonl).

## Final demo

- Local dashboard: http://127.0.0.1:18081/cascade
- [Reproduction instructions](sandbox/cascade/README.md)
- Development branch: `codex/cloudflare-configuration-cascade`
- Original project repository: https://github.com/AbhishekModi11/Agentwere_Hackathon
- Recording and submission receipt: pending
