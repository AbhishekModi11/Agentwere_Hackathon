# First Responder

First Responder is a sandboxed on-call incident agent for Agentware 2026, Track 5. The runnable demo currently covers the Compose sandbox, authenticated alert intake on the host, and local JSONL traces. Investigation, remediation, and reporting are pending.

## Judge quickstart

Allow 15 minutes for setup with Python 3.11+, `uv`, and a running Docker engine with Compose v2 already installed. First-time dependency and image downloads can affect timing. Run from the repository root. The default Compose services are the demo service and traffic generator. Leave the `full` profile off for host intake because its alerter points to an `agent` container that Compose does not define.

### Windows PowerShell

In terminal 1:

```powershell
uv sync
docker compose -p firstresponder-sandbox up -d --build
$env:ALERT_WEBHOOK_TOKEN = [guid]::NewGuid().ToString('N')
$env:ALERT_WEBHOOK_TOKEN
uv run uvicorn firstresponder.main:create_local_app --factory --host 127.0.0.1 --port 8080
```

In terminal 2, paste the generated local token at the prompt:

```powershell
$token = Read-Host 'Local alert token from terminal 1'
$body = @{
    service = 'demo-service'
    metric = 'error_rate'
    value = 0.2
    threshold = 0.1
    window_seconds = 60
    fired_at = [DateTimeOffset]::UtcNow.ToString('o')
    source = 'manual-demo'
} | ConvertTo-Json -Compress
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8080/alert -Method Post -ContentType 'application/json' -Headers @{'X-Alert-Token' = $token} -Body $body
Get-Content out/intake.jsonl -Tail 10 -Wait
```

### Linux / macOS

In terminal 1:

```sh
uv sync
docker compose -p firstresponder-sandbox up -d --build
export ALERT_WEBHOOK_TOKEN="$(uv run python -c 'import secrets; print(secrets.token_hex(16))')"
printf '%s\n' "$ALERT_WEBHOOK_TOKEN"
uv run uvicorn firstresponder.main:create_local_app --factory --host 127.0.0.1 --port 8080
```

In terminal 2, paste the generated local token at the prompt:

```sh
printf 'Local alert token from terminal 1: '
IFS= read -r token
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8080/alert \
  -H "X-Alert-Token: $token" -H 'Content-Type: application/json' \
  --data "{\"service\":\"demo-service\",\"metric\":\"error_rate\",\"value\":0.2,\"threshold\":0.1,\"window_seconds\":60,\"fired_at\":\"$(date -u +%Y-%m-%dT%H:%M:%SZ)\",\"source\":\"manual-demo\"}"
tail -n 10 -f out/intake.jsonl
```

The manual alert supplies sample metric values to exercise intake. Expect HTTP 202 and an `incident_started` event. The standalone callback completes without investigating. Use Ctrl+C to stop the trace viewer and host API. Stop the sandbox with `docker compose -p firstresponder-sandbox down`.

### Groq and operator commands

The planned model path uses the judge's own Groq key. The local intake path makes no model call and needs no Groq key. For future model configuration, set `LLM_PROVIDER=groq`, `LLM_MODEL`, and `GROQ_API_KEY` in the ignored local `.env`. Create it from `.env.example` with `Copy-Item .env.example .env` in PowerShell or `cp .env.example .env` on Linux/macOS, then enter the key locally. The client and model selection are pending.

Terminal trace following works with the shell commands above. The dedicated `watch` command, live monitor, approval queue, and CLI `approve` are pending. See [AGENT.md](AGENT.md) and [SAFETY.md](SAFETY.md) for the tool and safety boundaries.

## Verification

Run `uv run pytest -q`, `uv run ruff check .`, and `uv run ruff format --check .`. Docker integration tests may skip when Docker is unavailable. Run the local sanitizer fixture tests with `uv run pytest -q tests/unit/test_sanitizer.py`. Official Trap Pack fixtures and results and sample run traces are pending. `make trap` is pending.

## TODO

- Wire Groq, investigation, sandbox remediation, approvals, and reporting into the host run.
- Add terminal `watch` and CLI `approve`, then time the complete fresh-clone flow.
- Commit real run traces and official Trap Pack results.
