from unittest.mock import MagicMock, patch

import pytest
import requests

from scripts import check_sga_login


@pytest.fixture
def configured(monkeypatch):
    from infra.config import config

    for name in ("API_BASE_URL", "API_KEY", "SYSTEM_USER", "SYSTEM_PASSWORD"):
        monkeypatch.setattr(config, name, "x")
    monkeypatch.setattr(config, "BQ_RAW_DATASET", "raw")
    monkeypatch.setattr(check_sga_login, "_egress_ip", lambda: "203.0.113.1")


def _post_returning(status: int) -> MagicMock:
    response = MagicMock(status_code=status, text="denied")
    response.json.return_value = {"token_usuario": "secret-token"}
    if status >= 400:
        response.raise_for_status.side_effect = requests.HTTPError(response=response)
    return MagicMock(return_value=response)


def test_sends_exactly_one_request_even_when_refused(configured):
    post = _post_returning(403)
    with patch("infra.authenticator.requests.post", post):
        assert check_sga_login.main([]) == 1
    assert post.call_count == 1, "the retry decorator must be bypassed"


def test_success_does_not_log_the_token(configured, caplog):
    with patch("infra.authenticator.requests.post", _post_returning(200)):
        assert check_sga_login.main([]) == 0
    assert "secret-token" not in caplog.text


def test_missing_configuration_makes_no_request(monkeypatch):
    from infra.config import config

    monkeypatch.setattr(config, "API_KEY", None)
    post = MagicMock()
    with patch("infra.authenticator.requests.post", post):
        assert check_sga_login.main([]) == 2
    post.assert_not_called()


def test_guardian_without_its_own_credentials_makes_no_request(configured, monkeypatch):
    """Company's credentials, which are configured, must not be used for Guardian."""
    from infra.config import config

    for name in ("GUARDIAN_API_KEY", "GUARDIAN_SYSTEM_USER", "GUARDIAN_SYSTEM_PASSWORD"):
        monkeypatch.setattr(config, name, None)
    post = MagicMock()
    with patch("infra.authenticator.requests.post", post):
        assert check_sga_login.main(["guardian"]) == 2
    post.assert_not_called()


def test_an_unknown_empresa_makes_no_request(configured):
    post = MagicMock()
    with patch("infra.authenticator.requests.post", post):
        assert check_sga_login.main(["acme"]) == 2
    post.assert_not_called()
