"""Install a published release's Engine DB as that release's ``init-db`` left it.

``schemas/<version>/<dialect>.sql`` is the release's packaged schema, byte for byte, and
``schemas/<version>/<dialect>-ledger.json`` holds the ``SCHEMA_MIGRATIONS`` rows the published
wheel's ``init-db`` stored in a fresh database. The loader replays both; it writes no ledger row
of its own.
"""

import json
from pathlib import Path

from sqlalchemy import text

from etl_craft.engine.queries import run_script

SCHEMAS = Path(__file__).parent / "schemas"
RELEASES = sorted(path.name for path in SCHEMAS.iterdir() if path.is_dir())


def kind(db):
    return "postgres" if db.engine.dialect.name == "postgresql" else "sqlite"


def ledger(release, dialect):
    """The ledger rows ``release`` stored, as dumped from its published wheel."""
    return json.loads((SCHEMAS / release / f"{dialect}-ledger.json").read_text())


def install(db, release):
    """Apply ``release``'s schema and replay the ledger its ``init-db`` wrote."""
    dialect = kind(db)
    with db.engine.begin() as conn:
        run_script(
            conn, db.dialect.split_statements((SCHEMAS / release / f"{dialect}.sql").read_text())
        )
        db.dialect.refresh_metadata_triggers(conn)
        for row in ledger(release, dialect):
            conn.execute(
                text(
                    "INSERT INTO SCHEMA_MIGRATIONS (SOURCE, VERSION, CHECKSUM, APPLIED_AT, "
                    "PROJECT_ID) VALUES (:source, :version, :checksum, :applied_at, :project_id)"
                ),
                row,
            )
