-- Raw landing layer in BigQuery, deduplicated.
--
-- Why not a copy of the Postgres layout (one table per entity, one row per
-- record): every night lands a full snapshot of vehicles and customers, so 95%
-- of the Postgres raw layer is the same payload landed again. 4.4 GB logical
-- there is 206 MB of distinct payloads. Here each distinct payload is stored
-- once, and a manifest records which payloads made up each batch.
--
--   payloads  one row per distinct (entity, payload_hash). payload is the
--             canonical JSON text of the record:
--               json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
--             and payload_hash its sha256 hex. STRING, not JSON, so numbers
--             keep the exact text they were hashed with. first_seen_at is the
--             _extracted_at of the batch that first landed it.
--   batches   the manifest: one row per record of every batch, duplicates
--             within a batch kept, so a batch's row count equals the Postgres
--             row count of the same batch.
--
-- Invariants (the same ones as sql/ddl/010_raw_schema.sql, restated for this
-- layout):
--   * Append-only. No UPDATE, no DELETE, on either table.
--   * Any past batch is exactly reconstructible:
--       SELECT b._extracted_at, b._endpoint, p.payload
--       FROM batches b JOIN payloads p USING (entity, payload_hash)
--       WHERE b.entity = @entity AND b._extracted_at = @extracted_at
--     which requires (entity, payload_hash) to be unique in payloads. The writer
--     guarantees it with WHERE NOT EXISTS inside one transaction per batch; it
--     relies on a single writer per entity at a time, which the pipeline has.
--   * _extracted_at is identical for every row of one batch, and a batch lands
--     whole or not at all (payloads and manifest in one transaction), so
--     max(_extracted_at) per entity always selects a complete extraction.
--
-- __PROJECT__, __DATASET__ and __LOCATION__ are replaced by
-- infra/bq_raw_writer.apply_raw_schema from config, after validating each one
-- as a plain identifier.

CREATE SCHEMA IF NOT EXISTS `__PROJECT__.__DATASET__`
OPTIONS (location = '__LOCATION__');

CREATE TABLE IF NOT EXISTS `__PROJECT__.__DATASET__.payloads` (
    entity        STRING    NOT NULL,
    payload_hash  STRING    NOT NULL,
    payload       STRING    NOT NULL,
    first_seen_at TIMESTAMP NOT NULL
)
CLUSTER BY entity, payload_hash;

CREATE TABLE IF NOT EXISTS `__PROJECT__.__DATASET__.batches` (
    entity        STRING    NOT NULL,
    _extracted_at TIMESTAMP NOT NULL,
    _endpoint     STRING    NOT NULL,
    payload_hash  STRING    NOT NULL
)
PARTITION BY DATE(_extracted_at)
CLUSTER BY entity;
