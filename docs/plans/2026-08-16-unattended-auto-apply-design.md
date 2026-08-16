# Unattended Auto-Apply with Scheduler — Design

**Date:** 2026-08-16
**Status:** Approved (brainstorming complete; implementation plan to follow)

## Goal

Add a fully unattended end-to-end mode: discover → tailor → fill → submit, with
no per-job human review, driven on a schedule.

## Requirements (from clarifying dialogue)

1. **End-to-end, no review** — the automation submits without a per-job approval
   pause.
2. **Queue-don't-bypass** — jobs that hit a wall (login / account creation /
   captcha / consent-legal box / a question with no grounded answer) are NOT
   defeated. They are auto-skipped into a human review queue; only clean jobs
   auto-submit. Explicitly NOT doing: captcha solving, stored-credential
   auto-login, auto-ticking consent, LLM-fabricating ungrounded answers.
3. **Grounded-only answers** — a job auto-submits only if every field was filled
   from the answer bank, career facts, or an honesty-gate-passing draft. Any
   fabrication risk → queue.
4. **Scheduler** — discovery + auto-apply run unattended on an interval.

> **Scout note:** Microsoft Scout (desktop AI-agent app) was considered as the
> driver but explicitly dropped. No MCP server / Scout automation folder is in
> scope. The scheduler replaces it as the loop driver.

## Non-goals

- No blocker bypassing (captcha/login/consent/fabrication) — see requirement 2.
- No parallel browsers — sequential, one at a time.
- No always-on Python daemon — a per-run invocation under the OS scheduler.
- No new answer/fill logic — the gate only READS the plan existing code produces.

## Architecture

```
OS scheduler (Windows Task Scheduler)
  └─ python -m job_agent auto --submit --yes-i-understand-unattended --limit N
       ├─ search()                     refresh data/last_search.json (existing)
       └─ run_auto_batch(cfg):
            for each not-already-applied job (dedup via applied_markers):
              tailor(job_id)                              (existing)
              open_browser → goto apply_url               (existing)
              detect_blockers(page)                       (existing handoff)
              read_form → build_fill_plan → apply_drafts  (existing filler)
              decision = auto_decide(plan, blockers)      ← NEW pure gate
              if decision.submit:
                 apply_plan(page, plan)
                 run_submit(submit_flag=True, APPROVE)    (existing two-lock gate)
                 → status "submitted"
              else:
                 → status "queued", reason=decision.reason (nothing sent)
              log to data/applications.json               (existing tracker)
```

### Component 1 — `auto_decide` safety gate (the heart)

New **pure function** in `src/job_agent/apply/auto.py`:

```
auto_decide(plan: FillPlan, blockers) -> AutoDecision(submit: bool, reason: str)
```

Submit only if ALL hold:
- `plan.missing_required()` is empty (no required field blank),
- no `unfilled` field carries an untouchable reason (consent / EEO / credential /
  visa — reuses existing `_UNTOUCHABLE_REASONS`),
- `blockers` is empty (no login / captcha / account wall),
- no planned value is ungrounded (ungrounded drafts already land in `unfilled`,
  so this falls out for free).

Otherwise `submit=False` with an aggregated human-readable `reason`. Pure, no
browser/IO → fully unit-testable. **No LLM in the decision path.**

### Component 2 — `run_auto_batch` orchestrator + `auto` CLI command

- Mirrors `_run_flow` but swaps interactive `request_approval` for `auto_decide`.
- Reuses `run_submit` UNCHANGED — the two-lock submit gate still fires; the
  orchestrator supplies both locks only for clean jobs. Blocked jobs never reach
  a satisfied gate.
- New CLI subcommand `auto` with flags: `--limit N` (default 10, hard cap),
  `--profile`, `--submit`, `--yes-i-understand-unattended`, `--out-dir`.
- **Double opt-in:** without BOTH `--submit` and `--yes-i-understand-unattended`
  the command runs as a **dry-run** (fills + decides + logs what it WOULD submit,
  sends nothing). Dry-run is the safe test path.

### Component 3 — Tracker: new `queued` status

Add `queued` alongside `submitted`/`paused`/`failed`. Counts as "in flight" for
`applied_markers` so a job is never re-attempted. Dashboard applications view
surfaces the queue for human follow-up.

## Error handling & resilience

- **Per-job isolation** — each job wrapped like existing `run_apply`
  (logged in-progress up front, resolved to submitted/queued/failed; crash on one
  job logs `failed` and the loop CONTINUES). Same pattern as `search.run()`'s
  "one board must never break the run".
- **Idempotency / no double-submit** — skip any job already
  submitted/queued/in-flight via `applied_markers`. Makes re-runs and overlapping
  scheduled fires safe. Critical safety property.
- **Fill-failure degrades to queue** — a field that fails on the live page is
  demoted to `unfilled` (existing), so `auto_decide` sees a gap and queues rather
  than submitting a half-filled form.
- **Hard per-batch cap** (`--limit`, default 10) — an unattended run cannot fire
  hundreds of applications.
- **Full audit trail** — `data/applications.json` + `apply_log.jsonl` + submit
  screenshots (all existing).

## Scheduler

- **Windows Task Scheduler** (user is on Windows) runs the `auto` command on an
  interval. Ship a ready-to-import `schtasks` command / `.xml` — NOT a custom
  daemon (fresh isolated invocation per run > long-lived browser process;
  restart-on-failure and reboot-survival for free).
- Each run = full cycle: `search` refresh, then `auto` batch over new clean
  matches. Idempotency makes duplicate/overlapping fires safe.
- **Notify-on-queue** (small): end-of-run one-line summary of queued jobs; the
  dashboard already lists them. No new notification infra.
- **Safety default:** the scheduled task is created **disabled / dry-run first**.
  Human runs it manually in dry-run, inspects what it would submit, then enables
  real submit. The scheduler is the LAST thing turned on.

## Testing strategy

- `auto_decide` — pure unit tests: clean plan → submit; each blocker/untouchable/
  missing-required/ungrounded case → queue with the right reason.
- `run_auto_batch` — with a fake page + fake decision, assert: clean job calls
  submit with both locks; blocked job logs `queued` and never submits; a crash on
  one job doesn't stop the batch; already-applied job is skipped.
- Dry-run mode — asserts nothing is submitted when either opt-in flag is missing.
- Tracker — `queued` status round-trips and counts as in-flight.

## Risks (acknowledged, accepted by user)

- Unattended submit of a real application under the user's name — mitigated by
  grounded-only + queue-don't-bypass + dry-run-first + per-batch cap, but the
  residual risk (a grounded-but-wrong answer submitted without a human glance)
  is real and accepted.
- ATS terms: submission remains browser-based as the user, no API submit, no
  bot-evasion — consistent with the project's existing stance.
