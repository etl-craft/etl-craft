"""The SQLite metadata rebuild binds its fixed table and index inventory in one statement."""

import re
from importlib.resources import files

import pytest

pytestmark = pytest.mark.unit


def test_the_whole_schema_fits_sqlites_smallest_bind_limit():
    # A rebuild can name at most every table and every index and trigger the package defines;
    # SQLite's smallest SQLITE_MAX_VARIABLE_NUMBER is 999.
    schema = (files("etl_craft.dialects.engine.sqlite") / "schema.sql").read_text()
    tables = re.findall(r"^CREATE TABLE (\w+)", schema, re.MULTILINE)
    objects = re.findall(r"CREATE (?:UNIQUE )?(?:INDEX|TRIGGER) (\w+)", schema)
    assert tables and objects
    assert len(tables) + len(objects) < 999, (len(tables), len(objects))
