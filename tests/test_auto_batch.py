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
