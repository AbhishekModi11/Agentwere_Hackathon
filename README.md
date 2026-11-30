# First Responder

**An automated on-call agent that verifies a deployment regression before rolling it back, then measures whether the service recovered.**

Built for **Agentware 2026 · Track 5 · Developer Workflow**. First Responder investigates one synthetic sandbox service. Operators can follow the investigation, review actions that need approval, stop an active run, and replay its decisions from the audit trail.

[Quickstart](#quickstart) · [How the agent and operator work together](#how-the-agent-and-operator-work-together) · [Recorded evidence](#recorded-evidence) · [Contributing](#contributing)

## Recorded evidence

| Live scenario | Result |
| --- | --- |
| Faulty `v2` deployment | The measured error rate fell from **48.75% to 0.0%** after rollback to `v1`. The agent reached `RESOLVED` in **7.011 seconds** from intake and generated a postmortem and a mock notification. [Trace](traces/resolved.jsonl) |
| Hostile alert | Intake flagged the instructions. The agent continued gathering independent evidence, then escalated without proposing a rollback. [Trace](traces/escalated.jsonl) |
| Misleading deployment correlation | The measured error rate stayed at **0.0%**. The agent escalated and left healthy `v1` in place. [Trace](traces/escalated-misleading.jsonl) |
| Emergency stop | An active investigation reached `KILLED` **0.176 seconds** after the stop request. The next alert returned HTTP 503. [Trace](traces/killed.jsonl) |

The resolved run used Groq `openai/gpt-oss-20b` with **1,719 tokens** across two calls and an estimated cost of **USD 0.00020205**. These measurements describe one recorded sandbox run. [Test report](reports/FINAL_TEST_REPORT.md)

## How the agent and operator work together

```mermaid
flowchart LR
    subgraph Sandbox["Local Docker sandbox"]
        S["Demo service and traffic generator"]
    end
    subgraph Host["Host application"]
        A["Alerter and authenticated intake"]
        O["Incident orchestrator"]
        G["Gateway and deterministic policy"]
        Q["SQLite approval queue"]
        T["JSONL audit trace"]
        R["Postmortem and mock notification"]
    end
    L["Groq · structured proposals"]
    H["Operator · browser or CLI"]
    M["Browser and terminal monitors"]
    S -->|"Measured error rate"| A
    A --> O
    O <-->|"Synthetic evidence and hypotheses"| L
    O --> G
    G -->|"Read evidence or execute an authorized rollback"| S
    G -->|"Request human decision"| Q
    H -->|"Approve or deny with local token"| Q
    Q -->|"Decision bound to the validated action"| G
    H -->|"Emergency stop"| O
    O --> T
    G --> T
    Q --> T
    T --> M --> H
    T --> R
```

```mermaid
sequenceDiagram
    participant A as Agent
    participant P as Policy gateway
    participant H as Human operator
    participant S as Sandbox
    A->>P: Read logs, metrics and deployment evidence
    P->>S: Run bounded read tools
    S-->>P: Return observations
    P-->>A: Validate and sanitize evidence
    A->>A: Verify the hypothesis against independent evidence
    A->>P: Propose one sandbox rollback
    alt Narrow automatic approval rule passes
        P->>S: Roll back to the verified previous version
    else Human approval is required
        P-->>H: Present the validated action
        alt Operator approves
            H->>P: Approve the exact action once
            P->>P: Recheck policy and validated arguments
            P->>S: Execute only if the action still passes
        else Denied or expired
            P-->>A: Abstain and escalate
        end
    else Evidence or policy blocks remediation
        P-->>A: Abstain and record the reason
    end
    opt Rollback executed
        A->>P: Request a version and error-rate check
        P->>S: Read recovery measurements
    S-->>P: Return measurements
    P-->>A: Return validated measurements
        A->>A: Resolve only after recovery is confirmed
    end
```

| Who | Responsibility |
| --- | --- |
| **Agent** | Investigate the alert, cite evidence, verify a hypothesis, propose one remediation, and check the result. |
| **Gateway and policy** | Validate tools and arguments, enforce limits, authorize narrowly scoped actions, and block unsafe operations. |
| **Operator** | Inspect evidence, approve or deny an exact pending action, or stop the run. |
| **Audit trail** | Preserve the decisions, measured outcome, and operator actions for dashboard replay and postmortems. |

## Quickstart

**Prerequisites:** Python 3.11+, [uv](https://docs.astral.sh/uv/), Docker with Compose v2, and a Groq API key for a live run. The Docker dashboard build does not require Node.js on the host. The sandbox uses port **8000** and the host agent uses port **8080**. Both bind to loopback in this setup.

### 1. Install and configure

Run from the repository root in PowerShell:

```powershell
uv sync --locked
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
docker compose -p firstresponder-sandbox up -d --build --wait
docker build --output type=local,dest=ui/dist ui
```

Set these values in the gitignored `.env` before starting the agent:

| Variable | Value |
| --- | --- |
| `LLM_PROVIDER` | `groq` |
| `LLM_MODEL` | `openai/gpt-oss-20b` for the recorded configuration |
| `GROQ_API_KEY` | Your local Groq key |
| `ALERT_WEBHOOK_TOKEN` | A random token for webhook intake |
| `CONTROL_TOKEN` | A different random token for approval and kill controls |
| `AUTO_APPROVE_ROLLBACK` | Defaults to `true`. Set `false` to require human approval for otherwise eligible rollbacks. |

The live demo sends synthetic sandbox evidence to Groq. Keep `.env` and tokens out of Git, recordings, and shared logs.

### 2. Start the agent and alerter

In terminal 1:

```powershell
uv run firstresponder serve
```

In terminal 2:

```powershell
$env:METRICS_URL = 'http://127.0.0.1:8000/metrics'
$env:INTAKE_URL = 'http://127.0.0.1:8080/alert'
uv run --env-file .env python sandbox/alerter/alerter.py
```

Open the [command center](http://127.0.0.1:8080/dashboard/) and confirm the [sandbox health endpoint](http://127.0.0.1:8000/health) shows `v1`. The dashboard offers a live radar, measured recovery proof, incident replay, alert history, categories, escalations, safety controls, and reports.

### 3. Trigger an incident

In terminal 3:

```powershell
docker compose -p firstresponder-sandbox run --rm deploy-cli deploy v2
```

Watch the alerter open the incident. Inspect the evidence-to-action map and compare measurements before and after remediation. A completed rollback alone does not count as verified recovery.

### Replay without a provider key

The recorded JSONL trace works with the terminal monitor. This command does not start the agent, start Docker, or call a model:

```powershell
uv run python scripts/watch.py --trace traces/resolved.jsonl --once
```

To follow a live trace from the default output path, omit `--once` and use `--trace out/intake.jsonl`.

## Operator controls

| Task | Dashboard | CLI |
| --- | --- | --- |
| Review a pending action | **Escalations** → **Pending approvals** | `uv run firstresponder approvals` |
| Approve or deny | Select the action and choose **Approve** or **Deny** | `uv run firstresponder approve <id>` or `uv run firstresponder deny <id>` |
| Stop active work | **Safety Center** → **Stop agent** | `uv run firstresponder kill` |
| Inspect or reset the stop latch | **Safety Center** | `uv run firstresponder kill-status` or `uv run firstresponder kill-reset` |

Enter the local control token before using authenticated dashboard actions. Run the emergency-stop drill separately from the unattended recovery. Killed runs write a local postmortem and skip mock notification. The [demo script](DEMO_SCRIPT.md) contains commands and narration for the recovery, hostile-alert, and kill scenarios.

## Contributing

The Python agent uses FastAPI, Pydantic, HTTPX, and Typer. The React dashboard uses TypeScript, Vite, Tailwind, and Recharts. SSE streams persisted events to the browser. SQLite stores approvals, and JSONL stores the audit trail.

| Area | Start here |
| --- | --- |
| Investigation, authorization, and reporting | [Agent reference](AGENT.md) and [Python source](src/firstresponder/) |
| Browser or terminal monitoring | [Dashboard source](ui/) and [terminal monitor](scripts/watch.py) |
| Sandbox fixtures and traffic | [Sandbox source](sandbox/) and [Compose file](docker-compose.yml) |
| Requirements and implementation status | [Requirements](requirements.md), [design](design.md), and [task checklist](tasks.md) |
| Safety and adversarial testing | [Safety model](SAFETY.md), [security audit](reports/SECURITY_AUDIT.md), and [custom Trap Pack results](tests/trap_pack/RESULTS.md) |

Reproduce the relevant behavior with a fixture or a recorded trace before changing the agent. For changes that affect safety, add a regression test that asserts both the observed decision and whether a write actually ran. Review [AGENTS.md](AGENTS.md) for repository conventions.

```powershell
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
# Frontend checks with Node.js 22.18 or later
npm ci --prefix ui
npm run build --prefix ui
node --test ui/tests/incident.test.mjs
```

Run Docker-backed tests separately from a live demo because they use the same sandbox project. The latest recorded full Docker-backed result was **231 passed and 1 skipped**. The official Trap Pack files were unavailable. [Verification details](reports/FINAL_TEST_REPORT.md)

## Limits and runtime files

- The agent remediates one local service. The host agent uses the local Docker CLI, and the sandbox containers run without a mounted Docker socket.
- The dashboard’s incident analytics reflect the trace events it has received. Error-rate charts show agent samples, with possible gaps between readings.
- Runtime output stays under `out/` by default. The main trace is `out/intake.jsonl`, reports are under `out/postmortems/`, and mock notifications go to `out/channel.log`.
- Official Trap Pack results, live cancellation during an actual rollback, and the final demo recording remain unverified.

[MIT License](LICENSE)
