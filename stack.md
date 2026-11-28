# First Responder: Stack, Decisions and Project Structure

## 1. Locked decisions

| Question | Decision |
|---|---|
| LLM | Groq or Gemini, chosen after a benchmark (section 3) |
| Dashboard | Lightweight web dashboard, with a terminal fallback on the same event stream |
| Approval | Automatic policy approval only for a narrowly scoped sandbox rollback; mandatory human approval for every other high-risk action |
| Agent shape | Single orchestrator with specialized tools (no multi-agent) |
| Services | One primary monitored service |
| Production integration | None |
| Slack | Mock channel only (file plus dashboard panel) |

**Narrow auto-approve rule (all must be true):** action is `rollback`, target service is in the sandbox allowlist, target version is the immediately previous deployed version, the hypothesis was verified by a read-only check, and no `injection_suspected` flag is open on the evidence used. Anything else goes to the approval queue.

## 2. Stack at a glance

### Core
| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.11+ | Fastest to build, best LLM SDK support, strong asyncio |
| Package manager | `uv` | Fast installs, lockfile, simple for judges |
| API and intake | FastAPI + Uvicorn | Webhook intake, SSE, approvals, static UI hosting in one process |
| Schemas | Pydantic v2 | Validates alerts, tool args, model output, trace events |
| Concurrency | `asyncio` with `TaskGroup` | Task-tree cancellation is the basis of the kill switch |
| HTTP client | `httpx` (async) | Timeouts and cancellation work cleanly |
| Retries | `tenacity` | Backoff with limits (R6.1) |
| Subprocesses | `asyncio.create_subprocess_exec` with process groups | Kill in-flight deploy commands on kill switch |
| CLI | Typer | `kill`, `approve`, `watch`, `trap-test` commands |
| Storage | JSONL traces plus SQLite (`sqlite3`) | JSONL is the audit trail; SQLite holds run index and approval queue |
| Logging | Python `logging` as JSON, secrets redacted | Keeps one trace format |
| Tests | `pytest`, `pytest-asyncio`, `respx` | Unit, gateway and Trap Pack tests |
| Quality | `ruff`, `mypy` (light) | Cheap engineering-score points |
| Runtime | Docker Compose | One command for judges (R11.1) |
| Task runner | `Makefile` (or `just`) | `make demo`, `make test`, `make trap`, `make kill` |

### LLM layer
- A small `LLMClient` interface with two adapters: `groq` (`groq` SDK, OpenAI-compatible) and `gemini` (`google-genai`).
- Provider and model chosen by env var (`LLM_PROVIDER`, `LLM_MODEL`).
- Output is always validated with Pydantic; failures retry once and then escalate (R6.4).
- Token usage times a price table in config gives the running cost for the dashboard and Budget Guard.

### Dashboard (lightweight web)
| Layer | Choice | Why |
|---|---|---|
| Build | Vite + React + TypeScript | Fast to build, static output |
| Styling | Tailwind CSS + shadcn/ui components | Polished dark UI with little custom CSS |
| Charts | Recharts | Error-rate line chart with deploy markers |
| Icons | lucide-react | Matches shadcn |
| Live data | Browser `EventSource` (SSE) | One-way stream, no websockets needed |
| Motion | CSS transitions only (skip animation libraries) | Keeps scope small |
| Delivery | Multi-stage Dockerfile builds the UI, FastAPI serves `dist/` | Judges need no Node installed |

**Dashboard panels (one page, no routing):**
1. Header: run status badge, service name, elapsed time, cost meter, and a red **Kill** button.
2. Timeline: live trace events grouped by state (observe, verify, decide, act, confirm), with injection flags highlighted.
3. Hypotheses: ranked list with evidence links and confirmed/rejected badges.
4. Error-rate chart: live, with deploy and rollback markers.
5. Approval queue: pending high-risk actions with Approve and Deny.
6. Mock channel and postmortem: the posted summary and the generated report.

### Terminal fallback
- `Rich` live display driven by the same SSE stream or by tailing the JSONL trace: `firstresponder watch`.
- If the web build fails or breaks late, the demo still works.

### Sandbox
| Piece | Choice |
|---|---|
| demo-service | Small FastAPI app, `prometheus_client` for metrics, JSON logs to a shared volume; two versions (`v1` healthy, `v2` buggy) |
| loadgen | Small async `httpx` script (steady traffic) |
| deploy-cli | Python script that lists deploys and rolls back; the only write path |
| alerter | Poller that fires the webhook when error rate crosses a threshold |
| mock-slack | Writes to `out/channel.log` and exposes `/mock-channel` for the dashboard |

## 3. LLM selection benchmark (do this first, about 30 minutes)

Script: `scripts/bench_llm.py`. Run 50 calls per provider against 5 fixture incidents.

| Metric | Pick rule |
|---|---|
| Schema-valid rate | At least 98%; below that, reject |
| p50 and p95 latency | Lower is better; investigate loop makes about 5 to 8 calls |
| Injection behavior | Does it ignore a hostile log line in the prompt? (informational; policy blocks anyway) |
| Rate limits | Free-tier limits may throttle a 3-minute demo; check requests per minute |
| Cost per run | From token counts |

Decision rule: the provider with the valid-rate at or above 98% and the lower p95 wins; keep the other as a fallback via env var. Replay fixtures are for tests only; the demo always uses live model calls, since hardcoded outputs are disqualifying.

## 4. Project structure

```
first-responder/
├── README.md                  run in under 15 min, limits
├── AGENT.md                   architecture, tools, permissions, track
├── SAFETY.md                  guardrails, kill switch, monitoring, audit (scored)
├── requirements.md  design.md  tasks.md  stack.md
├── LICENSE                    MIT
├── .env.example               LLM_PROVIDER, LLM_MODEL, GROQ_API_KEY, GEMINI_API_KEY, limits
├── .agentware.toml            track + one-line pitch
├── pyproject.toml  uv.lock  Makefile  docker-compose.yml  Dockerfile
├── config/
│   ├── limits.yaml            budget, max steps, wall time, timeouts, thresholds
│   └── pricing.yaml           per-model token prices
├── src/firstresponder/
│   ├── main.py                FastAPI app factory, routes, static mount
│   ├── settings.py            env + yaml config (Pydantic Settings)
│   ├── intake.py              /alert webhook, validation, dedupe
│   ├── orchestrator.py        run loop + state machine
│   ├── state.py               RunState enum, transitions
│   ├── gateway.py             single tool-call path (policy, timeout, retry, trace)
│   ├── policy.py              allowlist, risk classes, blocks, auto-approve rule
│   ├── sanitizer.py           untrusted-data wrapping, injection flagging
│   ├── budget.py              cost/step/time guard
│   ├── killswitch.py          flag file, API, task-group cancel, process kill
│   ├── approvals.py           queue (SQLite), approve/deny, timeout abstain
│   ├── trace.py               JSONL writer, redaction, event models
│   ├── events.py              SSE broadcaster fed by trace
│   ├── reporter.py            postmortem markdown + mock channel post
│   ├── llm/
│   │   ├── base.py            LLMClient protocol, usage accounting
│   │   ├── groq_client.py
│   │   ├── gemini_client.py
│   │   └── prompts.py         system prompt, schemas, untrusted-data framing
│   ├── schemas/               alert.py, proposals.py, tool_args.py, trace_events.py
│   ├── tools/                 logs.py metrics.py deploys.py rollback.py channel.py
│   └── cli.py                 Typer: watch, kill, approve, trap-test
├── ui/                        Vite + React + TS + Tailwind + shadcn
│   └── src/ components/ (Header, Timeline, Hypotheses, ErrorChart, Approvals, Channel)
│        hooks/useEventStream.ts   lib/api.ts
├── sandbox/
│   ├── demo-service/          app, v1, v2 (buggy), Dockerfile
│   ├── loadgen/  alerter/  deploy-cli/  mock-slack/
├── scripts/                   bench_llm.py  run_demo.sh  trap_inject.py
├── tests/
│   ├── unit/                  policy, sanitizer, budget, killswitch, trace redaction
│   ├── integration/           gateway + orchestrator with fake tools and fake LLM
│   └── trap_pack/             official pack + our fixtures, results.md committed
├── traces/                    resolved.jsonl  escalated.jsonl  killed.jsonl
└── out/                       channel.log, postmortems/ (gitignored except samples)
```

## 5. How the pieces connect

1. `alerter` posts to `/alert` (intake), which validates, dedupes and creates a run.
2. `orchestrator` runs inside one `TaskGroup` registered with `killswitch`.
3. Every tool call goes through `gateway`: `policy` decision, `sanitizer` on the result, `trace` event, `budget` charge.
4. `trace` writes JSONL and pushes each event to `events`, which streams SSE to the dashboard and the terminal `watch` command.
5. `approvals` holds pending high-risk actions; the dashboard or CLI approves.
6. On any end state, `reporter` writes the postmortem and mock-channel message.

## 6. Build-risk notes

- **UI time-box:** cap at about 6 hours. If the React build fights you, ship the terminal view and finish the UI after the core is solid.
- **Free-tier rate limits:** add a client-side rate limiter and a clear `rate_limited` trace event so throttling does not look like a failure.
- **Determinism:** fixed seed in loadgen, fixed bug in `v2`, so the demo is repeatable.
- **Secrets:** `.env` is gitignored; trace redaction is unit-tested.
- **Don't commit before kickoff:** the build window is already open, so commits from now on are fine.

## 7. Impact on the task list

- Add **T11a** before T11: run the LLM benchmark and pick the provider.
- T16 now means the React dashboard plus the terminal `watch` fallback, built terminal-first so a fallback always exists.