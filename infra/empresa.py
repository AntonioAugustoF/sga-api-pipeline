"""The company whose SGA system a step reads, and everything that differs per company.

The pipeline extracts more than one SGA system (EMPRESAS). Each has its own
credentials, its own codes (vehicle 1234 in one is unrelated to 1234 in the
other) and its own raw dataset. An extraction receives one ``Empresa`` and uses
nothing else: no module-level switch is flipped between companies, so a step
cannot authenticate with one company's credentials and land in the other's
dataset because some global was left behind.
"""

from dataclasses import dataclass, field

from infra.config import COMPANY, GUARDIAN, config


@dataclass(frozen=True)
class SgaCredentials:
    """Everything needed to authenticate against one SGA system.

    The secrets are kept out of ``repr`` so a logged or alerted object never
    prints them.
    """

    base_url: str
    api_key: str = field(repr=False)
    user: str = field(repr=False)
    password: str = field(repr=False)


@dataclass(frozen=True)
class Empresa:
    """One company the run extracts: its name, its SGA credentials, its raw dataset."""

    name: str
    credentials: SgaCredentials
    raw_dataset: str


# Company -> (base url, api key, user, password, raw dataset) attribute names on Config.
_SOURCES: dict[str, tuple[str, str, str, str, str]] = {
    COMPANY: ("API_BASE_URL", "API_KEY", "SYSTEM_USER", "SYSTEM_PASSWORD", "BQ_RAW_DATASET"),
    GUARDIAN: (
        "GUARDIAN_API_BASE_URL",
        "GUARDIAN_API_KEY",
        "GUARDIAN_SYSTEM_USER",
        "GUARDIAN_SYSTEM_PASSWORD",
        "BQ_RAW_DATASET_GUARDIAN",
    ),
}


def load_empresa(name: str) -> Empresa:
    """Builds one company's context from the configuration. Raises when anything is missing.

    Guardian's base URL falls back to API_BASE_URL (the same Hinova host); its
    key, user and password never fall back to the other company's.
    """
    if name not in _SOURCES:
        raise ValueError(f"Unknown empresa {name!r}. Known: {sorted(_SOURCES)}")

    base_url_var, key_var, user_var, password_var, dataset_var = _SOURCES[name]
    base_url = getattr(config, base_url_var) or (config.API_BASE_URL if name == GUARDIAN else None)
    values = {
        base_url_var if name == COMPANY else f"{base_url_var} (or API_BASE_URL)": base_url,
        key_var: getattr(config, key_var),
        user_var: getattr(config, user_var),
        password_var: getattr(config, password_var),
        dataset_var: getattr(config, dataset_var),
    }
    missing = [var for var, value in values.items() if not value]
    if missing:
        raise RuntimeError(f"Empresa {name!r} is missing required environment variables: {', '.join(missing)}.")

    return Empresa(
        name=name,
        credentials=SgaCredentials(
            base_url=base_url,
            api_key=getattr(config, key_var),
            user=getattr(config, user_var),
            password=getattr(config, password_var),
        ),
        raw_dataset=getattr(config, dataset_var),
    )


def configured_empresas() -> list[Empresa]:
    """Every company in EMPRESAS, in the order given there."""
    return [load_empresa(name) for name in config.empresas()]
