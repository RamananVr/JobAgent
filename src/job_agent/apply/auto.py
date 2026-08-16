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

from dataclasses import dataclass
from collections.abc import Sequence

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

    Submit only if BOTH hold:
      - no page blocker (login / account / captcha) was detected, and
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

    return AutoDecision(submit=True)
