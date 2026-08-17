"""The unattended auto-apply engine.

Two pieces:

- :func:`auto_decide` — a PURE gate that decides whether a filled form may be
  submitted with no human in the loop. It reads the ``FillPlan`` the existing
  fill pipeline produced plus any page blockers, and says submit-or-queue. It
  adds NO answer logic: every value in ``plan.planned`` already came from a
  grounded source (answer bank / career facts / honesty-gate draft), and every
  field the pipeline could not ground honestly is already in ``plan.unfilled``.
  So the safe rule is simply: submit iff there are no blockers and nothing was
  left unfilled.

- (Phase 3) ``run_auto_batch`` — the orchestrator that drives many jobs through
  fill → ``auto_decide`` → the existing two-lock submit.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from collections.abc import Callable, Sequence

from job_agent.apply.answer_bank import AnswerBank, Contact
from job_agent.apply.filler import FillPlan
from job_agent.apply.handoff import Blocker


@dataclass(frozen=True)
class AutoDecision:
    """The gate's verdict. ``submit`` True means safe to send unattended;
    otherwise ``reason`` is a human-readable explanation for the review queue."""

    submit: bool
    reason: str = ""


def auto_decide(plan: FillPlan, blockers: Sequence[Blocker] = ()) -> AutoDecision:
    """Decide whether ``plan`` may be submitted unattended. Pure — no browser/IO.

    Submit only if ALL hold:
      - no page blocker (login / account / captcha) was detected,
      - at least one field was actually filled (a wholly empty plan means the
        form was never read — e.g. the real application is behind an "Apply"
        click — and must never be treated as a clean submit), and
      - nothing was left unfilled (every field is grounded; anything the
        pipeline could not honestly fill — consent, credential, EEO, free-text,
        no-match — is in ``plan.unfilled`` and forces a queue).

    Required-but-blank fields are a subset of ``unfilled`` and are named first in
    the reason because they are the hardest blockers for a human to spot.
    """
    if blockers:
        detail = ", ".join(f"{b.kind.value} ({b.detail})" for b in blockers)
        return AutoDecision(submit=False, reason=f"page blocker(s): {detail}")

    if plan.unfilled:
        missing_required = plan.missing_required()
        lead = missing_required if missing_required else plan.unfilled
        parts = [f"{u.field.describe()} — {u.reason}" for u in lead]
        return AutoDecision(submit=False,
                            reason="left unfilled: " + "; ".join(parts))

    if not plan.planned:
        return AutoDecision(submit=False,
                            reason="no fields were filled — the application form was "
                                   "not read (it may be behind an 'Apply' click)")

    return AutoDecision(submit=True)


# --------------------------------------------------------------------------
# Batch orchestrator
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class JobRef:
    """One job to attempt, from a prior search (data/last_search.json)."""

    job_id: str
    apply_url: str
    company: str = ""
    title: str = ""
    source: str = ""


@dataclass(frozen=True)
class AutoBatchConfig:
    """Inputs for an unattended batch run.

    ``submit_flag`` and ``unattended_ack`` are the DOUBLE opt-in: a real submit
    happens only when BOTH are True. Missing either → dry-run (decide + log what
    it WOULD do, send nothing). This mirrors the interactive flow's ``--submit``
    lock and adds a second, unattended-specific confirmation.
    """

    jobs: Sequence[JobRef]
    bank: AnswerBank
    contact: Contact
    submit_flag: bool = False
    unattended_ack: bool = False
    limit: int = 10
    out_dir: Path = field(default_factory=lambda: Path("data/apply"))
    applications_log: Path = field(default_factory=lambda: Path("data/applications.json"))
    #: Resolve the tailored resume PDF for a job, or None. The CLI supplies one
    #: that knows the candidate's name; the default finds nothing, so a job with a
    #: required resume field is queued rather than submitted without one.
    resume_resolver: "Callable[[JobRef], Path | None]" = lambda job: None

    @property
    def is_live(self) -> bool:
        """True only when both opt-in locks are satisfied."""
        return bool(self.submit_flag and self.unattended_ack)


#: Per-job outcome states of a batch run.
AutoStatus = Literal["submitted", "queued", "dry_run", "skipped", "failed"]


@dataclass(frozen=True)
class AutoResult:
    """Per-job outcome of a batch run."""

    job_id: str
    status: AutoStatus
    reason: str = ""


#: A fill seam returns (plan, blockers) for a job. Injectable so tests need no
#: browser; the default opens a real headless page.
FillFn = Callable[[JobRef, "AutoBatchConfig"], tuple[FillPlan, Sequence[Blocker]]]
#: A submit seam performs the real two-lock submit and returns its status string.
SubmitFn = Callable[[JobRef, FillPlan, "AutoBatchConfig"], str]


def run_auto_batch(cfg: AutoBatchConfig, *, fill_fn: FillFn | None = None,
                   submit_fn: SubmitFn | None = None) -> list[AutoResult]:
    """Drive each job through fill → auto_decide → (submit | queue), unattended.

    Safety properties:
      - **Idempotent**: jobs already in flight (see ``applied_markers``) are
        skipped, so re-runs never double-submit.
      - **Isolated**: a crash on one job is logged ``failed`` and the loop
        continues — one bad form never aborts the batch.
      - **Gated**: submit only when ``auto_decide`` says clean AND ``cfg.is_live``;
        otherwise the job is queued (blocked) or dry-run (opt-in missing).
      - **Capped**: at most ``cfg.limit`` jobs are attempted.
    """
    from job_agent.apply.tracker import (
        ApplicationRecord, applied_markers, record_attempt, update_status,
    )

    fill_fn = fill_fn or _default_fill
    submit_fn = submit_fn or _default_submit

    markers = applied_markers(cfg.applications_log)
    results: list[AutoResult] = []
    attempted = 0

    for job in cfg.jobs:
        if attempted >= cfg.limit:
            break
        if _already_in_flight(job, markers):
            results.append(AutoResult(job.job_id, "skipped",
                                      "already applied/queued — not re-attempted"))
            continue

        attempted += 1
        label = job.company or job.title or job.job_id
        attempt_id = record_attempt(cfg.applications_log, ApplicationRecord(
            company=job.company or label, title=job.title, job_id=job.job_id,
            date=datetime.now(timezone.utc).isoformat(), source=job.source,
            status="paused", reason="unattended run in progress"))

        try:
            plan, blockers = fill_fn(job, cfg)
            decision = auto_decide(plan, blockers)
            if not decision.submit:
                update_status(cfg.applications_log, attempt_id, "queued", decision.reason)
                results.append(AutoResult(job.job_id, "queued", decision.reason))
                continue

            if not cfg.is_live:
                reason = "dry-run: clean, would submit (double opt-in not set)"
                update_status(cfg.applications_log, attempt_id, "paused", reason)
                results.append(AutoResult(job.job_id, "dry_run", reason))
                continue

            status = submit_fn(job, plan, cfg)
            update_status(cfg.applications_log, attempt_id, status,
                          "unattended submit")
            results.append(AutoResult(job.job_id, status, "unattended submit"))
        except Exception as exc:  # one bad job must never abort the batch
            update_status(cfg.applications_log, attempt_id, "failed",
                          f"unattended run crashed: {type(exc).__name__}: {exc}")
            results.append(AutoResult(job.job_id, "failed", str(exc)))

    return results


def _already_in_flight(job: JobRef, markers: dict) -> bool:
    from job_agent.apply.tracker import _match_key
    if job.job_id and str(job.job_id) in markers["ids"]:
        return True
    return bool(job.company and job.title
                and (_match_key(job.company), _match_key(job.title)) in markers["pairs"])


def _default_fill(job: JobRef, cfg: AutoBatchConfig) -> tuple[FillPlan, Sequence[Blocker]]:
    """Real fill seam: open a headless page, read + plan the form, detect blockers.

    Imported lazily so tests and non-apply commands never need Playwright. The
    tailored resume is resolved via ``cfg.resume_resolver``; if it returns None
    the resume field stays unfilled and ``auto_decide`` queues the job — it is
    never submitted without a resume.
    """
    from job_agent.apply.browser import open_browser
    from job_agent.apply.filler import build_fill_plan
    from job_agent.apply.form_reader import read_form
    from job_agent.apply.handoff import detect_blockers

    resume = cfg.resume_resolver(job)
    with open_browser(headless=True) as page:
        page.goto(job.apply_url, wait_until="load")
        blockers = detect_blockers(page.inner_text("body"))
        if blockers:
            return FillPlan(), blockers
        fields = read_form(page)
        plan = build_fill_plan(fields, cfg.bank, cfg.contact, resume)
        return plan, ()


def _default_submit(job: JobRef, plan: FillPlan, cfg: AutoBatchConfig) -> str:
    """Real submit seam: fill the live form and run the existing two-lock submit.

    If any planned field fails to enter on the live page (``apply_plan`` returns
    it), the form is now partially filled — a required field could be blank — so
    we ABORT without clicking submit and return ``"queued"``. Submitting a
    partial application unattended is exactly the failure this guards against.
    """
    from job_agent.apply.browser import open_browser
    from job_agent.apply.filler import apply_plan
    from job_agent.apply.review import Decision, ReviewOutcome
    from job_agent.apply.submit import run_submit

    with open_browser(headless=True) as page:
        page.goto(job.apply_url, wait_until="load")
        failed = apply_plan(page, plan)
        if failed:
            return "queued"  # a planned field didn't land — never submit a partial form
        outcome = ReviewOutcome(Decision.APPROVE, plan)
        result = run_submit(page, plan, outcome, submit_flag=cfg.submit_flag,
                            submit_selector="button[type='submit'], input[type='submit'], button#submit",
                            screenshot_dir=Path(cfg.out_dir), job_label=job.company or job.job_id)
    return "submitted" if result.did_submit else "paused"
