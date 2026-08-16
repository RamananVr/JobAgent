# Implementation Plan — Unattended Auto-Apply with Scheduler

Design: `docs/plans/2026-08-16-unattended-auto-apply-design.md`
Branch: `main` (currently) — implementation should move to a feature branch first.

Each task is small, test-first, independently verifiable. Order is by dependency.
`[test]` tasks are explicit. Reuse existing code; add no new answer/fill logic.

## Phase 1 — Safety gate (pure, no browser)

1. `[test]` Add `tests/test_auto_decide.py` with the clean-plan → submit case and
   one queue case per reason (missing-required, consent/untouchable, blocker,
   ungrounded). Red first.
2. Add `src/job_agent/apply/auto.py` with `AutoDecision` dataclass and pure
   `auto_decide(plan, blockers) -> AutoDecision`. Reuse `FillPlan.missing_required()`,
   the existing `_UNTOUCHABLE_REASONS` markers, and the blocker list shape from
   `handoff.detect_blockers`. Green.
3. `[verify]` Run `pytest tests/test_auto_decide.py` — all green.

## Phase 2 — Tracker `queued` status

4. `[test]` Extend `tests/test_tracker*` : a `queued` record round-trips through
   `load_applications`/`update_status` and is counted by `applied_markers` as
   in-flight (so it is not re-attempted).
5. Add `queued` to the `Status` type + `APPLIED_STATUSES` in
   `src/job_agent/apply/tracker.py`. Update the status docstring.
6. `[verify]` Run the tracker tests — green.

## Phase 3 — Batch orchestrator

7. `[test]` Add `tests/test_auto_batch.py` with a fake page + injectable decision:
   (a) clean job → `run_submit` called with `submit_flag=True` + APPROVE;
   (b) blocked job → logged `queued`, submit NEVER called;
   (c) crash on one job → logged `failed`, loop continues to next;
   (d) already-applied job → skipped;
   (e) dry-run (missing an opt-in flag) → nothing submitted.
8. Add `run_auto_batch(cfg)` + `AutoBatchConfig` to `auto.py`, factoring the
   shared open→fill→plan steps out of `runner._run_flow` (extract a helper both
   can call, rather than duplicating). Per-job try/except mirrors `run_apply`.
9. `[verify]` Run `pytest tests/test_auto_batch.py` — green.

## Phase 4 — CLI wiring

10. Add the `auto` subparser in `src/job_agent/cli.py` (`--limit` default 10,
    `--profile`, `--submit`, `--yes-i-understand-unattended`, `--out-dir`) and a
    `_cmd_auto` that: runs `search` to refresh `last_search.json`, then
    `run_auto_batch`. Enforce the double opt-in → dry-run otherwise.
11. `[test]` Add a CLI-level test: `auto` with neither opt-in flag performs a
    dry-run (no submit); with both, it reaches the submit path (mock the browser).
12. `[verify]` `python -m job_agent auto --limit 1` (dry-run, no flags) against
    `last_search.json` — prints would-submit/queued decisions, sends nothing.

## Phase 5 — Scheduler artifact + docs

13. Add `scripts/schedule_auto.ps1` (or a `schtasks` `.xml`) that registers a
    **disabled**, dry-run Windows Task Scheduler job, with commented steps to
    enable real submit. No custom daemon.
14. Update `README.md`: document the `auto` subcommand, the double opt-in, the
    `queued` status/queue, and the scheduler setup — dry-run-first.
15. `[verify]` Full `pytest -q` green (minus the pre-existing Windows path-sep
    failures in `test_apply_filler.py`, unrelated to this work).

## Phase 6 — Manual verification (dry-run only)

16. End-to-end dry-run: refresh search, run `auto` dry-run over the live 42-job
    set, confirm the decisions log distinguishes clean vs queued correctly and
    that NOTHING was submitted. Do not enable real unattended submit as part of
    implementation — that is the user's explicit, separate action.

## Guardrails

- Never weaken/disable a test to go green.
- Do not implement any blocker-bypass (captcha/login/consent/fabrication).
- `run_submit` stays unchanged — reuse, don't fork the submit gate.
- Real unattended submit is enabled by the USER, after dry-run inspection — the
  implementation ships it disabled/dry-run by default.
