"""SearchProfile validation for the seniority / experience knobs."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from job_agent.config import SearchProfile, Settings, SourceRef


def _profile(**overrides) -> SearchProfile:
    data = dict(keywords=["data engineer"], sources=[SourceRef(ats="greenhouse", board="b")])
    data.update(overrides)
    return SearchProfile.model_validate(data)


def test_cross_company_search_ats_names_are_known():
    prof = _profile(sources=[
        SourceRef(ats="sr-search", board="machine learning engineer"),
        SourceRef(ats="remotive", board="machine learning"),
        SourceRef(ats="remoteok", board="machine-learning"),
        SourceRef(ats="greenhouse", board="stripe"),
    ])
    assert prof.unknown_sources() == []     # none warned about / skipped


def test_seniority_and_experience_default_to_off():
    prof = _profile()
    assert prof.max_seniority is None
    assert prof.experience_years is None


def test_max_seniority_accepts_known_level_case_insensitively():
    assert _profile(max_seniority="Senior").max_seniority == "senior"
    assert _profile(max_seniority="staff").max_seniority == "staff"


def test_max_seniority_rejects_unknown_level():
    with pytest.raises(ValidationError, match="max_seniority"):
        _profile(max_seniority="wizard")


def test_negative_experience_years_is_rejected():
    with pytest.raises(ValidationError):
        _profile(experience_years=-2)


def test_has_llm_credentials_true_for_api_key():
    assert Settings(anthropic_api_key="sk-ant-x").has_llm_credentials is True


def test_has_llm_credentials_true_for_auth_token():
    assert Settings(anthropic_auth_token="tok").has_llm_credentials is True


def test_has_llm_credentials_false_when_neither_set():
    assert Settings().has_llm_credentials is False


def test_client_kwargs_omit_none_values():
    kwargs = Settings(anthropic_auth_token="tok",
                      anthropic_base_url="https://gw.example").anthropic_client_kwargs()
    assert kwargs == {"auth_token": "tok", "base_url": "https://gw.example"}
    assert "api_key" not in kwargs  # None filtered out so SDK env fallback still works
