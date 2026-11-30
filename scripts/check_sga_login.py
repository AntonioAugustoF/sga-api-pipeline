"""Authenticates against the SGA API once and exits — nothing is extracted or written.

Run inside the Cloud Run job image before anything else is migrated, to learn
whether the source accepts requests from Google's egress addresses:

    python -m scripts.check_sga_login            # Company
    python -m scripts.check_sga_login guardian   # Guardian's credentials

Exactly one request reaches the SGA API: the retry decorator on
authenticate_user is bypassed on purpose, because five quick attempts from an
unknown address are what gets an address blocked. The token is never logged.

Exit codes: 0 authenticated; 1 refused or unreachable; 2 missing configuration.
"""

import sys

import requests

from infra.alerts import _redact_pii
from infra.authenticator import authenticate_user
from infra.config import COMPANY, KNOWN_EMPRESAS
from infra.empresa import load_empresa
from infra.logger import get_logger

logger = get_logger(__name__)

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


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    name = args[0].strip().lower() if args else COMPANY
    if name not in KNOWN_EMPRESAS or len(args) > 1:
        logger.error(f"Usage: python -m scripts.check_sga_login [{'|'.join(KNOWN_EMPRESAS)}]")
        return 2
    try:
        empresa = load_empresa(name)
    except RuntimeError as e:
        logger.error(str(e))
        return 2

    logger.info(f"Empresa: {empresa.name} | Egress IP: {_egress_ip()}")

    try:
        authenticate_user.__wrapped__(empresa.credentials)
    except requests.HTTPError as e:
        response = e.response
        status = response.status_code if response is not None else "?"
        body = _redact_pii(response.text[:300]) if response is not None else ""
        logger.error(f"SGA refused the login: HTTP {status}. Body: {body}")
        return 1
    except Exception as e:
        logger.error(f"SGA login failed before a response: {type(e).__name__}: {e}")
        return 1

    logger.info(f"SGA accepted {empresa.name}'s login from this environment.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
