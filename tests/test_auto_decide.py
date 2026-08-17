"""The unattended auto-submit safety gate — pure decision over a FillPlan."""

from __future__ import annotations

from job_agent.apply.auto import AutoDecision, auto_decide
from job_agent.apply.fields import FieldType, FormField, PlannedFill, Unfilled
from job_agent.apply.filler import FillPlan
from job_agent.apply.handoff import Blocker, BlockerKind


def _field(selector="#f", label="Field", required=False, ftype=FieldType.TEXT):
    return FormField(selector=selector, field_type=ftype, label=label, required=required)


def _grounded_plan():
    """A plan where every field is filled from a grounded source, nothing unfilled."""
    return FillPlan(
        planned=(
            PlannedFill(_field("#email", "Email"), "me@example.com", "career_facts.email"),
            PlannedFill(_field("#resume", "Resume", required=True, ftype=FieldType.FILE),
                        "/out/resume.pdf", "resume"),
        ),
        unfilled=(),
    )


def test_clean_grounded_plan_with_no_blockers_submits():
    decision = auto_decide(_grounded_plan(), blockers=())
    assert isinstance(decision, AutoDecision)
    assert decision.submit is True
    assert decision.reason == ""


def test_missing_required_field_queues():
    plan = FillPlan(
        planned=(),
        unfilled=(Unfilled(_field("#name", "Name", required=True),
                           "no matching answer in the answer bank (pause to fill by hand)"),),
    )
    decision = auto_decide(plan, blockers=())
    assert decision.submit is False
    assert "required" in decision.reason.lower()


def test_consent_unfilled_queues():
    plan = FillPlan(
        planned=(PlannedFill(_field("#email"), "me@example.com", "career_facts.email"),),
        unfilled=(Unfilled(_field("#consent", "I agree to terms"),
                           "legal consent/acknowledgment — never auto-filled (check it yourself)"),),
    )
    decision = auto_decide(plan, blockers=())
    assert decision.submit is False
    assert "consent" in decision.reason.lower()


def test_credential_unfilled_queues():
    plan = FillPlan(
        planned=(),
        unfilled=(Unfilled(_field("#pw", "Password"),
                           "credential field — never auto-filled (log in yourself)"),),
    )
    assert auto_decide(plan, blockers=()).submit is False


def test_self_identification_unfilled_queues():
    plan = FillPlan(
        planned=(),
        unfilled=(Unfilled(_field("#gender", "Gender"),
                           "self-identification — no option matches the banked answer"),),
    )
    assert auto_decide(plan, blockers=()).submit is False


def test_free_text_unfilled_queues():
    plan = FillPlan(
        planned=(),
        unfilled=(Unfilled(_field("#essay", "Why us?"),
                           "free-text question — no prepared answer (pause to answer)"),),
    )
    assert auto_decide(plan, blockers=()).submit is False


def test_blocker_present_queues_even_with_clean_plan():
    decision = auto_decide(
        _grounded_plan(),
        blockers=(Blocker(kind=BlockerKind.CAPTCHA, detail="matched 'captcha' on the page"),),
    )
    assert decision.submit is False
    assert "captcha" in decision.reason.lower()


def test_reason_names_the_blocking_field_or_blocker():
    """The queue reason must be human-actionable, not just 'blocked'."""
    plan = FillPlan(
        planned=(),
        unfilled=(Unfilled(_field("#essay", "Describe a project"),
                           "free-text question — no prepared answer (pause to answer)"),),
    )
    reason = auto_decide(plan, blockers=()).reason
    assert "Describe a project" in reason  # names the field so a human knows what to finish


def test_empty_plan_never_submits():
    """A plan with nothing planned means the form was not actually read (e.g. the
    apply form is behind an 'Apply' click). Must queue, never submit."""
    decision = auto_decide(FillPlan(planned=(), unfilled=()), blockers=())
    assert decision.submit is False
    assert "no fields" in decision.reason.lower() or "empty" in decision.reason.lower()
