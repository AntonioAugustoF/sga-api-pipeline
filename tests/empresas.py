"""Company contexts for tests. Fake credentials only; nothing here reaches a network."""

from infra.empresa import Empresa, SgaCredentials

COMPANY_CTX = Empresa(
    name="company",
    credentials=SgaCredentials(
        base_url="https://company.example.test", api_key="company-key", user="company-user", password="company-pw"
    ),
    raw_dataset="raw",
)
GUARDIAN_CTX = Empresa(
    name="guardian",
    credentials=SgaCredentials(
        base_url="https://guardian.example.test", api_key="guardian-key", user="guardian-user", password="guardian-pw"
    ),
    raw_dataset="raw_guardian",
)
