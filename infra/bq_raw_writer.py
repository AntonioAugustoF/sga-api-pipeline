"""Deduplicated raw layer in BigQuery. Layout and invariants: sql/ddl/bigquery/010_raw_schema.sql.

Every write is: two stage tables filled by LOAD JOBS (free, unlike streaming
inserts), then one multi-statement transaction that moves new payloads and the
whole manifest into the permanent tables, then the stage tables are dropped.
"""

import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

from google.cloud import bigquery

from infra.config import config
from infra.logger import get_logger
from infra.payload_hash import canonicalize
from infra.raw_writer import validate_batch

logger = get_logger(__name__)

DDL_PATH = Path(__file__).resolve().parent.parent / "sql" / "ddl" / "bigquery" / "010_raw_schema.sql"

PAYLOADS_TABLE = "payloads"
BATCHES_TABLE = "batches"

# Safety net only: the writer drops its stage tables in a finally block.
STAGE_EXPIRATION = timedelta(days=1)

# Identifiers cannot be query parameters, so every one that reaches SQL text is
# either a constant of this module, an entity from the allowlist, or a config
# value that matches these patterns.
_DATASET_RE = re.compile(r"^[A-Za-z0-9_]{1,1024}$")
_PROJECT_RE = re.compile(r"^[a-z][a-z0-9.:-]{4,62}[a-z0-9]$")
_LOCATION_RE = re.compile(r"^[A-Za-z0-9-]{2,64}$")

STAGE_PAYLOADS_SCHEMA = [
    bigquery.SchemaField("payload_hash", "STRING", mode="REQUIRED"),
    bigquery.SchemaField("payload", "STRING", mode="REQUIRED"),
]
STAGE_BATCHES_SCHEMA = [
    bigquery.SchemaField("payload_hash", "STRING", mode="REQUIRED"),
]

# One transaction per batch: payloads and manifest land together or not at all.
# The ASSERT makes a second landing of the same batch fail instead of doubling
# its manifest rows; the transfer script and a retried run both rely on it.
_LAND_SCRIPT = """
BEGIN
  BEGIN TRANSACTION;

  ASSERT NOT EXISTS (
    SELECT 1 FROM `{batches}`
    WHERE entity = @entity AND _extracted_at = @extracted_at
  ) AS 'batch already present in the BigQuery manifest';

  INSERT INTO `{payloads}` (entity, payload_hash, payload, first_seen_at)
  SELECT @entity, s.payload_hash, ANY_VALUE(s.payload), @extracted_at
  FROM `{stage_payloads}` AS s
  WHERE NOT EXISTS (
    SELECT 1 FROM `{payloads}` AS p
    WHERE p.entity = @entity AND p.payload_hash = s.payload_hash
  )
  GROUP BY s.payload_hash;

  INSERT INTO `{batches}` (entity, _extracted_at, _endpoint, payload_hash)
  SELECT @entity, @extracted_at, @endpoint, payload_hash
  FROM `{stage_batches}`;

  COMMIT TRANSACTION;
EXCEPTION WHEN ERROR THEN
  ROLLBACK TRANSACTION;
  RAISE USING MESSAGE = @@error.message;
END;
"""


class BigQueryConfigError(RuntimeError):
    """Raised when the BigQuery target is selected but its configuration is unusable."""


def _validated(name: str, value: str | None, pattern: re.Pattern[str]) -> str:
    if not value or not pattern.match(value):
        raise BigQueryConfigError(f"{name} is missing or not a valid BigQuery identifier.")
    return value


def dataset_id(dataset: str | None = None) -> str:
    """Fully qualified `project.dataset` of a raw layer, validated.

    ``dataset`` is one company's raw dataset (Empresa.raw_dataset); without it,
    BQ_RAW_DATASET — Company's, which the backfill scripts still address.
    """
    project = _validated("GCP_PROJECT", config.GCP_PROJECT, _PROJECT_RE)
    if dataset is None:
        name = _validated("BQ_RAW_DATASET", config.BQ_RAW_DATASET, _DATASET_RE)
    else:
        name = _validated("raw dataset", dataset, _DATASET_RE)
    return f"{project}.{name}"


@lru_cache(maxsize=1)
def get_bigquery_client() -> bigquery.Client:
    """One client per process. Credentials come from Application Default Credentials."""
    project = _validated("GCP_PROJECT", config.GCP_PROJECT, _PROJECT_RE)
    location = _validated("BQ_LOCATION", config.BQ_LOCATION, _LOCATION_RE)
    return bigquery.Client(project=project, location=location)


def render_raw_schema_ddl(dataset: str | None = None) -> str:
    """The versioned DDL with its placeholders replaced by validated config values."""
    project, dataset = dataset_id(dataset).rsplit(".", 1)
    location = _validated("BQ_LOCATION", config.BQ_LOCATION, _LOCATION_RE)
    return (
        DDL_PATH.read_text(encoding="utf-8")
        .replace("__PROJECT__", project)
        .replace("__DATASET__", dataset)
        .replace("__LOCATION__", location)
    )


def apply_raw_schema(client: bigquery.Client | None = None, dataset: str | None = None) -> None:
    """Creates the dataset and both tables if missing. Idempotent."""
    client = client or get_bigquery_client()
    client.query(render_raw_schema_ddl(dataset)).result()
    logger.info(f"BigQuery raw schema applied to {dataset_id(dataset)}.")


def _create_stage(
    client: bigquery.Client, table_id: str, schema: list[bigquery.SchemaField], rows: list[dict]
) -> None:
    stage = bigquery.Table(table_id, schema=schema)
    stage.expires = datetime.now(UTC) + STAGE_EXPIRATION
    client.create_table(stage)

    job_config = bigquery.LoadJobConfig(
        schema=schema,
        source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
        write_disposition=bigquery.WriteDisposition.WRITE_EMPTY,
    )
    client.load_table_from_json(rows, table_id, job_config=job_config).result()


def land_canonical_batch(
    client: bigquery.Client,
    entity: str,
    endpoint: str,
    extracted_at: datetime,
    canonical: Sequence[tuple[str, str]],
    dataset: str | None = None,
) -> None:
    """Lands one batch of already canonicalized (payload_hash, payload) pairs atomically.

    Shared by the live writer and the backfill, so both produce the same rows.
    ``dataset`` is the company's raw dataset; see dataset_id for the default.
    """
    if not canonical:
        raise ValueError(f"Refusing to land an empty batch of {entity} in BigQuery.")
    if extracted_at.tzinfo is None:
        raise ValueError("extracted_at must be timezone-aware.")

    target = dataset_id(dataset)
    suffix = uuid.uuid4().hex
    stage_payloads = f"{target}._stage_{entity}_payloads_{suffix}"
    stage_batches = f"{target}._stage_{entity}_batches_{suffix}"

    distinct: dict[str, str] = {}
    for payload_hash, payload in canonical:
        distinct.setdefault(payload_hash, payload)

    script = _LAND_SCRIPT.format(
        batches=f"{target}.{BATCHES_TABLE}",
        payloads=f"{target}.{PAYLOADS_TABLE}",
        stage_payloads=stage_payloads,
        stage_batches=stage_batches,
    )
    job_config = bigquery.QueryJobConfig(
        query_parameters=[
            bigquery.ScalarQueryParameter("entity", "STRING", entity),
            bigquery.ScalarQueryParameter("endpoint", "STRING", endpoint),
            bigquery.ScalarQueryParameter("extracted_at", "TIMESTAMP", extracted_at),
        ]
    )

    try:
        _create_stage(
            client,
            stage_payloads,
            STAGE_PAYLOADS_SCHEMA,
            [{"payload_hash": h, "payload": p} for h, p in distinct.items()],
        )
        _create_stage(client, stage_batches, STAGE_BATCHES_SCHEMA, [{"payload_hash": h} for h, _ in canonical])
        client.query(script, job_config=job_config).result()
    finally:
        for stage in (stage_payloads, stage_batches):
            try:
                client.delete_table(stage, not_found_ok=True)
            except Exception:
                # Not raised: it would mask the real error, and the 1-day
                # expiration removes the table anyway.
                logger.exception(f"Could not drop stage table {stage}; it expires in {STAGE_EXPIRATION}.")

    logger.info(
        f"bigquery {target} {entity}: {len(canonical)} records ({len(distinct)} distinct in batch) "
        f"landed at {extracted_at.isoformat()}."
    )


def write_raw_bigquery(
    entity: str,
    endpoint: str,
    records: list[dict],
    extracted_at: datetime,
    *,
    dataset: str,
    client: bigquery.Client | None = None,
) -> None:
    """Appends one extraction batch to one company's deduplicated BigQuery raw layer.

    ``dataset`` is required: a batch must never fall back to another company's raw.
    """
    validate_batch(entity, records)
    land_canonical_batch(
        client or get_bigquery_client(),
        entity,
        endpoint,
        extracted_at,
        [canonicalize(record) for record in records],
        dataset=dataset,
    )
