"""The unattended batch orchestrator: fill many jobs, auto-submit the clean ones."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_agent.apply.answer_bank import AnswerBank, Contact
from job_agent.apply.auto import AutoBatchConfig, JobRef, run_auto_batch
from job_agent.apply.fields import FieldType, FormField, PlannedFill, Unfilled
from job_agent.apply.filler import FillPlan
from job_agent.apply.handoff import Blocker, BlockerKind
from job_agent.apply.tracker import load_applications

BANK = AnswerBank.model_validate({"authorized_us": True, "requires_sponsorship": False})
CONTACT = Contact(name="Jordan Rivers", email="j@example.com", phone="1")


def _clean_plan():
    return FillPlan(planned=(PlannedFill(
        FormField("#email", FieldType.TEXT, "Email"), "j@example.com",
        "career_facts.email"),), unfilled=())


def _blocked_plan():
    return FillPlan(planned=(), unfilled=(Unfilled(
        FormField("#essay", FieldType.TEXT, "Why us?"),
        "free-text question — no prepared answer (pause to answer)"),))


def _job(job_id, company="Acme", title="ML Engineer"):
    return JobRef(job_id=job_id, apply_url=f"https://x/{job_id}", company=company,
                  title=title, source="greenhouse")


def _cfg(tmp_path, jobs, **kw):
    base = dict(jobs=jobs, bank=BANK, contact=CONTACT,
                submit_flag=True, unattended_ack=True,
                applications_log=tmp_path / "apps.json",
                out_dir=tmp_path / "apply")
    base.update(kw)
    return AutoBatchConfig(**base)


class _Recorder:
    """Injectable fill seam: returns a canned (plan, blockers) per job and records
    whether the real submit was invoked."""

    def __init__(self, plan_map, blockers_map=None, crash_on=None):
        self.plan_map = plan_map
        self.blockers_map = blockers_map or {}
        self.crash_on = crash_on or set()
        self.submitted = []

    def fill(self, job, cfg):
        if job.job_id in self.crash_on:
            raise RuntimeError("boom")
        return self.plan_map[job.job_id], self.blockers_map.get(job.job_id, ())

    def submit(self, job, plan, cfg):
        self.submitted.append(job.job_id)
        return "submitted"


def test_clean_job_is_submitted(tmp_path):
    rec = _Recorder({"j1": _clean_plan()})
    results = run_auto_batch(_cfg(tmp_path, [_job("j1")]),
                             fill_fn=rec.fill, submit_fn=rec.submit)
    assert rec.submitted == ["j1"]
    assert results[0].status == "submitted"
    (logged,) = load_applications(tmp_path / "apps.json")
    assert logged.status == "submitted"


def test_blocked_job_is_queued_never_submitted(tmp_path):
    rec = _Recorder({"j1": _blocked_plan()})
    results = run_auto_batch(_cfg(tmp_path, [_job("j1")]),
                             fill_fn=rec.fill, submit_fn=rec.submit)
    assert rec.submitted == []                    # NEVER submitted
    assert results[0].status == "queued"
    assert "Why us?" in results[0].reason
    (logged,) = load_applications(tmp_path / "apps.json")
    assert logged.status == "queued"


def test_page_blocker_queues(tmp_path):
    rec = _Recorder({"j1": _clean_plan()},
                    blockers_map={"j1": (Blocker(BlockerKind.CAPTCHA, "matched 'captcha'"),)})
    results = run_auto_batch(_cfg(tmp_path, [_job("j1")]),
                             fill_fn=rec.fill, submit_fn=rec.submit)
    assert rec.submitted == []
    assert results[0].status == "queued"
    assert "captcha" in results[0].reason.lower()


def test_crash_on_one_job_does_not_stop_the_batch(tmp_path):
    rec = _Recorder({"j1": _clean_plan(), "j3": _clean_plan()}, crash_on={"j2"})
    jobs = [_job("j1"), _job("j2", company="Beta"), _job("j3", company="Gamma")]
    results = run_auto_batch(_cfg(tmp_path, jobs),
                             fill_fn=rec.fill, submit_fn=rec.submit)
    assert rec.submitted == ["j1", "j3"]          # j2 crashed, loop continued
    statuses = {r.job_id: r.status for r in results}
    assert statuses == {"j1": "submitted", "j2": "failed", "j3": "submitted"}


def test_already_applied_job_is_skipped(tmp_path):
    # pre-seed a submitted record for j1
    from job_agent.apply.tracker import record_attempt, ApplicationRecord
    log = tmp_path / "apps.json"
    record_attempt(log, ApplicationRecord(company="Acme", title="ML Engineer",
                    job_id="j1", date="2026-08-01T00:00:00+00:00",
                    source="greenhouse", status="submitted"))
    rec = _Recorder({"j2": _clean_plan()})
    results = run_auto_batch(_cfg(tmp_path, [_job("j1"), _job("j2", company="Beta", title="DS")],
                                  applications_log=log),
                             fill_fn=rec.fill, submit_fn=rec.submit)
    assert rec.submitted == ["j2"]                # j1 skipped as already in-flight
    assert any(r.job_id == "j1" and r.status == "skipped" for r in results)


def test_dry_run_never_submits(tmp_path):
    rec = _Recorder({"j1": _clean_plan()})
    cfg = _cfg(tmp_path, [_job("j1")], unattended_ack=False)   # missing one opt-in
    results = run_auto_batch(cfg, fill_fn=rec.fill, submit_fn=rec.submit)
    assert rec.submitted == []                    # dry-run: would-submit, but sends nothing
    assert results[0].status == "dry_run"


def test_limit_caps_the_batch(tmp_path):
    rec = _Recorder({f"j{i}": _clean_plan() for i in range(5)})
    jobs = [_job(f"j{i}", company=f"C{i}") for i in range(5)]
    results = run_auto_batch(_cfg(tmp_path, jobs, limit=2),
                             fill_fn=rec.fill, submit_fn=rec.submit)
    assert len(rec.submitted) == 2                # hard cap honored


# --- the real submit seam must never click submit on a partially-filled form ---

class _FakeBrowserCM:
    """Context manager standing in for open_browser(headless=...)."""

    def __init__(self):
        self.page = _FakeSubmitPage()

    def __enter__(self):
        return self.page

    def __exit__(self, *a):
        return False


class _FakeSubmitPage:
    def __init__(self):
        self.goto_called = False

    def goto(self, url, wait_until=None):
        self.goto_called = True


def test_default_submit_does_not_submit_when_a_planned_field_fails(tmp_path, monkeypatch):
    """If apply_plan reports a fill that failed on the live page, the unattended
    submit seam must NOT click submit — a required field could be blank."""
    from job_agent.apply import auto as auto_mod
    import job_agent.apply.browser as browser_mod
    import job_agent.apply.filler as filler_mod
    import job_agent.apply.submit as submit_mod

    monkeypatch.setattr(browser_mod, "open_browser", lambda headless=True: _FakeBrowserCM())

    # apply_plan returns the fills that FAILED — simulate one failure.
    failed_fill = PlannedFill(FormField("#email", FieldType.TEXT, "Email", required=True),
                              "j@example.com", "career_facts.email")
    monkeypatch.setattr(filler_mod, "apply_plan", lambda page, plan: (failed_fill,))

    submit_calls = []
    monkeypatch.setattr(submit_mod, "run_submit",
                        lambda *a, **k: submit_calls.append(a))

    status = auto_mod._default_submit(_job("j1"), _clean_plan(), _cfg(tmp_path, [_job("j1")]))

    assert submit_calls == []                      # NEVER clicked submit
    assert status == "queued"                      # reported as not sent, left for a human


def test_default_submit_clicks_when_all_fields_land(tmp_path, monkeypatch):
    """The happy path: no failed fills → the two-lock submit runs."""
    from job_agent.apply import auto as auto_mod
    import job_agent.apply.browser as browser_mod
    import job_agent.apply.filler as filler_mod
    import job_agent.apply.submit as submit_mod

    monkeypatch.setattr(browser_mod, "open_browser", lambda headless=True: _FakeBrowserCM())
    monkeypatch.setattr(filler_mod, "apply_plan", lambda page, plan: ())  # nothing failed

    class _Result:
        did_submit = True
    monkeypatch.setattr(submit_mod, "run_submit", lambda *a, **k: _Result())

    status = auto_mod._default_submit(_job("j1"), _clean_plan(), _cfg(tmp_path, [_job("j1")]))
    assert status == "submitted"


# --- the real fill seam: blockers short-circuit; otherwise read + plan the form ---

def test_default_fill_returns_blockers_without_reading_the_form(tmp_path, monkeypatch):
    """A page blocker (login/captcha) must short-circuit: return blockers and an
    empty plan, never call read_form/build_fill_plan."""
    from job_agent.apply import auto as auto_mod
    import job_agent.apply.browser as browser_mod
    import job_agent.apply.form_reader as reader_mod
    import job_agent.apply.handoff as handoff_mod

    monkeypatch.setattr(browser_mod, "open_browser", lambda headless=True: _FakeBrowserCM())
    monkeypatch.setattr(handoff_mod, "detect_blockers",
                        lambda text: (Blocker(BlockerKind.LOGIN, "matched 'sign in'"),))

    read_called = []
    monkeypatch.setattr(reader_mod, "read_form",
                        lambda page: read_called.append(True) or ())

    # give the fake page an inner_text so detect_blockers input exists
    monkeypatch.setattr(_FakeSubmitPage, "inner_text", lambda self, sel: "please sign in",
                        raising=False)

    plan, blockers = auto_mod._default_fill(_job("j1"), _cfg(tmp_path, [_job("j1")]))
    assert read_called == []                        # never read the form behind a blocker
    assert len(blockers) == 1
    assert not plan.planned and not plan.unfilled   # empty plan


def test_default_fill_builds_plan_when_no_blockers(tmp_path, monkeypatch):
    """No blockers → read the form and build a fill plan from the answer bank."""
    from job_agent.apply import auto as auto_mod
    import job_agent.apply.browser as browser_mod
    import job_agent.apply.filler as filler_mod
    import job_agent.apply.form_reader as reader_mod
    import job_agent.apply.handoff as handoff_mod

    monkeypatch.setattr(browser_mod, "open_browser", lambda headless=True: _FakeBrowserCM())
    monkeypatch.setattr(handoff_mod, "detect_blockers", lambda text: ())
    monkeypatch.setattr(_FakeSubmitPage, "inner_text", lambda self, sel: "apply now",
                        raising=False)

    sentinel_fields = (FormField("#email", FieldType.TEXT, "Email"),)
    monkeypatch.setattr(reader_mod, "read_form", lambda page: sentinel_fields)

    seen = {}
    def fake_build(fields, bank, contact, resume):
        seen["fields"] = fields
        seen["resume"] = resume
        return _clean_plan()
    monkeypatch.setattr(filler_mod, "build_fill_plan", fake_build)

    plan, blockers = auto_mod._default_fill(_job("j1"), _cfg(tmp_path, [_job("j1")]))
    assert blockers == ()
    assert seen["fields"] is sentinel_fields        # the read fields flow into the plan
    assert plan.planned                             # a plan was built
