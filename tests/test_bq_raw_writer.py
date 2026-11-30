from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from infra import bq_raw_writer, raw_writer
from infra.config import config
from infra.payload_hash import canonical_json, canonicalize
from tests.empresas import COMPANY_CTX

EXTRACTED_AT = datetime(2026, 11, 27, 3, 0, tzinfo=UTC)


@pytest.fixture
def bq_config(monkeypatch):
    monkeypatch.setattr(config, "GCP_PROJECT", "test-project")
    monkeypatch.setattr(config, "BQ_RAW_DATASET", "raw")
    monkeypatch.setattr(config, "BQ_LOCATION", "southamerica-east1")


# --- canonical hashing ------------------------------------------------------------------


def test_hash_does_not_depend_on_key_order():
    a = {"b": 1, "a": {"y": [1, 2], "x": "é"}}
    b = {"a": {"x": "é", "y": [1, 2]}, "b": 1}
    assert canonicalize(a) == canonicalize(b)


def test_canonical_text_and_hash_are_stable():
    """Changing the canonical form silently re-keys every payload: pin it."""
    payload_hash, payload = canonicalize({"placa": "ÁBC1D23", "valor": 10.5, "id": 7})
    assert payload == '{"id":7,"placa":"ÁBC1D23","valor":10.5}'
    # sha256 of the UTF-8 text above, computed independently with sha256sum.
    assert payload_hash == "720ecc42ba4ef296af29a43f9f098217ac0c63cc9a1bc4574193302439d4ce0b"
    assert canonicalize({"id": 7, "valor": 10.5, "placa": "ÁBC1D23"})[0] == payload_hash


def test_different_values_hash_differently():
    assert canonicalize({"a": 1})[0] != canonicalize({"a": "1"})[0]
    assert canonical_json({"a": None}) == '{"a":null}'


# --- validations --------------------------------------------------------------------------


def test_bigquery_rejects_unknown_entity(bq_config):
    with pytest.raises(ValueError, match="Unknown raw entity"):
        bq_raw_writer.write_raw_bigquery("x; drop", "/x", [{"a": 1}], EXTRACTED_AT, dataset="raw", client=MagicMock())


def test_bigquery_rejects_empty_batch(bq_config):
    client = MagicMock()
    with pytest.raises(ValueError, match="empty batch"):
        bq_raw_writer.write_raw_bigquery("vehicles", "/listar/veiculo", [], EXTRACTED_AT, dataset="raw", client=client)
    client.assert_not_called()
    assert not client.method_calls


def test_missing_project_fails_loudly(monkeypatch):
    monkeypatch.setattr(config, "GCP_PROJECT", None)
    with pytest.raises(bq_raw_writer.BigQueryConfigError, match="GCP_PROJECT"):
        bq_raw_writer.write_raw_bigquery("vehicles", "/x", [{"a": 1}], EXTRACTED_AT, dataset="raw", client=MagicMock())


def test_ddl_renders_validated_identifiers(bq_config):
    ddl = bq_raw_writer.render_raw_schema_ddl()
    assert "__" not in ddl.replace("__PROJECT__", "")  # every placeholder replaced
    assert "`test-project.raw.payloads`" in ddl
    assert "`test-project.raw.batches`" in ddl
    assert "southamerica-east1" in ddl


def test_ddl_rejects_injected_dataset(bq_config, monkeypatch):
    monkeypatch.setattr(config, "BQ_RAW_DATASET", "raw`; DROP SCHEMA x; --")
    with pytest.raises(bq_raw_writer.BigQueryConfigError):
        bq_raw_writer.render_raw_schema_ddl()


# --- the write path -----------------------------------------------------------------------


def test_writer_uses_load_jobs_and_one_transaction(bq_config):
    client = MagicMock()
    records = [{"id": 1}, {"id": 2}, {"id": 1}]

    bq_raw_writer.write_raw_bigquery("vehicles", "/listar/veiculo", records, EXTRACTED_AT, dataset="raw", client=client)

    assert client.create_table.call_count == 2
    for call in client.create_table.call_args_list:
        assert call.args[0].expires is not None

    loads = client.load_table_from_json.call_args_list
    assert len(loads) == 2
    payload_rows, batch_rows = loads[0].args[0], loads[1].args[0]
    assert len(payload_rows) == 2  # distinct within the batch
    assert len(batch_rows) == 3  # duplicates kept in the manifest
    client.insert_rows_json.assert_not_called()  # never streaming inserts

    assert client.query.call_count == 1
    script = client.query.call_args.args[0]
    assert "BEGIN TRANSACTION" in script and "COMMIT TRANSACTION" in script
    assert "WHERE NOT EXISTS" in script
    assert "/listar/veiculo" not in script  # values are parameters, not interpolated
    params = {p.name: p.value for p in client.query.call_args.kwargs["job_config"].query_parameters}
    assert params == {"entity": "vehicles", "endpoint": "/listar/veiculo", "extracted_at": EXTRACTED_AT}

    dropped = [call.args[0] for call in client.delete_table.call_args_list]
    assert len(dropped) == 2
    assert all("_stage_vehicles_" in name for name in dropped)


def test_stage_tables_are_dropped_when_the_script_fails(bq_config):
    client = MagicMock()
    client.query.return_value.result.side_effect = RuntimeError("transaction aborted")

    with pytest.raises(RuntimeError, match="transaction aborted"):
        bq_raw_writer.write_raw_bigquery(
            "vehicles", "/listar/veiculo", [{"id": 1}], EXTRACTED_AT, dataset="raw", client=client
        )

    assert client.delete_table.call_count == 2


def test_stage_drop_failure_does_not_mask_the_real_error(bq_config):
    client = MagicMock()
    client.query.return_value.result.side_effect = RuntimeError("transaction aborted")
    client.delete_table.side_effect = RuntimeError("drop failed")

    with pytest.raises(RuntimeError, match="transaction aborted"):
        bq_raw_writer.write_raw_bigquery(
            "vehicles", "/listar/veiculo", [{"id": 1}], EXTRACTED_AT, dataset="raw", client=client
        )


# --- RAW_TARGETS dispatch -----------------------------------------------------------------


@pytest.fixture
def targets(monkeypatch):
    calls: list[tuple[str, datetime]] = []
    monkeypatch.setattr(raw_writer, "_write_raw_postgres", lambda e, ep, r, at: calls.append(("postgres", at)))
    monkeypatch.setattr(bq_raw_writer, "write_raw_bigquery", lambda e, ep, r, at, **kw: calls.append(("bigquery", at)))
    return calls


def test_default_target_is_postgres_only(monkeypatch, targets):
    monkeypatch.setattr(config, "RAW_TARGETS", "postgres")
    at = raw_writer.write_raw("regionals", "/x", [{"a": 1}], empresa=COMPANY_CTX)
    assert targets == [("postgres", at)]


def test_both_targets_get_the_same_extracted_at(monkeypatch, targets):
    monkeypatch.setattr(config, "RAW_TARGETS", " bigquery , postgres ")
    at = raw_writer.write_raw("regionals", "/x", [{"a": 1}], empresa=COMPANY_CTX)
    assert targets == [("postgres", at), ("bigquery", at)]


def test_invalid_target_raises_before_writing(monkeypatch, targets):
    monkeypatch.setattr(config, "RAW_TARGETS", "postgres,bigqeury")
    with pytest.raises(ValueError, match="Invalid RAW_TARGETS"):
        raw_writer.write_raw("regionals", "/x", [{"a": 1}], empresa=COMPANY_CTX)
    assert targets == []


def test_empty_targets_raise(monkeypatch, targets):
    monkeypatch.setattr(config, "RAW_TARGETS", " , ")
    with pytest.raises(ValueError, match="Invalid RAW_TARGETS"):
        raw_writer.write_raw("regionals", "/x", [{"a": 1}], empresa=COMPANY_CTX)


def test_bigquery_failure_fails_the_call(monkeypatch):
    monkeypatch.setattr(config, "RAW_TARGETS", "postgres,bigquery")
    monkeypatch.setattr(raw_writer, "_write_raw_postgres", lambda *a: None)

    def boom(*args, **kwargs):
        raise RuntimeError("bigquery down")

    monkeypatch.setattr(bq_raw_writer, "write_raw_bigquery", boom)
    with pytest.raises(RuntimeError, match="bigquery down"):
        raw_writer.write_raw("regionals", "/x", [{"a": 1}], empresa=COMPANY_CTX)
