from unittest.mock import MagicMock, patch

import pytest
import requests

from infra import healthcheck

URL = "https://hc.example.test/ping/abc"


@pytest.fixture
def post():
    with patch.object(healthcheck.requests, "post") as mocked:
        mocked.return_value = MagicMock(status_code=200)
        yield mocked


@pytest.mark.parametrize(
    ("event", "expected_url"),
    [("start", f"{URL}/start"), ("success", URL), ("fail", f"{URL}/fail")],
)
def test_each_event_pings_its_endpoint(monkeypatch, post, event, expected_url):
    monkeypatch.setenv("HEALTHCHECK_URL", URL + "/")

    healthcheck.ping(event, run_id="run-1")

    assert post.call_args.args[0] == expected_url
    assert post.call_args.kwargs["params"] == {"rid": "run-1"}
    assert post.call_args.kwargs["timeout"] <= 10


def test_is_a_no_op_when_unset(monkeypatch, post):
    monkeypatch.delenv("HEALTHCHECK_URL", raising=False)

    healthcheck.ping("start")

    post.assert_not_called()


@pytest.mark.parametrize(
    "error",
    [requests.ConnectionError("down"), requests.Timeout("slow"), requests.HTTPError("500")],
)
def test_never_raises(monkeypatch, post, error):
    monkeypatch.setenv("HEALTHCHECK_URL", URL)
    post.side_effect = error

    healthcheck.ping("fail", body="boom")  # must not raise


def test_body_is_redacted_before_it_leaves(monkeypatch, post):
    monkeypatch.setenv("HEALTHCHECK_URL", URL)

    healthcheck.ping("fail", body="Key (cpf_associado)=(12345678901) already exists")

    sent = post.call_args.kwargs["data"].decode("utf-8")
    assert "12345678901" not in sent
    assert "[CPF]" in sent


def test_the_url_is_not_logged_on_failure(monkeypatch, post, caplog):
    monkeypatch.setenv("HEALTHCHECK_URL", URL)
    post.side_effect = requests.ConnectionError(f"Max retries exceeded with url: {URL}")

    healthcheck.ping("start")

    assert "abc" not in caplog.text
