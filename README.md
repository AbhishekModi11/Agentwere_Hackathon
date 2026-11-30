# First Responder

First Responder investigates deployment incidents for a single demo service. It connects an error-rate alert to logs, metrics, and deployment evidence, verifies a proposed cause, then rolls back or escalates. Built for Agentware 2026 Track 5, Developer Workflow.

```mermaid
flowchart LR
    S[Compose demo service] --> A[Local alerter]
    A --> I[FastAPI intake]
    I --> O[Incident orchestrator]
    O --> L[Groq structured proposals]
    O --> G[Gateway and deterministic policy]
    G --> S
    G --> Q[SQLite approval queue]
    O --> T[JSONL audit trace]
    G --> T
    T --> W[Browser and terminal monitors]
    T --> R[Postmortem and local mock channel]
```

## Run the demo

Install Python 3.11+, [uv](https://docs.astral.sh/uv/), and Docker with Compose v2. Run these commands from the repository root. Compose starts the sandbox service and traffic generator. Run the agent and alerter on the host. The rollback adapter uses the host's local Docker client, so the agent is not included as a Compose service and no container needs a Docker socket mount.

In PowerShell, prepare the environment in the first terminal:

```powershell
uv sync --locked
docker compose -p firstresponder-sandbox up -d --build --wait
Copy-Item .env.example .env
```

For a new checkout, edit `.env` to set `LLM_MODEL=openai/gpt-oss-20b` and your `GROQ_API_KEY`. Set independent random values for `ALERT_WEBHOOK_TOKEN` and `CONTROL_TOKEN`. Keep `.env` local. The live demo sends synthetic sandbox evidence to Groq and requires a judge-supplied key. The automated offline tests use fixtures or local services.

Start the agent in the first terminal. In a second terminal, run the alerter using the same environment file. In a third, start the monitor:

```powershell
uv run firstresponder serve
# Second terminal
$env:METRICS_URL = 'http://127.0.0.1:8000/metrics'
$env:INTAKE_URL = 'http://127.0.0.1:8080/alert'
uv run --env-file .env python sandbox/alerter/alerter.py
# Third terminal
uv run python scripts/watch.py --trace out/intake.jsonl
```

Check health and trigger the fault from another terminal:

```powershell
Invoke-RestMethod http://127.0.0.1:8080/health
Invoke-RestMethod http://127.0.0.1:8000/health
docker compose -p firstresponder-sandbox run --rm deploy-cli deploy v2
```

At the default threshold, the measured error rate should trigger an alert. The agent collects evidence, verifies the hypothesis, attempts the allowed rollback to `v1`, then checks error-rate recovery. Inspect `out/intake.jsonl`, `out/postmortems/`, and `out/channel.log` for the resulting state and audit records. Use a fresh checkout or set `FIRSTRESPONDER_TRACE_PATH` to a fresh path and pass that same path to the monitor.

## Controls and verification

To use the browser dashboard, run `docker build --output type=local,dest=ui/dist ui` from the repository root. This builds the frontend without installing Node.js on the host. If Node.js is already installed, use `npm ci --prefix ui` and `npm run build --prefix ui`. Start or restart the host agent and open http://127.0.0.1:8080/dashboard/. The error-rate chart shows samples collected during the selected incident. Enter the local control token to manage the approval queue and kill switch.

- Set `AUTO_APPROVE_ROLLBACK=false` before starting the agent to exercise human approval. Use `uv run firstresponder approvals`, then `uv run firstresponder approve <id>` or `uv run firstresponder deny <id>`. Without approval the run escalates at the applicable deadline.
- Use `uv run firstresponder kill`, `kill-status`, and `kill-reset` for emergency control. Run the kill drill separately from the unattended recovery. A killed run produces a local postmortem and a summary-skip trace event.
- The local API exposes `/docs` on port 8080. Terminal snapshots use `uv run python scripts/watch.py --trace traces/resolved.jsonl --once`.
- Run `uv run pytest -q` and `uv run ruff check . && uv run ruff format --check .`. Docker integration tests use the `firstresponder-sandbox` project. Run them separately from a live demo.

## Implementation and evidence

Python, FastAPI, Pydantic, HTTPX, Typer, SQLite, JSONL, and Docker Compose. `src/firstresponder/` contains the agent, `sandbox/` contains the service and traffic tools, `scripts/` contains the monitor, and `tests/` holds verification fixtures and tests.

The [final live resolved trace](traces/resolved.jsonl) shows 7.011 seconds from intake to recovery. The measured error rate fell from 48.75% to 0.0% after rollback. Groq reported 1,035 and 684 tokens across the two calls. The [historical resolved trace](traces/resolved-728c229.jsonl) preserves the earlier 8.327-second run. See [test results](reports/FINAL_TEST_REPORT.md), [agent behavior](AGENT.md), and [safety limitations](SAFETY.md). Model benchmarks, the official Trap Pack, and the recording remain open.

MIT licensed. Built for the Agentware 2026 hackathon.
