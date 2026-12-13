"""Install a published release's Engine DB schema with the ledger that release recorded."""

from pathlib import Path

from etl_craft.engine.migrations import BASELINE, LEGACY_BASELINE_CHECKSUM
from etl_craft.engine.queries import run_script, statement

SCHEMAS = Path(__file__).parent / "schemas"
RELEASES = sorted(path.name for path in SCHEMAS.iterdir() if path.is_dir())


def install(db, release):
    """Apply ``release``'s schema as its ``init-db`` did; 0.9.0a1 to a4 recorded only the label."""
    kind = "postgres" if db.engine.dialect.name == "postgresql" else "sqlite"
    with db.engine.begin() as conn:
        run_script(
            conn, db.dialect.split_statements((SCHEMAS / release / f"{kind}.sql").read_text())
        )
        db.dialect.refresh_metadata_triggers(conn)
        conn.execute(
            statement(conn, "record_migration"),
            {"source": "ENGINE", "version": BASELINE, "checksum": LEGACY_BASELINE_CHECKSUM},
        )
