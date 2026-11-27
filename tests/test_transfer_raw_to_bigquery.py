from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from infra import bq_raw_writer
from infra.config import config
from infra.payload_hash import canonicalize
from scripts import transfer_raw_to_bigquery as transfer_mod
from scripts.transfer_raw_to_bigquery import PgBatch

OLD = datetime(2026, 11, 25, 3, 0, tzinfo=UTC)
NEW = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)


@pytest.fixture
def wired(monkeypatch):
    monkeypatch.setattr(config, "GCP_PROJECT", "test-project")
    batches = [PgBatch(OLD, "/listar/veiculo", 2), PgBatch(NEW, "/listar/veiculo", 1)]
    rows = {OLD: [{"id": 1}, {"id": 2}], NEW: [{"id": 3}]}
    streamed: list[datetime] = []

    def fake_iter(conn, entity, extracted_at):
        streamed.append(extracted_at)
        return iter([canonicalize(r) for r in rows[extracted_at]])

    landed: list[tuple] = []
    monkeypatch.setattr(transfer_mod, "list_pg_batches", lambda conn, entity: batches)
    monkeypatch.setattr(transfer_mod, "iter_pg_batch", fake_iter)
    monkeypatch.setattr(
        bq_raw_writer,
        "land_canonical_batch",
        lambda client, entity, endpoint, at, canonical: landed.append((entity, endpoint, at, len(canonical))),
    )
    engine = MagicMock()
    return engine, streamed, landed


def test_transfer_skips_batches_already_in_bigquery(monkeypatch, wired):
    engine, streamed, landed = wired
    monkeypatch.setattr(transfer_mod, "bq_manifest_counts", lambda client, entity: {OLD: 2})

    transfer_mod.transfer(engine, MagicMock(), ["vehicles"])

    assert streamed == [NEW]  # the present batch is not even read from Postgres
    assert landed == [("vehicles", "/listar/veiculo", NEW, 1)]  # original _extracted_at and _endpoint


def test_transfer_is_a_no_op_when_everything_is_present(monkeypatch, wired):
    engine, streamed, landed = wired
    monkeypatch.setattr(transfer_mod, "bq_manifest_counts", lambda client, entity: {OLD: 2, NEW: 1})

    transfer_mod.transfer(engine, MagicMock(), ["vehicles"])

    assert streamed == [] and landed == []


def test_transfer_fails_when_streamed_rows_differ_from_the_count(monkeypatch, wired):
    engine, _, landed = wired
    monkeypatch.setattr(transfer_mod, "bq_manifest_counts", lambda client, entity: {})
    monkeypatch.setattr(
        transfer_mod, "list_pg_batches", lambda conn, entity: [PgBatch(OLD, "/listar/veiculo", 5)]
    )

    with pytest.raises(transfer_mod.TransferError, match="expected 5"):
        transfer_mod.transfer(engine, MagicMock(), ["vehicles"])
    assert landed == []
