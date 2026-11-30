"""Multi-company runs: EMPRESAS parsing, per-company context, and that no company ever sees another's credentials.

Nothing here reaches a network: every HTTP call and every BigQuery client is faked.
"""

from unittest.mock import MagicMock

import pytest

import extract.extract_invoice_lookups as lookups
from extract.extract_statuses import run_status_extraction
from infra import bq_raw_writer, raw_writer
from infra.authenticator import authenticate_user
from infra.config import Config, config
from infra.empresa import Empresa, configured_empresas, load_empresa
from tests.empresas import COMPANY_CTX, GUARDIAN_CTX

COMPANY_ENV = {
    "API_BASE_URL": "https://sga.example.test",
    "API_KEY": "company-key",
    "SYSTEM_USER": "company-user",
    "SYSTEM_PASSWORD": "company-pw",
}
GUARDIAN_ENV = {
    "GUARDIAN_API_KEY": "guardian-key",
    "GUARDIAN_SYSTEM_USER": "guardian-user",
    "GUARDIAN_SYSTEM_PASSWORD": "guardian-pw",
}


@pytest.fixture(autouse=True)
def _no_instance_shadows(monkeypatch):
    """Reads go through the class attributes these tests patch.

    Other test modules monkeypatch attributes on the `config` instance; undoing
    that leaves an instance attribute behind that shadows the class value. Here
    they are removed for the duration of each test.
    """
    for name in list(vars(config)):
        monkeypatch.delattr(config, name)


@pytest.fixture
def cfg(monkeypatch):
    """A BigQuery-only job (the Cloud Run shape) with Company configured and Guardian not."""
    for name, value in COMPANY_ENV.items():
        monkeypatch.setattr(Config, name, value)
    for name in (*GUARDIAN_ENV, "GUARDIAN_API_BASE_URL", "DB_NAME", "DB_USER", "DB_PASSWORD"):
        monkeypatch.setattr(Config, name, None)
    monkeypatch.setattr(Config, "EMPRESAS", "company")
    monkeypatch.setattr(Config, "RAW_TARGETS", "bigquery")
    monkeypatch.setattr(Config, "DBT_TARGET", "bq")
    monkeypatch.setattr(Config, "GCP_PROJECT", "test-project")
    monkeypatch.setattr(Config, "BQ_RAW_DATASET", "raw")
    monkeypatch.setattr(Config, "BQ_RAW_DATASET_GUARDIAN", "raw_guardian")
    return monkeypatch


@pytest.fixture
def with_guardian(cfg):
    for name, value in GUARDIAN_ENV.items():
        cfg.setattr(Config, name, value)
    cfg.setattr(Config, "EMPRESAS", "company,guardian")
    return cfg


# --- EMPRESAS parsing ---------------------------------------------------------------------


def test_the_default_is_company_only(cfg):
    """Until guardian is enabled, the deployment behaves exactly as before."""
    assert Config.EMPRESAS == "company"
    assert Config.empresas() == ["company"]
    Config.validate()


def test_names_are_stripped_lowercased_and_keep_their_order(cfg):
    cfg.setattr(Config, "EMPRESAS", " Guardian , COMPANY ")
    assert Config.empresas() == ["guardian", "company"]


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("company,guardain", "unknown"),
        ("company,company", "more than once"),
        ("company, COMPANY", "more than once"),
        ("company,", "empty entry"),
        (" , ", "empty entry"),
        ("", "empty entry"),
    ],
)
def test_a_malformed_list_is_refused_rather_than_guessed(cfg, value, reason):
    cfg.setattr(Config, "EMPRESAS", value)
    with pytest.raises(ValueError, match=reason):
        Config.empresas()
    with pytest.raises(ValueError, match="EMPRESAS"):
        Config.validate()


# --- validation ---------------------------------------------------------------------------


def test_company_only_does_not_need_guardian_credentials(cfg):
    assert not set(GUARDIAN_ENV) & set(Config.required_vars())


def test_enabling_guardian_lists_every_missing_guardian_variable(cfg):
    cfg.setattr(Config, "EMPRESAS", "company,guardian")
    with pytest.raises(RuntimeError) as excinfo:
        Config.validate()
    for name in GUARDIAN_ENV:
        assert name in str(excinfo.value)


def test_guardian_with_its_credentials_validates(with_guardian):
    Config.validate()


@pytest.mark.parametrize(("raw_targets", "dbt_target"), [("postgres,bigquery", "bq"), ("bigquery", "dev")])
def test_guardian_is_bigquery_only(with_guardian, raw_targets, dbt_target):
    """The PostgreSQL raw layer and warehouse have no column telling the companies apart."""
    with_guardian.setattr(Config, "RAW_TARGETS", raw_targets)
    with_guardian.setattr(Config, "DBT_TARGET", dbt_target)
    with pytest.raises(RuntimeError, match="BigQuery only"):
        Config.validate()


def test_the_notebook_shape_still_validates_for_company(cfg):
    for name in ("DB_NAME", "DB_USER", "DB_PASSWORD"):
        cfg.setattr(Config, name, "x")
    cfg.setattr(Config, "RAW_TARGETS", "postgres")
    cfg.setattr(Config, "DBT_TARGET", "dev")
    Config.validate()


def test_guardian_may_not_share_company_raw_dataset(with_guardian):
    with_guardian.setattr(Config, "BQ_RAW_DATASET_GUARDIAN", "raw")
    with pytest.raises(RuntimeError, match="BQ_RAW_DATASET_GUARDIAN"):
        Config.validate()


def test_guardian_alone_needs_a_base_url(with_guardian):
    with_guardian.setattr(Config, "EMPRESAS", "guardian")
    for name in COMPANY_ENV:
        with_guardian.setattr(Config, name, None)
    with pytest.raises(RuntimeError, match="API_BASE_URL"):
        Config.validate()
    with_guardian.setattr(Config, "GUARDIAN_API_BASE_URL", "https://guardian.example.test")
    Config.validate()


# --- the company context ------------------------------------------------------------------


def test_contexts_carry_each_company_own_credentials_and_dataset(with_guardian):
    company, guardian = configured_empresas()

    assert (company.name, company.raw_dataset) == ("company", "raw")
    assert (company.credentials.api_key, company.credentials.user) == ("company-key", "company-user")
    assert (guardian.name, guardian.raw_dataset) == ("guardian", "raw_guardian")
    assert (guardian.credentials.api_key, guardian.credentials.user, guardian.credentials.password) == (
        "guardian-key",
        "guardian-user",
        "guardian-pw",
    )
    # Same Hinova host unless overridden.
    assert guardian.credentials.base_url == "https://sga.example.test"


def test_guardian_base_url_can_be_overridden(with_guardian):
    with_guardian.setattr(Config, "GUARDIAN_API_BASE_URL", "https://guardian.example.test")
    assert load_empresa("guardian").credentials.base_url == "https://guardian.example.test"
    assert load_empresa("company").credentials.base_url == "https://sga.example.test"


def test_guardian_never_falls_back_to_company_credentials(with_guardian):
    with_guardian.setattr(Config, "GUARDIAN_API_KEY", None)
    with pytest.raises(RuntimeError, match="GUARDIAN_API_KEY"):
        load_empresa("guardian")


def test_secrets_stay_out_of_repr(with_guardian):
    text = repr(load_empresa("guardian"))
    assert "guardian" in text
    for secret in GUARDIAN_ENV.values():
        assert secret not in text


def test_an_unknown_empresa_is_refused(cfg):
    with pytest.raises(ValueError, match="Unknown empresa"):
        load_empresa("acme")


# --- credential isolation through the real code path -------------------------------------


class _FakeSga:
    """Two SGA systems behind fake HTTP. A token is only valid on the system that issued it."""

    def __init__(self) -> None:
        self.logins: list[tuple[str, dict, str]] = []
        self.reads: list[tuple[str, str]] = []

    @staticmethod
    def _response(body: object) -> MagicMock:
        response = MagicMock(status_code=200)
        response.json.return_value = body
        return response

    def post(self, url: str, headers: dict, json: dict, timeout: int) -> MagicMock:
        self.logins.append((url, json, headers["Authorization"]))
        return self._response({"token_usuario": f"token|{url}|{json['usuario']}"})

    def get(self, url: str, headers: dict, timeout: int, **_: object) -> MagicMock:
        self.reads.append((url, headers["Authorization"]))
        return self._response([{"codigo_situacao": "1"}])


@pytest.fixture
def fake_sga(monkeypatch):
    sga = _FakeSga()
    monkeypatch.setattr("infra.authenticator.requests.post", sga.post)
    monkeypatch.setattr("infra.api_fetcher.requests.get", sga.get)
    return sga


@pytest.fixture
def landed(monkeypatch):
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(Config, "RAW_TARGETS", "bigquery")
    monkeypatch.setattr(raw_writer, "_write_raw_postgres", lambda *a: pytest.fail("must not write to PostgreSQL"))
    monkeypatch.setattr(
        bq_raw_writer, "write_raw_bigquery", lambda entity, *_, dataset, **__: calls.append((entity, dataset))
    )
    return calls


def test_authentication_uses_only_the_credentials_it_is_given(fake_sga):
    authenticate_user(GUARDIAN_CTX.credentials)

    url, body, auth = fake_sga.logins[0]
    assert url == "https://guardian.example.test/usuario/autenticar"
    assert body == {"usuario": "guardian-user", "senha": "guardian-pw"}
    assert auth == "Bearer guardian-key"


def test_each_company_extraction_logs_in_reads_and_lands_as_that_company(fake_sga, landed):
    run_status_extraction(COMPANY_CTX)
    run_status_extraction(GUARDIAN_CTX)

    assert [(url.split("/usuario")[0], body["usuario"]) for url, body, _ in fake_sga.logins] == [
        ("https://company.example.test", "company-user"),
        ("https://guardian.example.test", "guardian-user"),
    ]
    for url, auth in fake_sga.reads:
        host = url.split("/listar")[0]
        # The bearer token on every read was issued by the same host, to that company's user.
        assert auth.startswith(f"Bearer token|{host}/usuario/autenticar|")
        expected_user = "guardian-user" if "guardian" in host else "company-user"
        assert auth.endswith(f"|{expected_user}")
    assert landed == [
        ("statuses", "raw"),
        ("invoice_statuses", "raw"),
        ("statuses", "raw_guardian"),
        ("invoice_statuses", "raw_guardian"),
    ]


def test_guardian_is_never_written_to_the_postgres_raw_layer(monkeypatch):
    monkeypatch.setattr(Config, "RAW_TARGETS", "postgres,bigquery")
    monkeypatch.setattr(raw_writer, "_write_raw_postgres", lambda *a: pytest.fail("must not write"))
    monkeypatch.setattr(bq_raw_writer, "write_raw_bigquery", lambda *a, **k: pytest.fail("must not write"))

    with pytest.raises(ValueError, match="PostgreSQL raw layer"):
        raw_writer.write_raw("regionals", "/x", [{"a": 1}], empresa=GUARDIAN_CTX)


# --- invoice reconciliation, per company -------------------------------------------------


def test_lookup_candidates_are_filtered_by_empresa_and_read_its_own_raw(monkeypatch):
    client = MagicMock()
    client.project = "test-project"
    client.query.return_value.result.return_value = [{"nosso_numero": 77, "codigo_boleto": 7}]
    monkeypatch.setattr(Config, "DBT_TARGET", "bq")
    monkeypatch.setattr(Config, "GCP_PROJECT", "test-project")
    monkeypatch.setattr(bq_raw_writer, "get_bigquery_client", lambda: client)

    assert lookups.find_candidates(GUARDIAN_CTX) == {"77": "7"}

    sql = client.query.call_args.args[0]
    assert "f.empresa = @empresa" in sql
    assert "`test-project.raw_guardian.batches`" in sql
    assert "`test-project.raw_guardian.payloads`" in sql
    assert "`test-project.raw.batches`" not in sql
    params = {p.name: p.value for p in client.query.call_args.kwargs["job_config"].query_parameters}
    assert params == {"empresa": "guardian"}


def test_the_postgres_candidate_query_is_filtered_by_empresa_too():
    assert "f.empresa = :empresa" in str(lookups.CANDIDATES_SQL)


def test_guardian_reconciliation_needs_the_bigquery_warehouse(monkeypatch):
    monkeypatch.setattr(Config, "DBT_TARGET", "dev")
    monkeypatch.setattr(lookups, "get_db_engine", lambda: pytest.fail("must not touch PostgreSQL"))
    with pytest.raises(ValueError, match="BigQuery"):
        lookups.find_candidates(GUARDIAN_CTX)


def test_guardian_reconciliation_calls_guardian_and_lands_in_guardian(monkeypatch):
    seen: dict[str, object] = {}

    class _Fetcher:
        def __init__(self, base_url: str, token: str, **_: object) -> None:
            seen["base_url"], seen["token"] = base_url, token

        def fetch_one(self, endpoint: str) -> dict:
            return {"codigo_boleto": "7"}

    def _candidates(empresa: Empresa) -> dict[str, str]:
        seen["candidates_for"] = empresa.name
        return {"77": "7"}

    def _write_raw(entity: str, endpoint: str, records: list[dict], *, empresa: Empresa) -> None:
        seen["landed"] = (entity, empresa.name, empresa.raw_dataset)

    monkeypatch.setattr(lookups, "find_candidates", _candidates)
    monkeypatch.setattr(lookups, "authenticate_user", lambda credentials: f"token-{credentials.user}")
    monkeypatch.setattr(lookups, "APIFetcher", _Fetcher)
    monkeypatch.setattr(lookups, "write_raw", _write_raw)

    lookups.run_invoice_lookup_extraction(GUARDIAN_CTX)

    assert seen["candidates_for"] == "guardian"
    assert seen["base_url"] == "https://guardian.example.test"
    assert seen["token"] == "token-guardian-user"
    assert seen["landed"] == ("invoice_lookups", "guardian", "raw_guardian")
