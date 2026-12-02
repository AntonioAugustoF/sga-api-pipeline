from datetime import UTC, datetime

from sqlalchemy import column, insert, table
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import DateTime, Text

from infra.config import COMPANY, config
from infra.db_connector import get_db_engine
from infra.empresa import Empresa
from infra.logger import get_logger

logger = get_logger(__name__)

RAW_SCHEMA = "raw"

# Tables are created by sql/ddl/010_raw_schema.sql. The allowlist keeps the
# target an identifier this module chose, never an arbitrary string from a
# caller: table names cannot be bound parameters.
KNOWN_ENTITIES = frozenset(
    {
        "regionals",
        "cooperatives",
        "statuses",
        "volunteers",
        "customers",
        "vehicles",
        "invoices",
        "invoice_statuses",
        "delinquency",
        "invoice_lookups",
        "invoice_vehicles",
    }
)

# Destinations write_raw can land a batch in, in the order they are written.
# Postgres goes first: during the migration it is still the source of truth.
KNOWN_TARGETS = ("postgres", "bigquery")

# Rows per INSERT statement. SQLAlchemy's insertmanyvalues renders a batch of
# rows into one multi-VALUES statement, instead of the one round trip per row
# that executemany over a text() statement costs with psycopg2.
INSERT_BATCH_SIZE = 1000


def _raw_table(entity: str):
    return table(
        entity,
        column("_extracted_at", DateTime(timezone=True)),
        column("_endpoint", Text),
        column("payload", JSONB),
        schema=RAW_SCHEMA,
    )


def validate_batch(entity: str, records: list[dict]) -> None:
    """Rejects a batch no target may land: unknown entity or zero records."""
    if entity not in KNOWN_ENTITIES:
        raise ValueError(f"Unknown raw entity '{entity}'. Known: {sorted(KNOWN_ENTITIES)}")

    if not records:
        raise ValueError(
            f"Refusing to write an empty batch to raw.{entity}. For every entity in this "
            f"pipeline zero records means the extraction failed, not that the source is empty."
        )


def raw_targets() -> list[str]:
    """Parses RAW_TARGETS into the ordered list of destinations.

    An unknown or empty value raises instead of falling back to postgres: a typo
    in the variable would otherwise turn a dual-write off without anyone noticing.
    """
    requested = {part.strip().lower() for part in (config.RAW_TARGETS or "").split(",") if part.strip()}
    unknown = requested - set(KNOWN_TARGETS)
    if unknown or not requested:
        raise ValueError(
            f"Invalid RAW_TARGETS '{config.RAW_TARGETS}'. Allowed: comma list of {list(KNOWN_TARGETS)}."
        )
    return [target for target in KNOWN_TARGETS if target in requested]


def _write_raw_postgres(entity: str, endpoint: str, records: list[dict], extracted_at: datetime) -> None:
    rows = [{"_extracted_at": extracted_at, "_endpoint": endpoint, "payload": record} for record in records]
    statement = insert(_raw_table(entity))

    engine = get_db_engine()
    with engine.begin() as conn:
        for start in range(0, len(rows), INSERT_BATCH_SIZE):
            conn.execute(statement, rows[start : start + INSERT_BATCH_SIZE])

    logger.info(f"raw.{entity}: {len(rows)} records landed at {extracted_at.isoformat()}.")


def write_raw(entity: str, endpoint: str, records: list[dict], *, empresa: Empresa) -> datetime:
    """Appends one extraction batch of one company to raw.<entity> in every RAW_TARGETS destination.

    In BigQuery the batch lands in ``empresa.raw_dataset``. The PostgreSQL raw
    layer has no column telling companies apart, so only Company may land
    there; config.validate already refuses that combination, and this check
    keeps a misconfigured caller from mixing the two anyway.

    The timestamp is generated once for the whole batch rather than per row, and
    is the same in every target, so staging models can isolate a single
    extraction with `_extracted_at = max(...)` and the two raw layers can be
    compared batch by batch. Each target lands the batch atomically: whole or
    not at all, which keeps the max() filter from ever selecting a truncated
    extraction.

    Any target failing raises. With RAW_TARGETS=postgres,bigquery a BigQuery
    outage therefore fails the extraction task and stops the nightly run: that
    is intended, a dual-write that degrades silently would leave the BigQuery
    history with holes nobody sees. The Postgres batch written before the failure
    stays (it is a complete batch); scripts/transfer_raw_to_bigquery.py copies
    any batch BigQuery is missing.
    """
    validate_batch(entity, records)
    targets = raw_targets()
    if "postgres" in targets and empresa.name != COMPANY:
        raise ValueError(
            f"Refusing to write {empresa.name}'s {entity} to the PostgreSQL raw layer, which only holds "
            f"{COMPANY}'s data. Multi-company runs are BigQuery-only (RAW_TARGETS=bigquery)."
        )

    extracted_at = datetime.now(UTC)
    for target in targets:
        if target == "postgres":
            _write_raw_postgres(entity, endpoint, records, extracted_at)
        else:
            # Imported here so a Postgres-only deployment does not need the
            # BigQuery client library installed.
            from infra.bq_raw_writer import write_raw_bigquery

            write_raw_bigquery(entity, endpoint, records, extracted_at, dataset=empresa.raw_dataset)

    return extracted_at
