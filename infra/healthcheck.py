"""Dead-man's switch: tells an external monitor that the nightly run happened.

Every alert raised from inside the run depends on the run existing. The one
failure it cannot report is its own absence — a scheduler that never fired, a
container that was killed before Python started, an expired credential that
stops the job from being created. That already happened once on the notebook:
the scheduler died and nothing said so for three days.

The monitor (healthchecks.io or any service with the same protocol) expects a
ping every night and alerts by itself when one does not arrive in time:

* ``<url>/start`` when the run begins, so a run that hangs is visible as such;
* ``<url>`` when it succeeds;
* ``<url>/fail`` when it fails, with the reason in the body.

Pinging is best effort by design: it never raises and has a short timeout, so a
monitor outage cannot fail or delay the pipeline. When ``HEALTHCHECK_URL`` is
not set (local runs, tests) every call is a no-op.
"""

from typing import Literal

import requests

from infra.alerts import _redact_pii
from infra.config import _env
from infra.logger import get_logger

logger = get_logger(__name__)

HealthcheckEvent = Literal["start", "success", "fail"]

TIMEOUT_SECONDS = 10

_SUFFIX: dict[str, str] = {"start": "/start", "success": "", "fail": "/fail"}


def _base_url() -> str | None:
    """Reads the ping URL at call time, so a value set after import is honoured."""
    url = _env("HEALTHCHECK_URL") or ""
    return url.rstrip("/") or None


def ping(event: HealthcheckEvent, run_id: str | None = None, body: str | None = None) -> None:
    """Sends one ping to the monitor. Never raises.

    ``run_id`` is passed as healthchecks.io's ``rid``, which pairs a start with
    its outcome and measures the run's duration. ``body`` is redacted before it
    leaves the process: it usually carries an error message, and those can quote
    personal data.
    """
    base = _base_url()
    if base is None:
        return

    url = f"{base}{_SUFFIX[event]}"
    params = {"rid": run_id} if run_id else None
    data = _redact_pii(body).encode("utf-8") if body else None

    try:
        response = requests.post(url, params=params, data=data, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
    except Exception as e:
        # The URL embeds the check's secret token, and requests puts the URL in
        # its exception messages, so only the type and status are logged.
        status = getattr(getattr(e, "response", None), "status_code", None)
        detail = f"{type(e).__name__} (HTTP {status})" if status else type(e).__name__
        logger.error(f"Healthcheck ping '{event}' failed: {detail}")
        return

    logger.info(f"Healthcheck ping '{event}' sent.")
