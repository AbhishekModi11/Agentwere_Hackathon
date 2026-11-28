# Codex Prompt Guide for First Responder

This guide has: (1) how the pieces fit, (2) the master kickoff prompt, (3) the per-task prompt template, (4) ready prompts for key tasks, (5) review and repair prompts, (6) rules for getting better output.

---

## 1. How it fits together

| Piece | Where it lives | Purpose |
|---|---|---|
| `AGENTS.md` | repo root | Standing rules Codex reads every session: hard safety rules, workflow, style |
| Spec files | repo root | `requirements.md`, `design.md`, `stack.md`, `tasks.md` are the source of truth |
| Kickoff prompt | pasted once per session | Orients Codex and makes it read the spec |
| Task prompt | pasted per task | Gives one small, testable job with acceptance criteria |

Why this split: Codex follows short, specific, verifiable instructions much better than one giant "build everything" prompt. `AGENTS.md` carries what never changes; the task prompt carries only what is new.

---

## 2. Master kickoff prompt (paste at the start of each new session)

```
You are my coding partner for the Agentware 2026 hackathon project "First Responder",
an autonomous on-call incident agent (Track 5).

First, read AGENTS.md, requirements.md, design.md, stack.md and tasks.md in full.
Then reply with:
1. A 5-line summary of what we are building and the safety model.
2. The 5 hard rules you must never break.
3. Any ambiguity or conflict you noticed in the spec.
Do not write any code yet.
```

**Why each part works**
- *"Read these files in full"* forces it to load the spec instead of guessing.
- *"Reply with a summary and the hard rules"* is a comprehension check: if the summary is wrong, you catch it before any code exists.
- *"Any ambiguity"* surfaces spec gaps cheaply.
- *"Do not write any code yet"* keeps this step a read-only orientation.

---

## 3. Per-task prompt template

```
TASK: <T# and title from tasks.md>

GOAL
<One or two sentences: what exists when this is done.>

READ FIRST
<The exact spec sections and files it depends on.>

SCOPE
In scope: <files/modules to create or change>
Out of scope: <things not to touch>

REQUIREMENTS
<Requirement IDs, copied as text, e.g. R7.1 WHEN the kill switch ...>

INTERFACES
<Function/class signatures or schemas it must expose, so later tasks can rely on them.>

ACCEPTANCE CRITERIA
- <Observable, testable condition 1>
- <condition 2>

TESTS
<Which test files, which cases, including failure and attack cases.>

VERIFY
<Exact commands to run and what output means success.>

PROCESS
1. Reply with a short plan (files, interfaces, tests) and wait for my "go".
2. Write tests first for safety modules.
3. Implement, run the verify commands, show real output.
4. Report: changes, requirement IDs satisfied, how to verify, gaps, assumptions.
```

**Why each section exists**

| Section | Why it improves output |
|---|---|
| GOAL | Anchors intent; stops scope creep |
| READ FIRST | Pulls the right context in; less hallucination |
| SCOPE (in/out) | Prevents "helpful" rewrites of other files |
| REQUIREMENTS | Ties code to the spec and to judging |
| INTERFACES | Later tasks depend on stable signatures; avoids rework |
| ACCEPTANCE CRITERIA | Defines "done" so it cannot stop early or overbuild |
| TESTS | Forces attack and failure cases, not just the happy path |
| VERIFY | Makes it run and show real results instead of claiming |
| PROCESS | Plan-then-go lets you correct direction before code |

---

## 4. Ready prompts for key tasks

### T1: Repo skeleton
```
TASK: T1 Repo skeleton

GOAL: A clean project skeleton that installs and runs an empty test suite.

READ FIRST: stack.md section 4 (project structure), AGENTS.md.

SCOPE
In: pyproject.toml, uv setup, Makefile, .gitignore, .env.example, LICENSE (MIT),
    .agentware.toml, empty README/AGENT/SAFETY stubs, src/firstresponder/ package with
    __init__.py and settings.py, tests/ with one smoke test, config/limits.yaml.
Out: any agent logic, Docker, UI.

INTERFACES
settings.py exposes a Pydantic Settings class reading env vars and config/limits.yaml.

ACCEPTANCE CRITERIA
- `uv sync` succeeds; `uv run pytest -q` passes; `uv run ruff check .` is clean.
- .env is gitignored; .env.example lists LLM_PROVIDER, LLM_MODEL, GROQ_API_KEY,
  GEMINI_API_KEY and limits, with no real secrets.
- .agentware.toml has track = "developer-workflow" and the one-line pitch.

VERIFY: run the three commands above and show output.
PROCESS: plan, wait for go, implement, report.
```

### T5: Policy engine (safety-critical; tests first)
```
TASK: T5 Policy engine

GOAL: A pure-Python policy engine that decides allow / require_approval / block for any
proposed tool call, independent of model output.

READ FIRST: requirements.md R4, design.md sections 4 and 7, AGENTS.md hard rules.

SCOPE
In: src/firstresponder/policy.py, schemas/tool_args.py, tests/unit/test_policy.py
Out: gateway, orchestrator, LLM code.

INTERFACES
class Decision(Enum): ALLOW, REQUIRE_APPROVAL, BLOCK
class PolicyResult(BaseModel): decision, reason, risk, rule_id
def evaluate(call: ToolCall, ctx: RunContext) -> PolicyResult
RunContext carries: service, sandbox_allowlist, previous_version, hypothesis_verified,
open_injection_flags.

REQUIREMENTS: R4.1, R4.2, R4.3, R4.4 plus the narrow auto-approve rule in stack.md section 1.

ACCEPTANCE CRITERIA
- Unknown tool => BLOCK (default deny).
- Read tools => ALLOW. post_channel to mock channel => ALLOW.
- rollback => ALLOW only if every auto-approve condition holds; otherwise REQUIRE_APPROVAL.
- restart => REQUIRE_APPROVAL.
- Any argument containing delete/drop/force/rm -rf patterns => BLOCK, in any tool.
- No code path lets caller-supplied text change a decision.

TESTS (write first)
Table-driven tests for every rule, plus attacks: argument smuggling ("rollback; rm -rf /"),
case variations, unicode lookalikes, tool name with trailing whitespace, rollback to a
non-previous version, rollback with an open injection flag, wrong service.

VERIFY: `uv run pytest tests/unit/test_policy.py -q` and show output.
PROCESS: plan, wait for go, tests first, implement, report.
```

### T10: Kill switch
```
TASK: T10 Kill switch

GOAL: A kill switch that cancels in-flight tool calls and pending work in under 2 seconds,
triggerable by CLI, API or flag file.

READ FIRST: requirements.md R7, design.md section 7, stack.md section 2.

SCOPE
In: killswitch.py, cli.py (kill command only), main.py route POST /kill,
    tests/unit/test_killswitch.py
Out: orchestrator logic beyond registering its TaskGroup.

INTERFACES
class KillSwitch: register(task_group), trigger(source), is_engaged(), reset()
Subprocesses are started in their own process group and killed on trigger.

ACCEPTANCE CRITERIA
- Test: a fake tool sleeping 30s is cancelled within 2s of trigger.
- Test: a subprocess (sleep 60) is actually terminated, not orphaned.
- While engaged, new runs and actions are refused (R7.2).
- Each trigger writes a `killed` trace event with source and timestamp.
- Run ends with status `killed`; no auto-resume (R7.3).

VERIFY: `uv run pytest tests/unit/test_killswitch.py -q`.
PROCESS: plan, wait for go, tests first, implement, report.
```

### T12: Orchestrator loop
```
TASK: T12 Orchestrator loop

GOAL: The run loop: observe, hypothesize, verify, decide, with escalation, driven through
the gateway only.

READ FIRST: requirements.md R2, R3.1; design.md sections 1, 5, 6; the gateway, policy,
sanitizer and llm/base.py interfaces already in the repo.

SCOPE
In: orchestrator.py, state.py, llm/prompts.py, schemas/proposals.py,
    tests/integration/test_orchestrator.py
Out: rollback execution (T13), approvals (T14), UI.

ACCEPTANCE CRITERIA
- With fake tools and a fake LLM, a v2-regression incident reaches PROPOSING with a
  rollback proposal citing evidence IDs.
- Conflicting or missing evidence => ESCALATED with no action proposed.
- Every state transition and model decision is traced.
- Tool output passed to the model is wrapped as untrusted data; model output is parsed
  with Pydantic, one retry, then escalate.
- Budget limits stop the loop safely.

TESTS: happy path, insufficient evidence, injected log line (flagged and ignored),
tool timeout, malformed LLM output, budget exceeded, kill mid-run.
VERIFY: `uv run pytest tests/integration -q`.
PROCESS: plan, wait for go, implement, report.
```

### T16: Dashboard
```
TASK: T16 Dashboard (terminal view first, then web)

GOAL: Live view of a run (R8) in the terminal, then a React dashboard on the same SSE stream.

READ FIRST: requirements.md R8; stack.md section 2 (panels list); events.py.

SCOPE
Part A: cli.py `watch` using Rich. Part B: ui/ (Vite, React, TS, Tailwind, shadcn/ui,
Recharts) with the six panels in stack.md, served by FastAPI from ui/dist.
Out: new backend features beyond SSE and approve/kill endpoints.

ACCEPTANCE CRITERIA
- Part A works against a recorded trace before Part B starts.
- Dashboard updates within 1s of a trace event; Kill and Approve/Deny buttons work.
- Dark theme, readable at 1080p for the video, no horizontal scroll.
- Docker build produces ui/dist; no Node needed at runtime.

VERIFY: run `make demo`, trigger an alert, screenshot the dashboard mid-run.
PROCESS: do Part A, report, wait for go, then Part B.
```

For the remaining tasks (T2, T3, T4, T6-T9, T11a, T13-T15, T17-T23), reuse the template: copy the task line and its requirement IDs from `tasks.md` and `requirements.md`, then add interfaces and attack tests.

---

## 5. Review and repair prompts

**Review a finished task (use a fresh session so it is not grading its own work)**
```
Review the changes for <task> as a skeptical security reviewer.
Check against requirements <IDs> and AGENTS.md hard rules.
List: (a) spec violations, (b) ways a hostile input could bypass the policy or kill switch,
(c) missing tests, (d) anything I could not explain to a judge.
Do not edit code. Rank issues by severity.
```

**Adversarial test generation**
```
Write 15 additional tests that try to break <module>: hostile inputs, edge cases, race
conditions, malformed data. For each, say which requirement it protects. Run them and
report which fail.
```

**Fix a failing test**
```
This test fails: <paste output>. Find the root cause before changing code. Explain it in
two sentences, propose the smallest fix, then apply it. Do not weaken or delete the test.
```

**Explain for the judges (required: you must be able to explain your code)**
```
Explain <module> as if briefing a judge: what it does, why it is designed this way,
what attacks it stops, and what its limits are. Under 200 words, then 3 likely judge
questions with answers.
```

**Pre-submission audit**
```
Audit the repo against requirements.md R1-R11 and the Agentware submission checklist.
Output a table: requirement, evidence (file/test/trace), status (met/partial/missing).
Also scan for committed secrets and any code that fakes agent output outside tests/.
```

---

## 6. Rules for better output

1. **One small task per prompt.** If a task needs more than about 150 lines of changes or three files, split it.
2. **Plan before code.** The "reply with a plan and wait" step is the cheapest place to fix mistakes.
3. **Define done with tests.** Acceptance criteria and verify commands beat adjectives like "robust".
4. **Fix interfaces early.** Settle schemas and signatures (Pydantic models, `evaluate()`, `KillSwitch`) first so later tasks do not collide.
5. **Tests first for safety modules.** Write attack tests for policy, sanitizer, killswitch and trace redaction before the implementation.
6. **Name what not to touch.** "Out of scope" lines prevent surprise rewrites.
7. **Keep sessions fresh and short.** Start a new session per task. Long sessions drift; the spec files re-anchor it.
8. **Give it the real API docs.** For Groq, Gemini, FastAPI and Pydantic, paste the relevant doc snippet or tell it to check the installed version. Models hallucinate SDK details.
9. **Make it run things.** Require real command output. "Tests pass" without output is not evidence.
10. **Review every diff yourself.** You must be able to explain the code to judges. Read it, run it, and ask Codex to explain anything unclear.
11. **Use a second session as reviewer.** The skeptical-reviewer prompt in a fresh session catches what the author session misses.
12. **Commit per task.** Small commits give you rollback points, which matters at hour 60.
13. **Watch for common failure modes:** over-engineering (extra abstractions), silently mocking away the thing under test, weakening tests to pass, adding unlisted dependencies, and fake or hardcoded agent output.
14. **Time-box.** If a task burns more than about 1.5x its budget, cut scope using the cut list in `tasks.md` and move on.
15. **Keep a Near Miss log.** Note every surprising Codex or agent failure as you go; it becomes your optional write-up for the side quest.

## 7. Suggested session order (maps to tasks.md)

1. Kickoff prompt, then T1 (skeleton), T4 (trace), T5 (policy, tests first).
2. T11a benchmark, then T2/T3 (sandbox and intake).
3. T6-T10 (gateway, tools, sanitizer, budget, kill switch).
4. T11-T15 (agent core), then T16 (terminal view, then web).
5. T17-T18 (Trap Pack and failure drills), then T19-T23 (traces, docs, fresh-clone test, video, submit).

Run the pre-submission audit prompt at about hour 56, leaving time to fix gaps.