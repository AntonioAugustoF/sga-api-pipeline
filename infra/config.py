import os
from typing import ClassVar

from dotenv import load_dotenv

# Carrega as variáveis do arquivo .env para o ambiente do Python
load_dotenv()

class Config:
    """Gerenciador de configurações e variáveis de ambiente do pipeline."""

    # ====================================
    # 1. ACESSO AO BANCO DE DADOS (DB)
    # ====================================
    DB_HOST = os.getenv("DB_HOST", "localhost")
    DB_PORT = os.getenv("DB_PORT", "5432")
    DB_NAME = os.getenv("DB_NAME")
    DB_USER = os.getenv("DB_USER")
    DB_PASSWORD = os.getenv("DB_PASSWORD")

    # ====================================
    # 2. ACESSO AO SISTEMA ORIGEM
    # ====================================
    SYSTEM_USER = os.getenv("SYSTEM_USER")
    SYSTEM_PASSWORD = os.getenv("SYSTEM_PASSWORD")

    # ====================================
    # 3. ACESSO À API
    # ====================================
    API_BASE_URL = os.getenv("API_BASE_URL")
    API_KEY = os.getenv("API_KEY")

    # ====================================
    # 4. ALERTAS (opcional)
    # ====================================
    DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL")
    # Id do usuário mencionado nas falhas, para o alerta gerar push no celular
    # independente da configuração de notificação do canal. Fora do código: é um
    # identificador de conta pessoal e este repositório é público.
    DISCORD_ALERT_USER_ID = os.getenv("DISCORD_ALERT_USER_ID")

    # ====================================
    # 5. CAMADA RAW: DESTINOS E BIGQUERY (opcional)
    # ====================================
    # Lista separada por vírgula dos destinos de write_raw: "postgres", "bigquery".
    # Com mais de um, cada lote é gravado em todos e qualquer falha derruba a chamada.
    # Vazio conta como ausente (o .env.example traz as chaves sem valor).
    RAW_TARGETS = os.getenv("RAW_TARGETS") or "postgres"
    GCP_PROJECT = os.getenv("GCP_PROJECT")
    BQ_RAW_DATASET = os.getenv("BQ_RAW_DATASET") or "raw"
    BQ_LOCATION = os.getenv("BQ_LOCATION") or "southamerica-east1"

    # O warehouse que o dbt constrói: "dev" é o PostgreSQL, "bq" o BigQuery.
    # Também decide onde a reconciliação de boletos consulta a fact.
    DBT_TARGET = os.getenv("DBT_TARGET") or "dev"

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