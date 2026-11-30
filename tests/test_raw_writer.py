import re
from pathlib import Path

import pytest

from infra.raw_writer import KNOWN_ENTITIES, write_raw
from tests.empresas import COMPANY_CTX


def test_rejects_an_unknown_entity():
    """ The entity name is interpolated into the SQL, so the allowlist is a boundary."""
    with pytest.raises(ValueError, match="Unknown raw entity"):
        write_raw("regionals; drop table dim_vehicles", "/x", [{"a": 1}], empresa=COMPANY_CTX)


def test_rejects_empty_batch():
    """Zero records means a failed extraction, and must not land as a valid batch."""
    with pytest.raises(ValueError, match="empty batch"):
        write_raw("regionals", "/listar/regional/ativo", [], empresa=COMPANY_CTX)


def test_allowlist_matches_the_ddl():
    """The allowlist and the DDL are two lists of the same thing.
    
    Nothing else checks that they agree: an entity missing here is rejected at
    write time, and until the shadow writer was removed that rejection was
    swallowed: the table stayed empty while the pipeline reported success.
    """
    ddl = Path("sql/ddl/010_raw_schema.sql").read_text(encoding="utf-8")
    declared = set(re.findall(r"CREATE TABLE IF NOT EXISTS raw\.(\w+)", ddl))

    assert declared == set(KNOWN_ENTITIES)