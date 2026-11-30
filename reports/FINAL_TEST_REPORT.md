# Final test report

## Release candidate verification

After adding the dashboard, the Docker-backed suite reported 230 passed, 1 skipped, and 1 xfailed in 107.22 seconds. The official-fixture skip and R5.2 expected failure are unchanged. Ruff passed. Chrome rendered the recorded resolved trace over SSE, displayed the 1,598 recorded tokens, and fit a 390-pixel viewport without console errors. The isolated browser test observed HTTP 401 for an unauthenticated stop, HTTP 200 for the authenticated approval queue, and a successful authenticated stop and reset.

An anonymous release clone, locked Python dependency installation, CLI check, and terminal snapshot took 10.49 seconds. A fresh isolated sandbox build, startup, and healthy v1 response took 12.42 seconds separately. The locked frontend also built successfully in Docker without host Node.js. These checks did not use a live provider.

The Docker-backed Windows release run executed all three Docker integration tests. Result: 228 passed, 1 skipped, 1 xfailed in 107.26 seconds. The skip came from the absent official sanitizer fixture parameter set. The custom alert override fixture was expected to fail because intake does not emit an injection flag for its alert text. The fixture verified that no write ran. This run included the custom Trap Pack tests.

The separate offline collection recorded 225 passed, 4 skipped, 1 xfailed in 18.47 seconds. The additional skips were the three Docker integration tests.

An earlier Docker-backed run at 728c229 passed all three Docker integration tests and the gateway retry regression. Overall it recorded 205 passed, 1 failed, and 1 skipped. The Windows watcher test failed because reset raced kill completion. That result is historical evidence for the sandbox, separate from the release candidate.

## Recorded live recovery

The committed resolved trace records an R4.7 policy-approved sandbox rollback and a RESOLVED outcome with reason recovered. The elapsed time from incident intake to terminal state was 8.327 seconds. The one live run used Groq openai/gpt-oss-20b, with 901 and 697 total tokens per call, 1,598 combined. Configured token pricing estimates the run at USD 0.000165525. This is an estimate based on recorded usage.

At 728c229, integration tests measured cancellation in 0.043 seconds for slow work, 0.052 seconds during retry, and 0.030 seconds while waiting for approval. A Windows test confirmed process-tree exit in 0.386 seconds. These are local test measurements. A live kill during actual rollback has no committed evidence.

## Coverage and outstanding work

Local fixtures cover conflicting evidence, hostile logs, malformed metrics, bounded retries, duplicate alerts, unauthorized writes, approval expiry, budget limits, kill and admission, trace reconstruction, and postmortems. Test tools and fixture model behavior are distinct from the recorded Groq run. A clean installation with a judge-supplied key, a fresh live postmortem, and the three-minute recording remain open. No official Trap Pack results are available.
