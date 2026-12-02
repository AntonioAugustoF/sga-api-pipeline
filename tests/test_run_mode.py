import pytest

from infra.config import Config
from orchestrators.run_pipeline import (
    INDEPENDENT_EXTRACTIONS,
    MORNING_DBT_EXCLUDE,
    MORNING_EXTRACTIONS,
    PipelineSteps,
)


@pytest.mark.parametrize(
    ("raw", "mode"),
    [(None, "nightly"), ("", "nightly"), ("Nightly", "nightly"), (" morning ", "morning")],
)
def test_run_mode_parses(monkeypatch, raw, mode):
    monkeypatch.setattr(Config, "RUN_MODE", raw)
    assert Config.run_mode() == mode


def test_a_typo_in_run_mode_raises(monkeypatch):
    monkeypatch.setattr(Config, "RUN_MODE", "mornig")
    with pytest.raises(RuntimeError):
        Config.run_mode()


def test_nightly_runs_every_extraction_and_the_lookups():
    steps = PipelineSteps.for_mode("nightly")
    assert dict(steps.extractions) == INDEPENDENT_EXTRACTIONS


def test_morning_runs_only_what_the_spreadsheets_read_and_keeps_the_photograph():
    steps = PipelineSteps.for_mode("morning")

    assert list(steps.extractions) == list(MORNING_EXTRACTIONS)
    assert set(MORNING_EXTRACTIONS) <= set(INDEPENDENT_EXTRACTIONS)
    assert steps.invoice_lookups_enabled() is False
    assert steps.dbt_build.keywords == {"exclude": MORNING_DBT_EXCLUDE}
    assert "fact_delinquency_snapshot" in MORNING_DBT_EXCLUDE


def test_unknown_mode_raises():
    with pytest.raises(ValueError):
        PipelineSteps.for_mode("weekly")
