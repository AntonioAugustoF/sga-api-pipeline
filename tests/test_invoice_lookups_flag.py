import pytest

from infra.config import Config


@pytest.mark.parametrize("value", [None, "", "true", "TRUE", " true "])
def test_lookups_run_unless_explicitly_disabled(monkeypatch, value):
    monkeypatch.setattr(Config, "INVOICE_LOOKUPS_ENABLED", value)
    assert Config.invoice_lookups_enabled() is True


@pytest.mark.parametrize("value", ["false", "False", " false\n"])
def test_false_disables_lookups(monkeypatch, value):
    monkeypatch.setattr(Config, "INVOICE_LOOKUPS_ENABLED", value)
    assert Config.invoice_lookups_enabled() is False


@pytest.mark.parametrize("value", ["0", "no", "fasle", "off"])
def test_anything_else_is_refused_rather_than_guessed(monkeypatch, value):
    monkeypatch.setattr(Config, "INVOICE_LOOKUPS_ENABLED", value)
    with pytest.raises(RuntimeError, match="INVOICE_LOOKUPS_ENABLED"):
        Config.invoice_lookups_enabled()
