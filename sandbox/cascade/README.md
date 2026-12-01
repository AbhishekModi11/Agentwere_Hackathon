# Configuration cascade demo

This is the selected First Responder demo. It is a local exercise inspired by the [Cloudflare postmortem](https://blog.cloudflare.com/18-november-2025-outage/). Feature counts and services belong to the synthetic lab.

From the repository root in PowerShell:

```powershell
uv sync --locked
docker build --output type=local,dest=ui/dist ui
$env:CASCADE_CONTROL_TOKEN = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
$env:CASCADE_RECOVERY_TOKEN = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
$env:AUTO_APPROVE_ROLLBACK = 'true'
docker compose -p firstresponder-cascade -f sandbox/cascade/compose.yml up -d
uv run uvicorn firstresponder.cascade:create_cascade_app --factory --host 127.0.0.1 --port 18081
```

Open [the cascade dashboard](http://127.0.0.1:18081/cascade). Enter the operator token in the Emergency stop panel. Keep the recovery token private. The dashboard starts monitoring when the agent starts.

1. **Test guardian** generates an oversized configuration and shows that the guard protected the healthy proxies.
2. **Reset sandbox**, then **Inject cascade**. Watch the topology and HTTP samples. The monitor should trigger one incident automatically. The agent pauses distribution, quarantines the faulty configuration, verifies a canary, then restores the remaining replicas.
3. Use **Incident History** to open the completed run and postmortem. The trace is stored at `out/cascade/trace.jsonl`.
4. For a separate failure drill, reset and use **Inject failed canary**. Verify escalation and paused distribution before resetting again.

Both write credentials are local. Stopping this lab uses its separate Compose project name. The existing First Responder demo on port 8080 is unaffected.

```powershell
docker compose -p firstresponder-cascade -f sandbox/cascade/compose.yml down
```
