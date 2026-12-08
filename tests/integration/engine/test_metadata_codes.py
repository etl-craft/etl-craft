"""Metadata code checks on fresh schemas and generated commands."""

import pytest
from sqlalchemy.exc import DataError, IntegrityError

from fixtures.metadata import add_pipeline, add_task


@pytest.mark.parametrize(
    "code",
    ["__init__", "__finalize__", "load $(touch x); echo", "1load", "a" * 129, "task-name", "P\n"],
)
@pytest.mark.parametrize("object", ["pipeline", "task"])
def test_database_refuses_invalid_metadata_codes(engine_db, code, object):
    with engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
    with pytest.raises(IntegrityError), engine_db.engine.begin() as conn:
        if object == "pipeline":
            add_pipeline(conn, code)
        else:
            add_task(conn, pipeline, code)


def test_database_refuses_embedded_nul_codes(engine_db):
    with engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
    error = DataError if engine_db.engine.dialect.name == "postgresql" else IntegrityError
    with pytest.raises(error), engine_db.engine.begin() as conn:
        add_task(conn, pipeline, "P\x00hidden")
