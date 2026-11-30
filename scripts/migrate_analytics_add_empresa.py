"""One-off migration: add `empresa` to an existing BigQuery analytics dataset.

    python -m scripts.migrate_analytics_add_empresa --dataset analytics_sbx            # print the SQL (default)
    python -m scripts.migrate_analytics_add_empresa --dataset analytics_sbx --apply    # run it

The warehouse now holds more than one company, and every model and snapshot
keys on (empresa, codigo). Tables dbt rebuilds on every run (table and view
materializations) pick the column up by themselves. The stateful ones do not:
incremental models run with on_schema_change='fail', and the snapshots would
add the column as null, match none of their versions under the new key, and
open a duplicate for every vehicle and customer. Those tables already hold
company's history, so each gets the column and empresa = 'company' on every
existing row before the first multi-company dbt run.

The stateful tables are derived from the dbt project itself (every snapshot
and every model materialized as incremental), so a new incremental model is
covered without editing this file.

Per table, in order:
  1. ALTER TABLE ... ADD COLUMN IF NOT EXISTS (BigQuery does not allow DDL
     inside a transaction; adding a nullable column changes no row).
  2. One transaction: UPDATE ... SET empresa = 'company' WHERE empresa IS NULL,
     then ASSERT the row count is unchanged and no null empresa is left and,
     on snapshots, that the dbt_scd_id values (count and fingerprint) are
     exactly the ones before. Any failure rolls the transaction back and
     re-raises.

Idempotent: a table whose empresa is already fully populated (and that has
every extra column) is skipped, and the SQL itself only adds missing columns
and only fills null rows. A table that does not exist is skipped: dbt creates
it with the column.

dim_status also gains situacao_base, grupo, na_carteira and origem_migrada,
left null here: the next dbt run recomputes every stored row of dim_status
(see the model), so they are filled from the seed, not guessed here.
"""

import argparse
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from infra.logger import get_logger

if TYPE_CHECKING:
    from google.cloud import bigquery

logger = get_logger(__name__)

DBT_DIR = Path(__file__).resolve().parent.parent / "dbt"
EXISTING_EMPRESA = "company"
DEFAULT_LOCATION = "southamerica-east1"

# New columns of a stateful table besides empresa, added null: dbt fills them.
EXTRA_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "dim_status": (
        ("situacao_base", "STRING"),
        ("grupo", "STRING"),
        ("na_carteira", "BOOL"),
        ("origem_migrada", "BOOL"),
    ),
}

_PROJECT_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
_DATASET_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,1023}$")
_TABLE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_INCREMENTAL_RE = re.compile(r"materialized\s*=\s*['\"]incremental['\"]")
_SNAPSHOT_RE = re.compile(r"{%-?\s*snapshot\s+([A-Za-z_][A-Za-z0-9_]*)\s*-?%}")


class MigrationError(RuntimeError):
    """Raised when a table cannot be migrated as expected."""


@dataclass(frozen=True)
class StatefulTable:
    name: str
    is_snapshot: bool
    extra_columns: tuple[tuple[str, str], ...] = field(default=())


def discover_stateful_tables(dbt_dir: Path = DBT_DIR) -> list[StatefulTable]:
    """Every snapshot and every incremental model of the dbt project.

    Table and view models are rebuilt by dbt on each run and need nothing.
    """
    tables: dict[str, StatefulTable] = {}
    for path in sorted((dbt_dir / "snapshots").glob("*.sql")):
        for name in _SNAPSHOT_RE.findall(path.read_text(encoding="utf-8")):
            tables[name] = StatefulTable(name, is_snapshot=True, extra_columns=EXTRA_COLUMNS.get(name, ()))
    for path in sorted((dbt_dir / "models").rglob("*.sql")):
        if _INCREMENTAL_RE.search(path.read_text(encoding="utf-8")):
            name = path.stem
            tables[name] = StatefulTable(name, is_snapshot=False, extra_columns=EXTRA_COLUMNS.get(name, ()))
    if not tables:
        raise MigrationError(f"No snapshot or incremental model found under {dbt_dir}.")
    unknown = set(EXTRA_COLUMNS) - set(tables)
    if unknown:
        raise MigrationError(f"EXTRA_COLUMNS names tables that are not stateful: {sorted(unknown)}.")
    return sorted(tables.values(), key=lambda t: (not t.is_snapshot, t.name))


def _validated(kind: str, value: str, pattern: re.Pattern[str]) -> str:
    if not pattern.match(value):
        raise MigrationError(f"Invalid {kind}: {value!r}.")
    return value


def table_ref(project: str, dataset: str, table: str) -> str:
    return (
        f"`{_validated('project', project, _PROJECT_RE)}"
        f".{_validated('dataset', dataset, _DATASET_RE)}"
        f".{_validated('table', table, _TABLE_RE)}`"
    )


def add_columns_sql(ref: str, table: StatefulTable) -> str:
    columns = [("empresa", "STRING"), *table.extra_columns]
    return "\n".join(f"ALTER TABLE {ref} ADD COLUMN IF NOT EXISTS {name} {type_};" for name, type_ in columns)


def fill_empresa_sql(ref: str, table: StatefulTable) -> str:
    """The transaction that fills empresa, with its invariants asserted inside it."""
    declares = [f"  DECLARE rows_before INT64 DEFAULT (SELECT COUNT(*) FROM {ref});"]
    asserts = [
        f"  ASSERT (SELECT COUNT(*) FROM {ref}) = rows_before\n"
        f"    AS '{table.name}: row count changed while filling empresa';",
        f"  ASSERT (SELECT COUNT(*) FROM {ref} WHERE empresa IS NULL) = 0\n"
        f"    AS '{table.name}: rows with a null empresa remain';",
    ]
    if table.is_snapshot:
        # sk_vehicle / sk_customer are these ids; the facts point at them.
        declares += [
            f"  DECLARE scd_ids_before INT64 DEFAULT (SELECT COUNT(DISTINCT dbt_scd_id) FROM {ref});",
            f"  DECLARE scd_fingerprint_before INT64 DEFAULT "
            f"(SELECT BIT_XOR(FARM_FINGERPRINT(dbt_scd_id)) FROM {ref});",
        ]
        asserts += [
            f"  ASSERT (SELECT COUNT(DISTINCT dbt_scd_id) FROM {ref}) = scd_ids_before\n"
            f"    AS '{table.name}: dbt_scd_id count changed';",
            f"  ASSERT (SELECT BIT_XOR(FARM_FINGERPRINT(dbt_scd_id)) FROM {ref}) "
            f"IS NOT DISTINCT FROM scd_fingerprint_before\n"
            f"    AS '{table.name}: dbt_scd_id values changed';",
        ]
    # EXCEPTION only exists as part of a BEGIN ... END block, and DECLARE must
    # open it.
    return "\n".join(
        [
            "BEGIN",
            *declares,
            "  BEGIN TRANSACTION;",
            f"  UPDATE {ref} SET empresa = '{EXISTING_EMPRESA}' WHERE empresa IS NULL;",
            *asserts,
            "  COMMIT TRANSACTION;",
            "EXCEPTION WHEN ERROR THEN",
            "  ROLLBACK TRANSACTION;",
            "  RAISE USING MESSAGE = @@error.message;",
            "END;",
        ]
    )


def migration_sql(ref: str, table: StatefulTable) -> str:
    return f"{add_columns_sql(ref, table)}\n\n{fill_empresa_sql(ref, table)}"


@dataclass(frozen=True)
class TableState:
    rows: int
    null_empresa: int | None  # None when the column does not exist
    missing_columns: tuple[str, ...]
    scd_ids: int | None
    scd_fingerprint: int | None

    @property
    def migrated(self) -> bool:
        return self.null_empresa == 0 and not self.missing_columns


def _column_names(client: "bigquery.Client", project: str, dataset: str, table: str) -> set[str] | None:
    from google.api_core.exceptions import NotFound

    try:
        schema = client.get_table(f"{project}.{dataset}.{table}").schema
    except NotFound:
        return None
    return {f.name.lower() for f in schema}


def read_state(client: "bigquery.Client", project: str, dataset: str, table: StatefulTable) -> TableState | None:
    """Read-only. None when the table does not exist."""
    columns = _column_names(client, project, dataset, table.name)
    if columns is None:
        return None
    ref = table_ref(project, dataset, table.name)
    parts = ["COUNT(*) AS n_rows"]
    has_empresa = "empresa" in columns
    if has_empresa:
        parts.append("COUNTIF(empresa IS NULL) AS null_empresa")
    if table.is_snapshot:
        parts += ["COUNT(DISTINCT dbt_scd_id) AS scd_ids", "BIT_XOR(FARM_FINGERPRINT(dbt_scd_id)) AS scd_fingerprint"]
    row = next(iter(client.query(f"SELECT {', '.join(parts)} FROM {ref}").result()))
    wanted = ["empresa", *(name for name, _ in table.extra_columns)]
    return TableState(
        rows=row["n_rows"],
        null_empresa=row["null_empresa"] if has_empresa else None,
        missing_columns=tuple(name for name in wanted if name not in columns),
        scd_ids=row["scd_ids"] if table.is_snapshot else None,
        scd_fingerprint=row["scd_fingerprint"] if table.is_snapshot else None,
    )


def check_after(table: StatefulTable, before: TableState, after: TableState) -> None:
    """The invariants again, outside the transaction, against what was read before it."""
    problems = []
    if after.rows != before.rows:
        problems.append(f"row count {before.rows} -> {after.rows}")
    if after.null_empresa != 0:
        problems.append(f"{after.null_empresa} rows with a null empresa")
    if after.missing_columns:
        problems.append(f"columns still missing: {list(after.missing_columns)}")
    if table.is_snapshot and (after.scd_ids, after.scd_fingerprint) != (before.scd_ids, before.scd_fingerprint):
        problems.append(f"dbt_scd_id changed: {before.scd_ids} -> {after.scd_ids} distinct ids")
    if problems:
        raise MigrationError(f"{table.name}: " + "; ".join(problems))


def apply(client: "bigquery.Client", project: str, dataset: str, tables: list[StatefulTable]) -> None:
    for table in tables:
        before = read_state(client, project, dataset, table)
        if before is None:
            logger.info(f"{table.name}: does not exist in {dataset}; dbt will create it with empresa. Skipped.")
            continue
        if before.migrated:
            logger.info(f"{table.name}: empresa already populated on all {before.rows} rows. Skipped.")
            continue
        ref = table_ref(project, dataset, table.name)
        client.query(add_columns_sql(ref, table)).result()
        client.query(fill_empresa_sql(ref, table)).result()
        after = read_state(client, project, dataset, table)
        if after is None:
            raise MigrationError(f"{table.name} disappeared during the migration.")
        check_after(table, before, after)
        scd = f"; dbt_scd_id {before.scd_ids} -> {after.scd_ids} distinct" if table.is_snapshot else ""
        logger.info(f"{table.name}: {after.rows} rows set to empresa='{EXISTING_EMPRESA}'{scd}.")


def render_dry_run(project: str, dataset: str, tables: list[StatefulTable]) -> str:
    blocks = [f"-- {t.name}\n{migration_sql(table_ref(project, dataset, t.name), t)}" for t in tables]
    return "\n\n".join(blocks)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset", required=True, help="BigQuery analytics dataset to migrate (no default)")
    parser.add_argument("--project", default=os.getenv("GCP_PROJECT"), help="GCP project (default: $GCP_PROJECT)")
    parser.add_argument(
        "--location",
        default=os.getenv("BQ_LOCATION", DEFAULT_LOCATION),
        help="BigQuery location (default: $BQ_LOCATION)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True, help="print the SQL only (the default)")
    mode.add_argument("--apply", action="store_true", help="execute the migration")
    args = parser.parse_args(argv)
    if not args.project:
        parser.error("--project is required when GCP_PROJECT is not set")
    return args


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    _validated("project", args.project, _PROJECT_RE)
    _validated("dataset", args.dataset, _DATASET_RE)
    tables = discover_stateful_tables()
    logger.info(f"Stateful tables: {', '.join(t.name for t in tables)}.")
    if not args.apply:
        logger.info("Dry run: printing the SQL. Nothing is executed; pass --apply to run it.")
        # The dry run's output is the SQL itself, on stdout so it can be saved or reviewed.
        sys.stdout.write(render_dry_run(args.project, args.dataset, tables) + "\n")
        return

    from google.cloud import bigquery

    client = bigquery.Client(project=args.project, location=args.location)
    apply(client, args.project, args.dataset, tables)


if __name__ == "__main__":
    main()
