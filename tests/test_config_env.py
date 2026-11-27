import pytest

from infra.config import _env

BOM = chr(0xFEFF)
ZERO_WIDTH_SPACE = chr(0x200B)


@pytest.mark.parametrize(
    "raw",
    [
        BOM + "https://example.test/api",
        "https://example.test/api\r\n",
        "  https://example.test/api  ",
        ZERO_WIDTH_SPACE + "https://example.test/api" + BOM,
    ],
)
def test_invisible_characters_at_the_edges_are_removed(monkeypatch, raw):
    """A BOM pasted into Secret Manager made requests reject the API URL in Cloud Run."""
    monkeypatch.setenv("SOME_URL", raw)
    assert _env("SOME_URL") == "https://example.test/api"


def test_characters_inside_the_value_are_kept(monkeypatch):
    monkeypatch.setenv("SOME_SECRET", "a b\tc")
    assert _env("SOME_SECRET") == "a b\tc"


def test_a_value_that_is_only_invisible_counts_as_unset(monkeypatch):
    monkeypatch.setenv("SOME_URL", BOM + " \r\n")
    assert _env("SOME_URL", "default") == "default"
    assert _env("SOME_URL") is None


def test_an_absent_variable_returns_the_default(monkeypatch):
    monkeypatch.delenv("SOME_URL", raising=False)
    assert _env("SOME_URL", "default") == "default"
