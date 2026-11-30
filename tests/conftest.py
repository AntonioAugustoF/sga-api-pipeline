import pytest

from infra.config import config


@pytest.fixture(autouse=True)
def _no_config_instance_shadows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test reads settings through the Config class, never stale instance attributes.

    Several tests monkeypatch attributes on the `config` instance. Undoing a
    patch of an attribute that only existed on the class leaves an instance
    attribute behind, holding the class value of that moment, which then hides
    any later class-level patch. Depending on test order that silently sent a
    test to the real local PostgreSQL. Removing them before each test makes the
    suite order-independent.
    """
    for name in list(vars(config)):
        monkeypatch.delattr(config, name)
