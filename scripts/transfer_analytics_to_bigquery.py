"""One-off copy of the analytics history that cannot be rebuilt from raw.

    python -m scripts.transfer_analytics_to_bigquery            # replace the BigQuery contents
    python -m scripts.transfer_analytics_to_bigquery --verify   # compare both sides

The snapshots keep every SCD2 version since the legacy ETL, the incremental
facts keep invoices and daily delinquency photos the API no longer returns, and
the incremental dimensions keep codes the source stopped listing. Raw in
BigQuery starts at the ELT cutover, so a dbt build there reproduces none of it.

Precondition: dbt has already built these tables on BigQuery once, so each
exists with the schema its model produces. That schema drives the conversion
of every value, and a column on one side only is an error, never a silent drop.

Per table, rows stream from a server-side cursor into a gzipped NDJSON file on
disk (memory stays flat), the file is loaded into a stage table, and one
transaction replaces the target and asserts the row count. dbt_scd_id, and so
sk_customer and sk_vehicle, are copied as they are: the facts point at them.

PostgreSQL stores the snapshot validity columns as timestamp without time zone
in America/Sao_Paulo. They are converted to the instant they denote, so that
BigQuery's TIMESTAMP and the local-date macros read the same calendar day.
"""

import argparse
import gzip
import json
import tempfile
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from infra.db_connector import get_db_engine
from infra.logger import get_logger

if TYPE_CHECKING:
    from google.cloud import bigquery

logger = get_logger(__name__)

PG_SCHEMA = "analytics"
LOCAL_TIME_ZONE = "America/Sao_Paulo"
FETCH_SIZE = 5000
STAGE_EXPIRATION = timedelta(days=1)

# The tables whose contents are history. Views and full-rebuild tables are
# left to dbt: dim_customers and dim_vehicles are rebuilt from the snapshots.
STATEFUL_TABLES: tuple[str, ...] = (
    "snap_customers",
    "snap_vehicles",
    "fact_invoices_base",
    "bridge_invoices_vehicles",
    "fact_delinquency_snapshot",
    "dim_cooperatives",
    "dim_regionals",
    "dim_status",
    "dim_status_invoice",
    "dim_volunteers",
)


class AnalyticsTransferError(RuntimeError):
    """Raised when a table cannot be copied as it is."""


class AnalyticsVerificationError(RuntimeError):
    """Raised when BigQuery does not reproduce the Postgres analytics history."""


def _readonly(engine: Engine) -> Connection:
    return engine.connect().execution_options(postgresql_readonly=True)


def pg_columns(conn: Connection, table: str) -> dict[str, str]:
    """Column name to information_schema data_type, in table order."""
    rows = conn.execute(
        text(
            "select column_name, data_type from information_schema.columns "
            "where table_schema = :schema and table_name = :table order by ordinal_position"
        ),
        {"schema": PG_SCHEMA, "table": table},
    )
    columns = {name: data_type for name, data_type in rows}
    if not columns:
        raise AnalyticsTransferError(f"{PG_SCHEMA}.{table} does not exist in PostgreSQL.")
    return columns


def _select_expression(column: str, pg_type: str) -> str:
    """Selects a column, turning a local wall-clock timestamp into an instant."""
    quoted = f'"{column}"'
    if pg_type == "timestamp without time zone":
        return f"({quoted} at time zone '{LOCAL_TIME_ZONE}') as {quoted}"
    return quoted


def _timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        raise AnalyticsTransferError(f"Naive timestamp {value!r} reached a TIMESTAMP column.")
    return value.astimezone(UTC).isoformat()


def _datetime(value: datetime) -> str:
    if value.tzinfo is not None:
        value = value.astimezone(UTC).replace(tzinfo=None)
    return value.isoformat()


def _date(value: date | datetime) -> str:
    return (value.date() if isinstance(value, datetime) else value).isoformat()


def _float(value: Any) -> float:
    result = float(value)
    if result != result or result in (float("inf"), float("-inf")):
        raise AnalyticsTransferError(f"{value!r} has no JSON representation for a FLOAT64 column.")
    return result


# BigQuery NUMERIC keeps 9 decimal places. Some PostgreSQL numeric columns
# were filled from float arithmetic and carry residues such as
# 7.57999999999998; they are rounded the way CAST(... AS NUMERIC) rounds,
# half away from zero. Sums are compared to the cent, so this cannot hide a
# real difference.
_NUMERIC_SCALE = Decimal("1e-9")


def _numeric(value: Any) -> str:
    number = value if isinstance(value, Decimal) else Decimal(str(value))
    if number.as_tuple().exponent < _NUMERIC_SCALE.as_tuple().exponent:
        number = number.quantize(_NUMERIC_SCALE, rounding=ROUND_HALF_UP)
    return str(number)


def _string(value: Any) -> str:
    return value if isinstance(value, str) else str(value)


_CONVERTERS: dict[str, Callable[[Any], Any]] = {
    "STRING": _string,
    "INTEGER": int,
    "INT64": int,
    "FLOAT": _float,
    "FLOAT64": _float,
    "NUMERIC": _numeric,
    "BIGNUMERIC": _numeric,
    "BOOLEAN": bool,
    "BOOL": bool,
    "DATE": _date,
    "DATETIME": _datetime,
    "TIMESTAMP": _timestamp,
}


def converters_for(bq_schema: list["bigquery.SchemaField"]) -> dict[str, Callable[[Any], Any]]:
    unsupported = [
        f"{f.name} {f.field_type}" for f in bq_schema if f.field_type not in _CONVERTERS or f.mode == "REPEATED"
    ]
    if unsupported:
        raise AnalyticsTransferError(f"Unsupported BigQuery column types: {', '.join(unsupported)}.")
    return {f.name: _CONVERTERS[f.field_type] for f in bq_schema}


def check_same_columns(table: str, pg: dict[str, str], bq_schema: list["bigquery.SchemaField"]) -> None:
    pg_names, bq_names = set(pg), {f.name for f in bq_schema}
    if pg_names != bq_names:
        raise AnalyticsTransferError(
            f"{table}: columns differ. PostgreSQL only: {sorted(pg_names - bq_names)}; "
            f"BigQuery only: {sorted(bq_names - pg_names)}."
        )


def dump_table(
    conn: Connection, table: str, pg: dict[str, str], convert: dict[str, Callable[[Any], Any]], path: Path
) -> int:
    """Streams one Postgres table into a gzipped NDJSON file. Returns the row count."""
    names = list(pg)
    select_list = ", ".join(_select_expression(name, pg[name]) for name in names)
    stmt = text(f'select {select_list} from {PG_SCHEMA}."{table}"')
    rows = 0
    with gzip.open(path, "wt", encoding="utf-8", newline="\n") as out:
        for record in conn.execution_options(yield_per=FETCH_SIZE).execute(stmt):
            line = {
                name: (None if value is None else convert[name](value))
                for name, value in zip(names, record, strict=True)
            }
            out.write(json.dumps(line, ensure_ascii=False, separators=(",", ":")))
            out.write("\n")
            rows += 1
    return rows


# EXCEPTION only exists as part of a BEGIN ... END block.
_REPLACE_SCRIPT = """
BEGIN
  BEGIN TRANSACTION;
  DELETE FROM `{target}` WHERE TRUE;
  INSERT INTO `{target}` ({columns}) SELECT {columns} FROM `{stage}`;
  ASSERT (SELECT COUNT(*) FROM `{target}`) = @expected_rows
    AS 'row count after the copy does not match the PostgreSQL table';
  COMMIT TRANSACTION;
EXCEPTION WHEN ERROR THEN
  ROLLBACK TRANSACTION;
  RAISE USING MESSAGE = @@error.message;
END;
"""


def replace_table(client: "bigquery.Client", dataset: str, table: str, path: Path, rows: int,
                  bq_schema: list["bigquery.SchemaField"]) -> None:
    from google.cloud import bigquery

    target = f"{dataset}.{table}"
    stage_id = f"{dataset}._stage_analytics_{table}_{uuid.uuid4().hex}"
    stage = bigquery.Table(stage_id, schema=bq_schema)
    stage.expires = datetime.now(UTC) + STAGE_EXPIRATION
    columns = ", ".join(f"`{f.name}`" for f in bq_schema)
    try:
        client.create_table(stage)
        load_config = bigquery.LoadJobConfig(
            schema=bq_schema,
            source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
            write_disposition=bigquery.WriteDisposition.WRITE_EMPTY,
        )
        with path.open("rb") as source:
            client.load_table_from_file(source, stage_id, job_config=load_config).result()
        loaded = client.get_table(stage_id).num_rows
        if loaded != rows:
            raise AnalyticsTransferError(f"{table}: stage has {loaded} rows, dumped {rows}.")
        job_config = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("expected_rows", "INT64", rows)]
        )
        script = _REPLACE_SCRIPT.format(target=target, stage=stage_id, columns=columns)
        client.query(script, job_config=job_config).result()
    finally:
        try:
            client.delete_table(stage_id, not_found_ok=True)
        except Exception:
            logger.exception(f"Could not drop stage table {stage_id}; it expires in {STAGE_EXPIRATION}.")


def transfer(engine: Engine, client: "bigquery.Client", dataset: str, tables: list[str]) -> None:
    with _readonly(engine) as conn, tempfile.TemporaryDirectory(prefix="analytics_transfer_") as tmp:
        for table in tables:
            bq_schema = client.get_table(f"{dataset}.{table}").schema
            pg = pg_columns(conn, table)
            check_same_columns(table, pg, bq_schema)
            convert = converters_for(bq_schema)
            path = Path(tmp) / f"{table}.ndjson.gz"
            rows = dump_table(conn, table, pg, convert, path)
            logger.info(f"{table}: {rows} rows dumped ({path.stat().st_size / 1024**2:.1f} MB gzipped).")
            replace_table(client, dataset, table, path, rows, bq_schema)
            path.unlink()
            logger.info(f"{table}: BigQuery contents replaced with {rows} rows.")


# Fingerprints compared per table. Sums are rounded to cents so float
# accumulation order cannot fail the comparison; the snapshot ids are compared
# as a set because they are the keys the facts point at.
def _fingerprint_sql(table_ref: str, pg: dict[str, str], dialect: str) -> str:
    parts = ["count(*) as n_rows"]
    for name, pg_type in pg.items():
        quoted = f'"{name}"' if dialect == "postgres" else f"`{name}`"
        if pg_type in ("numeric", "double precision", "bigint", "integer"):
            cast = "numeric" if dialect == "postgres" else "BIGNUMERIC"
            parts.append(f"round(cast(sum({quoted}) as {cast}), 2) as sum_{name}")
        elif pg_type == "date":
            parts.append(f"min({quoted}) as min_{name}, max({quoted}) as max_{name}")
        elif pg_type == "text":
            parts.append(f"count(distinct {quoted}) as distinct_{name}")
    return f"select {', '.join(parts)} from {table_ref}"


def _normalize(value: Any) -> Any:
    if isinstance(value, Decimal):
        return value.quantize(Decimal("0.01"))
    return value


def verify(engine: Engine, client: "bigquery.Client", dataset: str, tables: list[str]) -> None:
    problems: list[str] = []
    with _readonly(engine) as conn:
        for table in tables:
            pg = pg_columns(conn, table)
            pg_row = conn.execute(text(_fingerprint_sql(f'{PG_SCHEMA}."{table}"', pg, "postgres"))).mappings().one()
            bq_row = next(iter(client.query(_fingerprint_sql(f"`{dataset}.{table}`", pg, "bigquery")).result()))
            for key, pg_value in pg_row.items():
                if _normalize(pg_value) != _normalize(bq_row[key]):
                    problems.append(f"{table}.{key}: postgres={pg_value!r} bigquery={bq_row[key]!r}")
            if table.startswith("snap_"):
                pg_ids = {r for (r,) in conn.execute(text(f'select dbt_scd_id from {PG_SCHEMA}."{table}"'))}
                bq_ids = {r["dbt_scd_id"] for r in client.query(f"select dbt_scd_id from `{dataset}.{table}`").result()}
                if pg_ids != bq_ids:
                    problems.append(
                        f"{table}.dbt_scd_id: postgres only {len(pg_ids - bq_ids)}, "
                        f"bigquery only {len(bq_ids - pg_ids)}"
                    )
            logger.info(f"{table}: compared {pg_row['n_rows']} rows.")
    if problems:
        raise AnalyticsVerificationError(f"{len(problems)} mismatches:\n" + "\n".join(problems))
    logger.info("BigQuery analytics reproduces the PostgreSQL history.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--verify", action="store_true", help="compare Postgres and BigQuery; raises on mismatch")
    parser.add_argument("--table", action="append", choices=STATEFUL_TABLES, help="limit to these tables (repeatable)")
    parser.add_argument("--dataset", default="analytics", help="BigQuery dataset dbt builds into")
    args = parser.parse_args(argv)
    tables = list(args.table or STATEFUL_TABLES)

    from infra.bq_raw_writer import get_bigquery_client

    client = get_bigquery_client()
    dataset = f"{client.project}.{args.dataset}"
    engine = get_db_engine()
    if args.verify:
        verify(engine, client, dataset, tables)
    else:
        transfer(engine, client, dataset, tables)


if __name__ == "__main__":
    main()
