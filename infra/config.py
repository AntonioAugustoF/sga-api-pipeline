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
    # 5. ETAPAS OPCIONAIS
    # ====================================
    # Reconsulta individual de boletos abertos (extract_invoice_lookups). Ligada
    # por padrão. Desligada no notebook durante a execução em paralelo com a
    # nuvem, para que só um dos dois some chamadas individuais à API.
    INVOICE_LOOKUPS_ENABLED = os.getenv("INVOICE_LOOKUPS_ENABLED")

    REQUIRED_VARS: ClassVar[list[str]] = [
        "DB_NAME", "DB_USER", "DB_PASSWORD",
        "SYSTEM_USER", "SYSTEM_PASSWORD",
        "API_BASE_URL", "API_KEY",
    ]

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
        missing = [name for name in cls.REQUIRED_VARS if not getattr(cls, name)]
        if missing:
            raise RuntimeError(
                f"Missing required environment variables: {', '.join(missing)}. "
                f"Check your .env file (see .env.example)."
            )

# Instância única para ser importada e utilizada nos outros módulos
config = Config()