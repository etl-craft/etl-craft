"""release-prepare records a version's Engine DB fixture from what its ``init-db`` stores."""

from __future__ import annotations

import hashlib
import json
import shutil

import pytest

from fixtures import services
from fixtures.scripts import load

pytestmark = pytest.mark.engine_postgres

schema_fixture = load("schema_fixture")


def test_release_prepare_records_the_ledger_init_db_stores_and_the_gate_accepts_it(
    tmp_path, monkeypatch
):
    postgres = services.require("postgres")
    monkeypatch.setenv("ETL_CRAFT_TEST_POSTGRES", postgres.address)
    repo = tmp_path
    for dialect in schema_fixture.DIALECTS:
        packaged = schema_fixture.packaged_schema(repo, dialect)
        packaged.parent.mkdir(parents=True)
        shutil.copyfile(schema_fixture.packaged_schema(services.REPO_ROOT, dialect), packaged)

    assert schema_fixture.check("9.9.9a1", repo)
    schema_fixture.write("9.9.9a1", repo)

    assert schema_fixture.check("9.9.9a1", repo) == []
    for dialect in schema_fixture.DIALECTS:
        rows = json.loads(
            (repo / f"tests/fixtures/schemas/9.9.9a1/{dialect}-ledger.json").read_text()
        )
        migrations = sorted(
            path.name
            for path in (
                services.REPO_ROOT / f"src/etl_craft/dialects/engine/{dialect}/migrations"
            ).glob("*.sql")
        )
        assert {row["version"] for row in rows} == {"baseline-0.9.0", *migrations}
        schema = schema_fixture.packaged_schema(repo, dialect).read_bytes()
        assert {row["checksum"] for row in rows if row["version"] == "baseline-0.9.0"} == {
            hashlib.sha256(schema).hexdigest()
        }
    schema_fixture.write("9.9.9a1", repo)
    assert schema_fixture.check("9.9.9a1", repo) == []
    packaged = schema_fixture.packaged_schema(repo, "sqlite")
    packaged.write_text(packaged.read_text() + "\n-- changed after the fixture\n")
    with pytest.raises(ValueError, match="differs from the packaged schema; a released fixture"):
        schema_fixture.write("9.9.9a1", repo)
