import os
from typing import ClassVar

from dotenv import load_dotenv

# Carrega as variáveis do arquivo .env para o ambiente do Python
load_dotenv()

# Characters a copy-and-paste carries along without showing them. A value pasted
# from the first line of a file saved as "UTF-8 with BOM" arrived in Secret
# Manager as "\ufeffhttps://...", and requests refused the URL before the first
# call. Stripping them here protects every variable, wherever it came from.
_INVISIBLE_EDGES = "\ufeff\u200b\u200c\u200d\u2060 \t\r\n"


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
    BQ_RAW_DATASET = _env("BQ_RAW_DATASET", "raw")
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

    REQUIRED_VARS: ClassVar[list[str]] = [
        "SYSTEM_USER", "SYSTEM_PASSWORD",
        "API_BASE_URL", "API_KEY",
    ]
    POSTGRES_VARS: ClassVar[list[str]] = ["DB_NAME", "DB_USER", "DB_PASSWORD"]
    BIGQUERY_VARS: ClassVar[list[str]] = ["GCP_PROJECT"]

    @classmethod
    def warehouse(cls) -> str:
        """'bigquery' or 'postgres': where dbt builds and the fact is read."""
        return "bigquery" if cls.DBT_TARGET == "bq" else "postgres"

    @classmethod
    def required_vars(cls) -> list[str]:
        """The variables this configuration needs, which depend on where it writes.

        A Cloud Run job writing only to BigQuery has no PostgreSQL to connect
        to, and requiring its credentials would fail every run at start-up.
        """
        targets = {t.strip() for t in cls.RAW_TARGETS.split(",") if t.strip()}
        required = list(cls.REQUIRED_VARS)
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
    def validate(cls) -> None:
        """Raises RuntimeError listing every required env var that is missing or empty."""
        missing = [name for name in cls.required_vars() if not getattr(cls, name)]
        if missing:
            raise RuntimeError(
                f"Missing required environment variables: {', '.join(missing)}. "
                f"Check your .env file (see .env.example)."
            )

# Instância única para ser importada e utilizada nos outros módulos
config = Config()