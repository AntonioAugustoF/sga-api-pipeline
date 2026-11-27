"""Authenticates against the SGA API once and exits — nothing is extracted or written.

Run inside the Cloud Run job image before anything else is migrated, to learn
whether the source accepts requests from Google's egress addresses:

    python -m scripts.check_sga_login

Exactly one request reaches the SGA API: the retry decorator on
authenticate_user is bypassed on purpose, because five quick attempts from an
unknown address are what gets an address blocked. The token is never logged.

Exit codes: 0 authenticated; 1 refused or unreachable; 2 missing configuration.
"""

import sys

import requests

from infra.alerts import _redact_pii
from infra.authenticator import authenticate_user
from infra.config import config
from infra.logger import get_logger

logger = get_logger(__name__)

REQUIRED = ("API_BASE_URL", "API_KEY", "SYSTEM_USER", "SYSTEM_PASSWORD")

# Best effort, for the record only: which public address the request left from.
# Cloud Run's egress address is not fixed unless the job goes out through a
# Cloud NAT with a reserved IP, which is what an allow-list on the source needs.
EGRESS_ECHO_URL = "https://api.ipify.org"


def _egress_ip() -> str:
    try:
        response = requests.get(EGRESS_ECHO_URL, timeout=5)
        response.raise_for_status()
        return response.text.strip()
    except Exception as e:
        return f"unknown ({type(e).__name__})"


def main() -> int:
    missing = [name for name in REQUIRED if not getattr(config, name)]
    if missing:
        logger.error(f"Missing required environment variables: {', '.join(missing)}")
        return 2

    logger.info(f"Egress IP: {_egress_ip()}")

    try:
        authenticate_user.__wrapped__()
    except requests.HTTPError as e:
        response = e.response
        status = response.status_code if response is not None else "?"
        body = _redact_pii(response.text[:300]) if response is not None else ""
        logger.error(f"SGA refused the login: HTTP {status}. Body: {body}")
        return 1
    except Exception as e:
        logger.error(f"SGA login failed before a response: {type(e).__name__}: {e}")
        return 1

    logger.info("SGA accepted the login from this environment.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
