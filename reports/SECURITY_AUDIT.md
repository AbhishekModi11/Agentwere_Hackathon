# Security audit

Scope: local repository, committed resolved trace, and deterministic sandbox controls. This is a release review for a controlled demo.

| Control | Implementation and evidence |
| --- | --- |
| Dispatch | The gateway validates allowlisted operations before dispatch. Policy blocks destructive identifiers and cross-service writes. The rollback adapter invokes a fixed local Docker executable and command. |
| Human approvals | Authenticated routes use constant-time token comparison. Single-use SQLite records are bound to the original validated call. Resume rechecks policy, arguments, deployment state, and gateway guards. |
| Injection | Logs and deploy evidence are untrusted. Flagged evidence blocks automatic rollback. The custom alert-text drill identified a missing R5.2 intake flag, and no write occurred in that fixture. |
| Stop and retry | Kill latches and blocks new work. Eligible reads have bounded retries. Writes with ambiguous outcomes require verification and are not automatically replayed. A local Windows watcher/reset race was observed. |
| Sandbox and notifications | Documented ports bind to loopback. The sandbox Compose file does not mount a Docker socket. The host needs Docker permission. Notifications target a local mock file only. |
| Trace and credentials | The writer redacts configured secrets and bounds evidence. The Git history scan for common provider credentials and private-key signatures returned no matches. Only the placeholder .env.example appeared in the environment-file history. Signature scanning has limited coverage. |

The dashboard serves persisted traces over same-origin, loopback SSE and renders them as text. Control mutations still require the existing token. The npm audit reported zero vulnerabilities after patching Vite and PostCSS. The read endpoints and build output are intended for local use. The Docker isolation review covered the repository configuration, without certifying the host or image supply chain.
