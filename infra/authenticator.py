import requests

from infra.empresa import SgaCredentials
from infra.logger import get_logger
from infra.retry import with_retry

logger = get_logger(__name__)


@with_retry()
def authenticate_user(credentials: SgaCredentials) -> str:
    """Logs in to one SGA system and returns its user token.

    The credentials are passed in rather than read from global configuration,
    so the token always comes from the system whose credentials the caller holds.
    """
    url = f"{credentials.base_url}/usuario/autenticar"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {credentials.api_key}"
    }
    payload = {
        "usuario": credentials.user,
        "senha": credentials.password
    }

    response = requests.post(url, headers=headers, json=payload, timeout=30)
    response.raise_for_status()

    logger.info(f"Authentication successful. Status code: {response.status_code}")

    return response.json()["token_usuario"]
