import re
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from infra.config import config
from infra.logger import get_logger

logger = get_logger(__name__)

LOCAL_TZ = ZoneInfo("America/Sao_Paulo")

# Discord caps a webhook message at 2000 characters and rejects the whole
# request above it, so a long traceback would lose the entire alert.
MAX_REASON_LENGTH = 1200

# Personal data that can ride along in a database error. A unique-violation
# raised by psycopg2 quotes the offending value verbatim — e.g.
# "DETAIL: Key (cpf_associado)=(12345678901) already exists" — which would
# otherwise publish a real CPF to the Discord channel.
#
# Order matters: the longer identifiers go first so a CNPJ is not half-masked
# as a phone. An 11- or 14-digit code that is not a document (a nosso_numero,
# say) is masked too; over-masking a diagnostic costs less than leaking a CPF.
_PII_PATTERNS = (
    (re.compile(r"\b[\w.%+-]+@[\w.-]+\.[A-Za-z]{2,}\b"), "[EMAIL]"),
    (re.compile(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b"), "[CNPJ]"),
    # 123.456.789-01, 123 456 789 01, 123456789-01, 12345678901
    (re.compile(r"\b\d{3}[.\s]?\d{3}[.\s]?\d{3}[-\s]?\d{2}\b"), "[CPF]"),
    # (11) 98765-4321, 11 98765 4321, (11) 987654321, 1132654321, +55 11 987654321
    (re.compile(r"(?:\+?\b55\s?)?\(?\b\d{2}\)?\s?9?\d{4}[-\s]?\d{4}\b"), "[TELEFONE]"),
    # Vehicle plates, old (ABC-1234) and Mercosul (ABC1D23), and 17-char chassis.
    (re.compile(r"\b[A-Z]{3}-?\d[A-Z0-9]\d{2}\b"), "[PLACA]"),
    (re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b"), "[CHASSI]"),
)


def _mention_prefix() -> str:
    """Returns the mention line, or empty when no alert user is configured."""
    user_id = config.DISCORD_ALERT_USER_ID
    return f"<@{user_id}>\n" if user_id else ""


def _redact_pii(message: str) -> str:
    """Masks personal data and truncates, before any message reaches Discord."""
    for pattern, placeholder in _PII_PATTERNS:
        message = pattern.sub(placeholder, message)
    if len(message) > MAX_REASON_LENGTH:
        message = message[:MAX_REASON_LENGTH] + " […truncado]"
    return message


def _format_local(ts: datetime | str | None) -> tuple[str, str]:
    """Converts a UTC timestamp to local time, returning (date, time) strings."""
    if ts is None:
        return "-", "-"
    if not isinstance(ts, datetime):
        ts = datetime.fromisoformat(str(ts))
    local = ts.astimezone(LOCAL_TZ)
    return local.strftime("%d/%m/%Y"), local.strftime("%H:%M:%S")


def _send_to_discord(content: str, description: str) -> None:
    """Posts content to the configured Discord webhook.

    Reads the webhook URL from config; if it is not set the alert is skipped
    silently so local/dev runs don't fail. Any error while sending is logged
    but never propagated — alerting must not break the pipeline itself.
    """
    webhook_url = config.DISCORD_WEBHOOK_URL
    if not webhook_url:
        logger.warning(f"DISCORD_WEBHOOK_URL not set; skipping {description}.")
        return

    user_id = config.DISCORD_ALERT_USER_ID
    payload = {
        "content": content,
        "allowed_mentions": {"users": [user_id] if user_id else []},
    }

    try:
        response = requests.post(webhook_url, json=payload, timeout=30)
        response.raise_for_status()
        logger.info(f"{description.capitalize()} sent to Discord.")
    except Exception as e:
        logger.error(f"Could not send {description} to Discord: {e}")


def send_failure_alert(reason: str, run_name: str, failed_at: datetime | None = None) -> None:
    """Posts a formatted failure message to Discord.

    Called once per run, by the runner, with the final outcome only: an attempt
    that a retry later recovers must not page anyone. The reason is redacted
    before it leaves the process, because database and API errors can quote
    personal data verbatim.
    """
    data, hora = _format_local(failed_at or datetime.now(LOCAL_TZ))
    message = _redact_pii(reason or "Sem detalhes.")

    content = (
        f"{_mention_prefix()}"
        "**❌ O pipeline diário falhou**\n\n"
        f"**Execução:** {run_name}\n"
        f"**Data:** {data}\n"
        f"**Hora:** {hora}\n"
        f"**Motivo:** {message}"
    )

    _send_to_discord(content, "failure alert")


def send_status_coverage_alert(
    table_name: str,
    added: dict[str, str],
    removed: dict[str, str],
) -> None:
    """Warns that the set of statuses returned by the source has changed.

    The status lists are filtered by the API user's permissions, so a code can be
    absent for months without any error — entities in that status are silently
    never extracted. Both directions matter: a new code means coverage just
    widened and needs validating, while a disappeared code means entities in it
    stopped being extracted and will quietly go stale in the dimensions.
    """
    if not added and not removed:
        return

    sections = []
    if added:
        listed = "\n".join(f"- `{code}` — {desc}" for code, desc in sorted(added.items()))
        sections.append(f"**Códigos novos:**\n{listed}")
    if removed:
        listed = "\n".join(f"- `{code}` — {desc}" for code, desc in sorted(removed.items()))
        sections.append(f"**Códigos que sumiram da origem:**\n{listed}")

    body = "\n\n".join(sections)
    content = (
        f"{_mention_prefix()}"
        "**⚠️ A lista de situações da origem mudou**\n\n"
        f"**Tabela:** {table_name}\n"
        f"{body}\n\n"
        "A cobertura da extração mudou. Como essa lista é filtrada por permissão "
        "do usuário da API, verifique se alguma entidade deixou de ser extraída."
    )

    _send_to_discord(content, "status coverage alert")


def send_staleness_alert(stale_tables: dict[str, float | None], max_age_hours: float) -> None:
    """Warns that the warehouse has not been written within the expected window.
    
    Unlike send_failure_alert, this does not depend on a flow having run — it is
    the only alert that fires when the pipeline does not execute at all.
    """
    if not stale_tables:
        return

    listed = "\n".join(
        f"- `{table}` — " + ("nunca escrita" if age is None else f"{age:.1f}h sem atualização")
        for table, age in sorted(stale_tables.items())
    )
    content = (
        f"{_mention_prefix()}"
        "**🕒 O data warehouse está desatualizado**\n\n"
        f"{listed}\n\n"
        f"Limite esperado: {max_age_hours:.0f}h desde a última escrita.\n"
        "O pipeline pode não ter sido executado. Verifique se o Cloud Scheduler "
        "disparou o job e o histórico de execuções do Cloud Run Job."
    )

    _send_to_discord(content, "staleness alert")


def send_backup_failure_alert(reason: str) -> None:
    """Warns that the weekly warehouse backup failed or could not be verified."""
    content = (
        f"{_mention_prefix()}"
        "**💾 O backup semanal do data warehouse falhou**\n\n"
        f"**Motivo:** {_redact_pii(reason)}\n\n"
        "O histórico do analytics não pode ser reconstruído pela API. "
        "Rode `python -m scripts.backup_warehouse` manualmente depois de corrigir."
    )

    _send_to_discord(content, "backup failure alert")
