from pathlib import Path

import pytest

from scripts import migrate_analytics_add_empresa as migration
from scripts.migrate_analytics_add_empresa import (
    MigrationError,
    StatefulTable,
    TableState,
    add_columns_sql,
    check_after,
    discover_stateful_tables,
    fill_empresa_sql,
    parse_args,
    render_dry_run,
    table_ref,
)

REF = "`sga-api-pipeline.analytics_sbx.snap_vehicles`"


def test_the_stateful_tables_are_the_snapshots_and_incremental_models_of_the_project():
    tables = {t.name: t for t in discover_stateful_tables()}
    assert set(tables) == {
        "snap_customers",
        "snap_vehicles",
        "bridge_invoices_vehicles",
        "dim_cooperatives",
        "dim_regionals",
        "dim_status",
        "dim_status_invoice",
        "dim_volunteers",
        "fact_delinquency_snapshot",
        "fact_invoices_base",
    }
    assert tables["snap_vehicles"].is_snapshot and not tables["fact_invoices_base"].is_snapshot


def test_tables_dbt_rebuilds_are_left_alone():
    names = {t.name for t in discover_stateful_tables()}
    # table and view materializations: dbt recreates them with empresa.
    assert not names & {"dim_customers", "dim_vehicles", "fact_invoices", "mart_delinquency_current"}


def test_discovery_follows_the_materialization_not_a_list(tmp_path: Path):
    (tmp_path / "snapshots").mkdir()
    (tmp_path / "models" / "marts").mkdir(parents=True)
    (tmp_path / "snapshots" / "snap_x.sql").write_text("{% snapshot snap_x %}select 1{% endsnapshot %}")
    (tmp_path / "models" / "marts" / "inc.sql").write_text("{{ config(materialized = \"incremental\") }} select 1")
    (tmp_path / "models" / "marts" / "tbl.sql").write_text("{{ config(materialized = 'table') }} select 1")
    (tmp_path / "models" / "marts" / "dim_status.sql").write_text("{{ config(materialized='incremental') }}")
    assert [t.name for t in discover_stateful_tables(tmp_path)] == ["snap_x", "dim_status", "inc"]


def test_an_empty_project_is_an_error(tmp_path: Path):
    (tmp_path / "snapshots").mkdir()
    (tmp_path / "models").mkdir()
    with pytest.raises(MigrationError):
        discover_stateful_tables(tmp_path)


def test_dim_status_also_gets_the_harmonised_columns():
    dim_status = next(t for t in discover_stateful_tables() if t.name == "dim_status")
    sql = add_columns_sql("`p.d.dim_status`", dim_status)
    for column in ("empresa STRING", "situacao_base STRING", "grupo STRING", "na_carteira BOOL", "origem_migrada BOOL"):
        assert f"ADD COLUMN IF NOT EXISTS {column};" in sql


def test_the_fill_is_one_transaction_with_its_invariants_asserted_inside_it():
    sql = fill_empresa_sql("`p.d.dim_regionals`", StatefulTable("dim_regionals", is_snapshot=False))
    begin, update = sql.index("BEGIN TRANSACTION;"), sql.index("UPDATE")
    asserts, commit = sql.index("ASSERT"), sql.index("COMMIT TRANSACTION;")
    assert sql.startswith("BEGIN\n  DECLARE rows_before")
    assert begin < update < asserts < commit
    assert "SET empresa = 'company' WHERE empresa IS NULL;" in sql
    assert "= rows_before" in sql and "WHERE empresa IS NULL) = 0" in sql
    assert sql.rstrip().endswith(
        "EXCEPTION WHEN ERROR THEN\n  ROLLBACK TRANSACTION;\n  RAISE USING MESSAGE = @@error.message;\nEND;"
    )
    # DDL is not allowed in a BigQuery transaction; it lives in add_columns_sql.
    assert "ALTER TABLE" not in sql
    assert "dbt_scd_id" not in sql


def test_a_snapshot_asserts_its_scd_ids_are_untouched():
    sql = fill_empresa_sql(REF, StatefulTable("snap_vehicles", is_snapshot=True))
    assert "COUNT(DISTINCT dbt_scd_id)" in sql
    assert "IS NOT DISTINCT FROM scd_fingerprint_before" in sql
    assert sql.index("DECLARE scd_ids_before") < sql.index("BEGIN TRANSACTION;")


@pytest.mark.parametrize(
    ("project", "dataset", "table"),
    [
        ("sga-api-pipeline", "analytics`; DROP TABLE x; --", "t"),
        ("Bad_Project", "analytics", "t"),
        ("sga-api-pipeline", "analytics", "t.x"),
    ],
)
def test_identifiers_are_validated_before_reaching_sql(project: str, dataset: str, table: str):
    with pytest.raises(MigrationError):
        table_ref(project, dataset, table)


def test_dataset_is_required_and_the_default_is_a_dry_run(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GCP_PROJECT", "sga-api-pipeline")
    with pytest.raises(SystemExit):
        parse_args([])
    args = parse_args(["--dataset", "analytics_sbx"])
    assert args.apply is False


def test_dry_run_prints_every_table_and_never_builds_a_client(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    import google.cloud.bigquery as bigquery

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the dry run must not reach BigQuery")

    monkeypatch.setattr(bigquery, "Client", refuse)
    migration.main(["--dataset", "analytics_sbx", "--project", "sga-api-pipeline"])
    out = capsys.readouterr().out
    for table in discover_stateful_tables():
        assert f"`sga-api-pipeline.analytics_sbx.{table.name}`" in out
    assert "`sga-api-pipeline.analytics." not in out


def test_render_dry_run_has_one_block_per_table():
    tables = [StatefulTable("a", is_snapshot=False), StatefulTable("snap_b", is_snapshot=True)]
    out = render_dry_run("sga-api-pipeline", "analytics_sbx", tables)
    assert out.count("BEGIN TRANSACTION;") == 2 and out.startswith("-- a\n")


def _state(**overrides: object) -> TableState:
    values = {"rows": 10, "null_empresa": 0, "missing_columns": (), "scd_ids": 10, "scd_fingerprint": 42}
    values.update(overrides)
    return TableState(**values)  # type: ignore[arg-type]


def test_a_fully_populated_table_counts_as_migrated():
    assert _state().migrated
    assert not _state(null_empresa=None, missing_columns=("empresa",)).migrated
    assert not _state(null_empresa=3).migrated
    assert not _state(missing_columns=("grupo",)).migrated


def test_check_after_refuses_a_changed_scd_id_set():
    snap = StatefulTable("snap_vehicles", is_snapshot=True)
    before = _state(null_empresa=None, missing_columns=("empresa",))
    check_after(snap, before, _state())
    with pytest.raises(MigrationError, match="dbt_scd_id"):
        check_after(snap, before, _state(scd_fingerprint=43))
    with pytest.raises(MigrationError, match="row count"):
        check_after(snap, before, _state(rows=11))
