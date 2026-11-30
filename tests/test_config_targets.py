import pytest

from infra.config import Config
from tests.empresas import COMPANY_CTX

BASE = {"SYSTEM_USER": "u", "SYSTEM_PASSWORD": "p", "API_BASE_URL": "https://x", "API_KEY": "k"}


@pytest.fixture
def cfg(monkeypatch):
    for name, value in BASE.items():
        monkeypatch.setattr(Config, name, value)
    monkeypatch.setattr(Config, "EMPRESAS", "company")
    for name in ("DB_NAME", "DB_USER", "DB_PASSWORD", "GCP_PROJECT"):
        monkeypatch.setattr(Config, name, None)
    return monkeypatch


def test_a_bigquery_only_job_does_not_need_postgres_credentials(cfg):
    """The Cloud Run job has no PostgreSQL; requiring it failed every run at start."""
    cfg.setattr(Config, "RAW_TARGETS", "bigquery")
    cfg.setattr(Config, "DBT_TARGET", "bq")
    cfg.setattr(Config, "GCP_PROJECT", "my-project")
    Config.validate()
    assert "DB_PASSWORD" not in Config.required_vars()


def test_a_bigquery_target_requires_the_project(cfg):
    cfg.setattr(Config, "RAW_TARGETS", "bigquery")
    cfg.setattr(Config, "DBT_TARGET", "bq")
    with pytest.raises(RuntimeError, match="GCP_PROJECT"):
        Config.validate()


def test_the_notebook_still_requires_postgres(cfg):
    cfg.setattr(Config, "RAW_TARGETS", "postgres")
    cfg.setattr(Config, "DBT_TARGET", "dev")
    with pytest.raises(RuntimeError, match="DB_NAME"):
        Config.validate()


def test_dual_write_requires_both(cfg):
    cfg.setattr(Config, "RAW_TARGETS", "postgres,bigquery")
    cfg.setattr(Config, "DBT_TARGET", "dev")
    required = Config.required_vars()
    assert {"DB_NAME", "DB_USER", "DB_PASSWORD", "GCP_PROJECT"} <= set(required)


def test_warehouse_follows_the_dbt_target(cfg):
    cfg.setattr(Config, "DBT_TARGET", "bq")
    assert Config.warehouse() == "bigquery"
    cfg.setattr(Config, "DBT_TARGET", "dev")
    assert Config.warehouse() == "postgres"


def test_reconciliation_reads_the_fact_from_bigquery_when_dbt_builds_there(cfg):
    import extract.extract_invoice_lookups as lookups

    cfg.setattr(Config, "DBT_TARGET", "bq")
    cfg.setattr(lookups, "_find_candidates_bigquery", lambda empresa: {"10": "1"})
    cfg.setattr(lookups, "get_db_engine", lambda: pytest.fail("must not touch PostgreSQL"))
    assert lookups.find_candidates(COMPANY_CTX) == {"10": "1"}
