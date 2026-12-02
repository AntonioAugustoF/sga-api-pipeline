import os
from typing import ClassVar, Final

from dotenv import load_dotenv

# Carrega as variáveis do arquivo .env para o ambiente do Python
load_dotenv()

# Characters a copy-and-paste carries along without showing them. A value pasted
# from the first line of a file saved as "UTF-8 with BOM" arrived in Secret
# Manager as "\ufeffhttps://...", and requests refused the URL before the first
# call. Stripping them here protects every variable, wherever it came from.
_INVISIBLE_EDGES = "\ufeff\u200b\u200c\u200d\u2060 \t\r\n"


# The SGA systems this pipeline knows how to extract. In the warehouse the
# column that tells them apart is `empresa`, and it holds these exact names.
COMPANY: Final = "company"
GUARDIAN: Final = "guardian"
KNOWN_EMPRESAS: Final = (COMPANY, GUARDIAN)


def _env(name: str, default: str | None = None) -> str | None:
    """Reads an environment variable without invisible characters at its edges.

    Empty after cleaning counts as unset, so the default applies.
    """
    value = os.getenv(name)
    if value is None:
        return default
    cleaned = value.strip(_INVISIBLE_EDGES)
    return cleaned or default


class Config:
    """Gerenciador de configurações e variáveis de ambiente do pipeline."""

    # ====================================
    # 1. ACESSO AO BANCO DE DADOS (DB)
    # ====================================
    DB_HOST = _env("DB_HOST", "localhost")
    DB_PORT = _env("DB_PORT", "5432")
    DB_NAME = _env("DB_NAME")
    DB_USER = _env("DB_USER")
    DB_PASSWORD = _env("DB_PASSWORD")

    # ====================================
    # 2. ACESSO AO SISTEMA ORIGEM
    # ====================================
    SYSTEM_USER = _env("SYSTEM_USER")
    SYSTEM_PASSWORD = _env("SYSTEM_PASSWORD")

    # ====================================
    # 3. ACESSO À API
    # ====================================
    API_BASE_URL = _env("API_BASE_URL")
    API_KEY = _env("API_KEY")

    # ====================================
    # 3.1 EMPRESAS (sistemas SGA extraídos)
    # ====================================
    # Lista separada por vírgula, na ordem em que as empresas rodam. O padrão
    # mantém a execução de antes da Guardian: só a Company.
    EMPRESAS = _env("EMPRESAS", COMPANY)
    # Credenciais próprias da Guardian. Nunca caem para as da Company; só a URL
    # base cai para API_BASE_URL, porque o host da Hinova é o mesmo.
    GUARDIAN_API_BASE_URL = _env("GUARDIAN_API_BASE_URL")
    GUARDIAN_API_KEY = _env("GUARDIAN_API_KEY")
    GUARDIAN_SYSTEM_USER = _env("GUARDIAN_SYSTEM_USER")
    GUARDIAN_SYSTEM_PASSWORD = _env("GUARDIAN_SYSTEM_PASSWORD")

    # ====================================
    # 4. ALERTAS (opcional)
    # ====================================
    DISCORD_WEBHOOK_URL = _env("DISCORD_WEBHOOK_URL")
    # Id do usuário mencionado nas falhas, para o alerta gerar push no celular
    # independente da configuração de notificação do canal. Fora do código: é um
    # identificador de conta pessoal e este repositório é público.
    DISCORD_ALERT_USER_ID = _env("DISCORD_ALERT_USER_ID")

    # ====================================
    # 5. CAMADA RAW: DESTINOS E BIGQUERY (opcional)
    # ====================================
    # Lista separada por vírgula dos destinos de write_raw: "postgres", "bigquery".
    # Com mais de um, cada lote é gravado em todos e qualquer falha derruba a chamada.
    # Vazio conta como ausente (o .env.example traz as chaves sem valor).
    RAW_TARGETS = _env("RAW_TARGETS", "postgres")
    GCP_PROJECT = _env("GCP_PROJECT")
    # Raw da Company. O da Guardian é outro dataset, com o mesmo layout.
    BQ_RAW_DATASET = _env("BQ_RAW_DATASET", "raw")
    BQ_RAW_DATASET_GUARDIAN = _env("BQ_RAW_DATASET_GUARDIAN", "raw_guardian")
    # The dataset dbt builds (dbt/profiles.yml reads the same variable). Read here
    # by the invoice lookups, which select their candidates from the warehouse.
    BQ_ANALYTICS_DATASET = _env("BQ_ANALYTICS_DATASET", "analytics")
    BQ_LOCATION = _env("BQ_LOCATION", "southamerica-east1")

    # O warehouse que o dbt constrói: "dev" é o PostgreSQL, "bq" o BigQuery.
    # Também decide onde a reconciliação de boletos consulta a fact.
    DBT_TARGET = _env("DBT_TARGET", "dev")

    # ====================================
    # 5. ETAPAS OPCIONAIS
    # ====================================
    # Reconsulta individual de boletos abertos (extract_invoice_lookups). Ligada
    # por padrão. Desligada no notebook durante a execução em paralelo com a
    # nuvem, para que só um dos dois some chamadas individuais à API.
    INVOICE_LOOKUPS_ENABLED = _env("INVOICE_LOOKUPS_ENABLED")
    # nightly (default): everything. morning: the short run for the cobrança
    # spreadsheets; see orchestrators/run_pipeline.py.
    RUN_MODE = _env("RUN_MODE")

    REQUIRED_VARS: ClassVar[list[str]] = [
        "SYSTEM_USER", "SYSTEM_PASSWORD",
        "API_BASE_URL", "API_KEY",
    ]
    GUARDIAN_VARS: ClassVar[list[str]] = [
        "GUARDIAN_SYSTEM_USER", "GUARDIAN_SYSTEM_PASSWORD", "GUARDIAN_API_KEY",
    ]
    POSTGRES_VARS: ClassVar[list[str]] = ["DB_NAME", "DB_USER", "DB_PASSWORD"]
    BIGQUERY_VARS: ClassVar[list[str]] = ["GCP_PROJECT"]

    @classmethod
    def warehouse(cls) -> str:
        """'bigquery' or 'postgres': where dbt builds and the fact is read."""
        return "bigquery" if cls.DBT_TARGET == "bq" else "postgres"

    @classmethod
    def empresas(cls) -> list[str]:
        """Parses EMPRESAS into the ordered list of companies to extract.

        Strict: an unknown name, a duplicate or an empty list raises. A typo must
        not quietly drop a company from the run, nor run one twice.
        """
        names = [part.strip().lower() for part in (cls.EMPRESAS or "").split(",")]
        if not names or any(not name for name in names):
            raise ValueError(f"Invalid EMPRESAS {cls.EMPRESAS!r}: empty entry. Allowed: {list(KNOWN_EMPRESAS)}.")
        unknown = [name for name in names if name not in KNOWN_EMPRESAS]
        if unknown:
            raise ValueError(
                f"Invalid EMPRESAS {cls.EMPRESAS!r}: unknown {unknown}. Allowed: {list(KNOWN_EMPRESAS)}."
            )
        duplicated = sorted({name for name in names if names.count(name) > 1})
        if duplicated:
            raise ValueError(f"Invalid EMPRESAS {cls.EMPRESAS!r}: {duplicated} listed more than once.")
        return names

    @classmethod
    def _raw_target_set(cls) -> set[str]:
        return {t.strip().lower() for t in (cls.RAW_TARGETS or "").split(",") if t.strip()}

    @classmethod
    def required_vars(cls) -> list[str]:
        """The variables this configuration needs, which depend on where it writes and whom it extracts.

        A Cloud Run job writing only to BigQuery has no PostgreSQL to connect
        to, and requiring its credentials would fail every run at start-up.
        Guardian's credentials are required only when guardian is in EMPRESAS.
        """
        targets = cls._raw_target_set()
        empresas = cls.empresas()
        required: list[str] = []
        if COMPANY in empresas:
            required += cls.REQUIRED_VARS
        if GUARDIAN in empresas:
            if COMPANY not in empresas and not cls.GUARDIAN_API_BASE_URL:
                # Guardian's URL falls back to the shared API_BASE_URL.
                required.append("API_BASE_URL")
            required += cls.GUARDIAN_VARS
        if "postgres" in targets or cls.warehouse() == "postgres":
            required += cls.POSTGRES_VARS
        if "bigquery" in targets or cls.warehouse() == "bigquery":
            required += cls.BIGQUERY_VARS
        return required

    @classmethod
    def invoice_lookups_enabled(cls) -> bool:
        """True unless INVOICE_LOOKUPS_ENABLED is 'false'. Anything but true/false raises.

        A typo must not silently turn the step off, nor silently leave it on.
        """
        value = (cls.INVOICE_LOOKUPS_ENABLED or "").strip().lower()
        if value in ("", "true"):
            return True
        if value == "false":
            return False
        raise RuntimeError(
            f"INVOICE_LOOKUPS_ENABLED must be 'true' or 'false', got {cls.INVOICE_LOOKUPS_ENABLED!r}."
        )

    @classmethod
    def run_mode(cls) -> str:
        """'nightly' unless RUN_MODE says 'morning'. Anything else raises, so a typo never runs the wrong mode."""
        value = (cls.RUN_MODE or "").strip().lower()
        if value in ("", "nightly"):
            return "nightly"
        if value == "morning":
            return "morning"
        raise RuntimeError(f"RUN_MODE must be 'nightly' or 'morning', got {cls.RUN_MODE!r}.")

    @classmethod
    def validate(cls) -> None:
        """Raises listing every required env var that is missing or empty, or an unsupported combination."""
        empresas = cls.empresas()
        if GUARDIAN in empresas and ("postgres" in cls._raw_target_set() or cls.warehouse() == "postgres"):
            raise RuntimeError(
                f"EMPRESAS={','.join(empresas)} is supported on BigQuery only: the PostgreSQL raw layer "
                f"and warehouse have no column telling the companies apart. Got RAW_TARGETS="
                f"{cls.RAW_TARGETS!r} and DBT_TARGET={cls.DBT_TARGET!r}; use RAW_TARGETS=bigquery and DBT_TARGET=bq."
            )
        if GUARDIAN in empresas and cls.BQ_RAW_DATASET_GUARDIAN == cls.BQ_RAW_DATASET:
            raise RuntimeError(
                f"BQ_RAW_DATASET_GUARDIAN and BQ_RAW_DATASET are both {cls.BQ_RAW_DATASET!r}: Guardian's batches "
                "would land among Company's, whose codes collide with Guardian's. Give each its own dataset."
            )
        missing = [name for name in cls.required_vars() if not getattr(cls, name)]
        if missing:
            raise RuntimeError(
                f"Missing required environment variables: {', '.join(missing)}. "
                f"Check your .env file (see .env.example)."
            )

# Instância única para ser importada e utilizada nos outros módulos
config = Config()