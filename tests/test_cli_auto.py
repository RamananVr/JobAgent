"""The `auto` subcommand: double opt-in, dry-run default, and batch wiring."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

import pytest
from rich.console import Console

from job_agent import cli


def _search_file(tmp_path: Path) -> Path:
    """A minimal last_search.json with two jobs."""
    data = {
        "generated_at": "2026-08-16T00:00:00+00:00",
        "meta": {"total": 2},
        "jobs": {
            "j1": {"id": "j1", "title": "ML Engineer", "company": "Acme",
                   "source": "greenhouse", "apply_url": "https://x/j1"},
            "j2": {"id": "j2", "title": "Data Scientist", "company": "Beta",
                   "source": "lever", "apply_url": "https://x/j2"},
        },
    }
    p = tmp_path / "last_search.json"
    p.write_text(json.dumps(data))
    return p


def _args(tmp_path, **kw):
    base = dict(command="auto", profile="search_profile.yaml", limit=10,
                submit=False, yes_i_understand_unattended=False,
                out_dir=str(tmp_path / "apply"), answers="data/answer_bank.yaml",
                facts="data/career_facts.yaml", tailor_out="data/output",
                no_search=True)
    base.update(kw)
    return Namespace(**base)


@pytest.fixture
def wired(tmp_path, monkeypatch):
    """Stub out the browser-facing pieces so cmd_auto runs offline.

    Captures the AutoBatchConfig that cmd_auto builds, and returns a canned
    result list, so we can assert the opt-in wiring without Playwright.
    """
    monkeypatch.setattr(cli, "load_settings",
                        lambda: __import__("job_agent.config", fromlist=["Settings"]).Settings(data_dir=tmp_path))
    (tmp_path / "last_search.json").write_bytes(_search_file(tmp_path).read_bytes())

    # answer bank + facts + contact loaders — return trivial objects
    import job_agent.apply.answer_bank as ab
    from job_agent.apply.answer_bank import AnswerBank, Contact
    bank = AnswerBank.model_validate({"authorized_us": True, "requires_sponsorship": False})
    contact = Contact(name="Jordan Rivers", email="j@example.com", phone="1")
    monkeypatch.setattr(ab, "load_answer_bank", lambda p: bank)
    monkeypatch.setattr(ab, "resolve_contact", lambda facts, bank: contact)
    monkeypatch.setattr(cli, "load_career_facts",
                        lambda p: Namespace(name="Jordan Rivers", role="ML Engineer"))

    captured = {}
    from job_agent.apply import auto as auto_mod

    def fake_batch(cfg, **kw):
        captured["cfg"] = cfg
        return [auto_mod.AutoResult("j1", "dry_run", "would submit"),
                auto_mod.AutoResult("j2", "queued", "left unfilled: Essay")]
    monkeypatch.setattr(auto_mod, "run_auto_batch", fake_batch)
    return captured


def test_auto_without_opt_in_is_dry_run(wired, tmp_path):
    rc = cli.cmd_auto(Console(), _args(tmp_path))
    assert rc == 0
    assert wired["cfg"].is_live is False           # dry-run: nothing will submit


def test_auto_with_both_flags_is_live(wired, tmp_path):
    rc = cli.cmd_auto(Console(),
                      _args(tmp_path, submit=True, yes_i_understand_unattended=True))
    assert rc == 0
    assert wired["cfg"].is_live is True            # both locks → real submit path


def test_auto_with_only_submit_flag_is_not_live(wired, tmp_path):
    rc = cli.cmd_auto(Console(), _args(tmp_path, submit=True))
    assert wired["cfg"].is_live is False           # second lock missing → still dry-run


def test_auto_loads_all_jobs_from_last_search(wired, tmp_path):
    cli.cmd_auto(Console(), _args(tmp_path))
    ids = {j.job_id for j in wired["cfg"].jobs}
    assert ids == {"j1", "j2"}


def test_auto_passes_limit_through(wired, tmp_path):
    cli.cmd_auto(Console(), _args(tmp_path, limit=1))
    assert wired["cfg"].limit == 1
