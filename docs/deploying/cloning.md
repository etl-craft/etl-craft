# Cloning the Engine DB into the warehouse

Cloning copies the Engine DB tables into the warehouse on the controller's independent
maintenance schedule, so a team can query configuration and run history alongside its data.
`Cloning.Every_minutes` defaults to 15. Run `etl-craft clone` for an explicit refresh. A pipeline
does not wait for cloning, so mirrored audit tables are reporting data, not admission gates.

```yaml
Cloning:
  prod:
    Enabled: true
    Scope: ALL        # CFG | AUD | ALL | NONE
  Every_minutes: 15
```

| `Scope` | Copies |
|---|---|
| `CFG` | the `CFG_` tables: pipelines, tasks, dependencies, parameters, business rules |
| `AUD` | the `AUD_` tables: run logs, business-rule results, offsets, trackers, lineage, documentation versions |
| `ALL` | both |
| `NONE` | nothing; the same as `Enabled: false`, so a profile can turn cloning off without deleting it |

## Where the copies go

Each table is copied to the Warehouse profile's `Schema`, under its own name, such as
`analytics.etl_craft.CFG_PIPELINES`. The schema must already exist: etl-craft never creates
warehouse schemas, and `doctor` and every run's connection test check it. On Snowflake with
Iceberg tables, set the Cloning section's `External_volume` and `Base_location` too; on Databricks,
`Base_location` makes the copies external tables under that path.

Cloning refuses a warehouse schema that is the Engine DB's own, in the same PostgreSQL
database: it would empty the tables it copies. `doctor` reports that as a failed `Cloning` check.

## How a table is copied

- A copy that does not exist is created, with the Engine DB table's columns in portable types:
  whole numbers `BIGINT`, other numbers `DECIMAL(38, 10)`, timestamps the warehouse's timestamp
  with time zone, and everything else text. JSON, such as `PIPELINE_PARAMETERS`, is copied as its
  text.
- Every clone replaces every row, one transaction per table where the warehouse has them.
- A copy is never dropped, so views built on it keep working. When an upgrade adds a column to
  an Engine DB table, the column is added to its copy (`ALTER TABLE ... ADD COLUMN`); a column the
  copy has that the Engine DB table no longer does stays, `NULL` in every row. Cloning writes
  nothing else: only these copies, only in that schema.
- Two runs that end together never clone at once: the second waits, then copies the newer state.
  On a DuckDB warehouse, cloning waits for any task writing to it.

## Storage on Iceberg warehouses

!!! tip "Prefer not to clone the Engine DB into an Iceberg warehouse"
    Cloning writes each table's changed rows as they arrive, and on Iceberg every write is a
    commit with its own small data file. Audit tables change all day, so their copies fragment
    quickly: on Trino one copy held 8,250 files for 457,465 rows, a 7,247-row refresh took
    45 minutes, and nightly compaction could not finish. Query the Engine DB directly (a read-only
    PostgreSQL user, or a federated catalog) instead. If reports need the copies in the warehouse,
    clone once a day (`Every_minutes: 1440`, or `etl-craft clone` from a scheduled job) and compact
    the copies after each clone.

!!! warning "Expire the snapshots of Iceberg copies"
    Every clone commit adds a snapshot, and Iceberg writes a new metadata file listing every
    snapshot the table still keeps. Without expiry, a copy refreshed every few minutes keeps
    thousands of snapshots and its metadata grows with the square of their number: one copy
    reached 66 GB of metadata files in a day while its rows used 39 MB, and the Iceberg catalog
    ran out of memory reading it.

    - On Trino, etl-craft creates each copy keeping only its ten newest metadata files
      (`delete_after_commit_enabled`, `max_previous_versions = 10`).
    - List every copy in `tables.csv` with `SNAPSHOT_RETENTION_DAYS` and
      `ORPHAN_RETENTION_DAYS` (seven days is the shortest Trino allows by default), so the
      daily retention job expires old snapshots and deletes their files.
    - Choose `Every_minutes` from how fresh the reports must be, not lower.

    The same holds for any Iceberg table a pipeline writes many times a day.

## When cloning fails

Cloning runs independently of pipeline execution, so a failure does not change a run's status. It is logged
at `ERROR` with the table and the database's message. To run it by hand and see the error:

```text
$ etl-craft clone
CFG_PIPELINES	analytics.etl_craft.CFG_PIPELINES	12	created
CFG_TASKS	analytics.etl_craft.CFG_TASKS	87
...
```

Each line is the Engine DB table, its copy, the rows copied, and `created` when the copy was
created, or `added` and the columns added to it. A failure exits with status `17` (`CloningError`), naming the table.

Account mirrors contain safe metadata only: `CFG_ACCOUNTS.PASSWORD_HASH` is never copied.
Account history also excludes that field. API credential hashes remain excluded together
with `CFG_API_TOKENS` itself.
