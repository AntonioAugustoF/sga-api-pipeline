"""One-off backfill of the whole Postgres raw history into the deduplicated BigQuery raw layer.

    python -m scripts.transfer_raw_to_bigquery --dry-run   # Postgres only, read-only
    python -m scripts.transfer_raw_to_bigquery             # transfer missing batches
    python -m scripts.transfer_raw_to_bigquery --verify    # compare both sides

Each Postgres batch (entity, _extracted_at) is read with a server-side cursor
and landed through the same atomic path as the live writer, keeping its
original _extracted_at and _endpoint. Only one batch is ever held in memory.
Batches already in the BigQuery manifest are skipped, so the script is
idempotent and resumable: a batch is either fully in the manifest or absent.

Batches are processed oldest first, so payloads.first_seen_at ends up as the
first batch that carried each payload.
"""

import argparse
import json
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import Text, cast, func, select
from sqlalchemy.engine import Connection, Engine

from infra.db_connector import get_db_engine
from infra.logger import get_logger
from infra.payload_hash import canonicalize
from infra.raw_writer import KNOWN_ENTITIES, _raw_table

if TYPE_CHECKING:
    from google.cloud import bigquery

logger = get_logger(__name__)

# Rows per server-side cursor fetch.
FETCH_SIZE = 5000

# Logical bytes BigQuery bills per value: STRING is 2 + UTF-8 length, TIMESTAMP 8.
_TIMESTAMP_BYTES = 8
_HASH_BYTES = 2 + 64


class TransferError(RuntimeError):
    """Raised when the Postgres history cannot be transferred as it is."""


class TransferVerificationError(RuntimeError):
    """Raised when the BigQuery raw layer does not reproduce the Postgres one."""


@dataclass(frozen=True)
class PgBatch:
    extracted_at: datetime
    endpoint: str
    rows: int


@dataclass
class EntityStats:
    entity: str
    batches: int = 0
    rows: int = 0
    distinct_payloads: int = 0
    multi_endpoint_batches: int = 0
    payloads_bytes: int = 0
    manifest_bytes: int = 0

    @property
    def logical_mb(self) -> float:
        return (self.payloads_bytes + self.manifest_bytes) / 1024**2


def _string_bytes(value: str) -> int:
    return 2 + len(value.encode("utf-8"))


def _utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


def _readonly(engine: Engine) -> Connection:
    return engine.connect().execution_options(postgresql_readonly=True)


def list_pg_batches(conn: Connection, entity: str) -> list[PgBatch]:
    """Every batch of raw.<entity>, oldest first. One endpoint per batch is required."""
    raw = _raw_table(entity)
    stmt = (
        select(raw.c._extracted_at, func.min(raw.c._endpoint), func.count(func.distinct(raw.c._endpoint)), func.count())
        .group_by(raw.c._extracted_at)
        .order_by(raw.c._extracted_at)
    )
    batches = []
    for extracted_at, endpoint, endpoints, rows in conn.execute(stmt):
        if endpoints != 1:
            raise TransferError(
                f"raw.{entity} batch {extracted_at.isoformat()} has {endpoints} endpoints; "
                f"the BigQuery manifest keys a batch by (entity, _extracted_at) and expects one."
            )
        batches.append(PgBatch(_utc(extracted_at), endpoint, rows))
    return batches


def iter_pg_batch(conn: Connection, entity: str, extracted_at: datetime) -> Iterator[tuple[str, str]]:
    """Streams (payload_hash, payload) for one batch through a server-side cursor."""
    raw = _raw_table(entity)
    stmt = select(cast(raw.c.payload, Text)).where(raw.c._extracted_at == extracted_at)
    for (payload_text,) in conn.execution_options(yield_per=FETCH_SIZE).execute(stmt):
        yield canonicalize(json.loads(payload_text))


def iter_pg_entity(conn: Connection, entity: str) -> Iterator[tuple[datetime, str, str, str]]:
    """Streams (_extracted_at, _endpoint, payload_hash, payload) for the whole entity."""
    raw = _raw_table(entity)
    stmt = select(raw.c._extracted_at, raw.c._endpoint, cast(raw.c.payload, Text))
    for extracted_at, endpoint, payload_text in conn.execution_options(yield_per=FETCH_SIZE).execute(stmt):
        payload_hash, payload = canonicalize(json.loads(payload_text))
        yield extracted_at, endpoint, payload_hash, payload


def dry_run(engine: Engine, entities: list[str]) -> list[EntityStats]:
    """Reports what a full transfer would land, reading Postgres only."""
    report = []
    with _readonly(engine) as conn:
        for entity in entities:
            stats = EntityStats(entity)
            seen: set[str] = set()
            endpoints_by_batch: dict[datetime, set[str]] = {}
            for extracted_at, endpoint, payload_hash, payload in iter_pg_entity(conn, entity):
                stats.rows += 1
                endpoints_by_batch.setdefault(extracted_at, set()).add(endpoint)
                stats.manifest_bytes += (
                    _string_bytes(entity) + _TIMESTAMP_BYTES + _string_bytes(endpoint) + _HASH_BYTES
                )
                if payload_hash not in seen:
                    seen.add(payload_hash)
                    stats.payloads_bytes += (
                        _string_bytes(entity) + _HASH_BYTES + _string_bytes(payload) + _TIMESTAMP_BYTES
                    )
            stats.batches = len(endpoints_by_batch)
            stats.distinct_payloads = len(seen)
            stats.multi_endpoint_batches = sum(1 for e in endpoints_by_batch.values() if len(e) > 1)
            logger.info(
                f"{entity}: batches={stats.batches} rows={stats.rows} distinct_payloads={stats.distinct_payloads} "
                f"payloads_mb={stats.payloads_bytes / 1024**2:.1f} manifest_mb={stats.manifest_bytes / 1024**2:.1f} "
                f"logical_mb={stats.logical_mb:.1f} multi_endpoint_batches={stats.multi_endpoint_batches}"
            )
            report.append(stats)

    total_mb = sum(s.logical_mb for s in report)
    logger.info(
        f"TOTAL: batches={sum(s.batches for s in report)} rows={sum(s.rows for s in report)} "
        f"distinct_payloads={sum(s.distinct_payloads for s in report)} logical_mb={total_mb:.1f}"
    )
    return report


def bq_manifest_counts(client: "bigquery.Client", entity: str) -> dict[datetime, int]:
    """Rows per batch already in the BigQuery manifest for one entity."""
    from google.cloud import bigquery

    from infra.bq_raw_writer import BATCHES_TABLE, dataset_id

    job_config = bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("entity", "STRING", entity)]
    )
    sql = (
        f"SELECT _extracted_at, COUNT(*) AS n FROM `{dataset_id()}.{BATCHES_TABLE}` "
        f"WHERE entity = @entity GROUP BY _extracted_at"
    )
    return {_utc(row["_extracted_at"]): row["n"] for row in client.query(sql, job_config=job_config).result()}


def transfer(engine: Engine, client: "bigquery.Client", entities: list[str]) -> None:
    """Lands every Postgres batch the BigQuery manifest does not have yet."""
    from infra.bq_raw_writer import land_canonical_batch

    with _readonly(engine) as conn:
        for entity in entities:
            present = bq_manifest_counts(client, entity)
            batches = list_pg_batches(conn, entity)
            missing = [b for b in batches if b.extracted_at not in present]
            logger.info(f"{entity}: {len(batches)} batches in Postgres, {len(missing)} to transfer.")
            for batch in missing:
                canonical = list(iter_pg_batch(conn, entity, batch.extracted_at))
                if len(canonical) != batch.rows:
                    raise TransferError(
                        f"raw.{entity} batch {batch.extracted_at.isoformat()} streamed {len(canonical)} rows, "
                        f"expected {batch.rows}."
                    )
                land_canonical_batch(client, entity, batch.endpoint, batch.extracted_at, canonical)


def verify(engine: Engine, client: "bigquery.Client", entities: list[str]) -> None:
    """Compares per batch the row counts and per entity the distinct hashes. Raises on any mismatch."""
    from google.cloud import bigquery

    from infra.bq_raw_writer import BATCHES_TABLE, PAYLOADS_TABLE, dataset_id

    problems: list[str] = []
    with _readonly(engine) as conn:
        for entity in entities:
            pg_counts = {b.extracted_at: b.rows for b in list_pg_batches(conn, entity)}
            bq_counts = bq_manifest_counts(client, entity)
            for extracted_at in sorted(set(pg_counts) | set(bq_counts)):
                pg_n, bq_n = pg_counts.get(extracted_at, 0), bq_counts.get(extracted_at, 0)
                if pg_n != bq_n:
                    problems.append(f"{entity} {extracted_at.isoformat()}: postgres={pg_n} bigquery={bq_n}")

            pg_hashes = {payload_hash for _, _, payload_hash, _ in iter_pg_entity(conn, entity)}
            job_config = bigquery.QueryJobConfig(
                query_parameters=[bigquery.ScalarQueryParameter("entity", "STRING", entity)]
            )
            target = dataset_id()
            payload_rows = list(
                client.query(
                    f"SELECT payload_hash FROM `{target}.{PAYLOADS_TABLE}` WHERE entity = @entity",
                    job_config=job_config,
                ).result()
            )
            bq_hashes = {row["payload_hash"] for row in payload_rows}
            manifest_hashes = {
                row["payload_hash"]
                for row in client.query(
                    f"SELECT DISTINCT payload_hash FROM `{target}.{BATCHES_TABLE}` WHERE entity = @entity",
                    job_config=job_config,
                ).result()
            }
            if len(payload_rows) != len(bq_hashes):
                problems.append(f"{entity}: {len(payload_rows) - len(bq_hashes)} duplicate hashes in payloads")
            if pg_hashes != bq_hashes:
                problems.append(
                    f"{entity}: distinct hashes differ (postgres only {len(pg_hashes - bq_hashes)}, "
                    f"bigquery only {len(bq_hashes - pg_hashes)})"
                )
            if manifest_hashes - bq_hashes:
                problems.append(f"{entity}: {len(manifest_hashes - bq_hashes)} manifest hashes missing from payloads")
            logger.info(f"{entity}: verified {len(pg_counts)} batches, {len(pg_hashes)} distinct payloads.")

    if problems:
        raise TransferVerificationError(f"{len(problems)} mismatches:\n" + "\n".join(problems))
    logger.info("BigQuery raw layer reproduces the Postgres one.")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="report what would land; reads Postgres only")
    mode.add_argument("--verify", action="store_true", help="compare Postgres and BigQuery; raises on mismatch")
    parser.add_argument(
        "--entity", action="append", choices=sorted(KNOWN_ENTITIES), help="limit to these entities (repeatable)"
    )
    args = parser.parse_args(argv)
    entities = sorted(args.entity or KNOWN_ENTITIES)

    engine = get_db_engine()
    if args.dry_run:
        dry_run(engine, entities)
        return

    from infra.bq_raw_writer import apply_raw_schema, get_bigquery_client

    client = get_bigquery_client()
    if args.verify:
        verify(engine, client, entities)
        return

    apply_raw_schema(client)
    transfer(engine, client, entities)


if __name__ == "__main__":
    main()
