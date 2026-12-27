# Cloning the Engine DB into the warehouse

Cloning copies the Engine DB tables into the warehouse on the controller's independent
maintenance schedule, so a team can query configuration and run history alongside its data.
`Cloning.Every_minutes` defaults to 15. Run `etl-craft clone` for an explicit refresh. A pipeline
does not wait for cloning, so mirrored audit tables are reporting data, not admission gates.

```yaml
Cloning:
  prod:
    Enabled: true
    Scope: ALL        # CFG | AUD | ALL | NONE, or a list of tables
  Every_minutes: 15
```

| `Scope` | Copies |
|---|---|
| `CFG` | the `CFG_` tables: pipelines, tasks, dependencies, parameters, business rules |
| `AUD` | the `AUD_` tables: run logs, business-rule results, offsets, trackers, lineage, documentation versions |
| `ALL` | both |
| `[AUD_PIPELINES_RUN_LOG, AUD_TASK_RUN_LOG]` | only the tables you name, from either group |
| `NONE` | nothing; the same as `Enabled: false`, so a profile can turn cloning off without deleting it |

Name the tables your reports read rather than copying a whole group: `AUD` alone is about 70 tables,
and copies such as `AUD_ATTEMPT_LOG_CHUNKS` grow with every task and are rarely queried.
A name that cloning does not copy is refused, and `doctor` reports it.

## Let the platform share the tables when it can

If your platform can share the Engine DB's audit tables itself, use that instead of cloning.
etl-craft then writes nothing extra, and reports see newer rows.

| Engine DB | Use | Audit tables in the warehouse |
|---|---|---|
| Databricks Lakebase | [a Unity Catalog registration](#databricks-lakebase) | read live, no copy |
| Snowflake Postgres | [data mirroring](#snowflake-postgres) | a copy that Snowflake keeps up to date |
| Any other PostgreSQL | a read-only user, or a federated catalog if your warehouse has one | read live, no copy |

Turn cloning on when none of these suits you, for example on a burstable Snowflake Postgres
instance, which cannot be mirrored.

### Databricks Lakebase

[Register the database in Unity Catalog](https://docs.databricks.com/aws/en/oltp/projects/register-uc).
It becomes a read-only catalog that a serverless SQL warehouse reads live, so one query can join it
with your own tables:

```sql
SELECT r.run_key, count(*) AS order_count
FROM sales.dm.orders AS o
JOIN etl_craft.etl_craft.aud_pipelines_run_log AS r
    ON r.pipeline_run_id = o.pipeline_run_id
GROUP BY r.run_key
```

The catalog shows every Engine DB table, including the password and token hashes in `CFG_ACCOUNTS`
and `CFG_API_TOKENS`. Grant `SELECT` on the tables your reports read, never on the whole catalog.
With `Managed_provider: DATABRICKS`, `Cloning.Enabled: true` is refused.

### Snowflake Postgres

Snowflake cannot query ordinary Postgres tables. Its
[data mirroring](https://docs.snowflake.com/en/user-guide/snowflake-postgres/postgres-data-mirroring)
copies their changes into a Snowflake database instead. It needs a `STANDARD` or `HIGHMEM` instance,
owned by the role that creates the mirror:

```sql
-- Once, as ACCOUNTADMIN.
GRANT APPLICATION ROLE snowflake.postgres_mirror_admin TO ROLE etl_admin;

-- As etl_admin.
GRANT USAGE ON POSTGRES INSTANCE etl_craft TO APPLICATION snowflake;
CALL snowflake.postgres.create_mirror(
    mirror_name       => 'etl_craft_audit',
    postgres_instance => 'ETL_CRAFT',
    postgres_database => 'etl_craft',
    target_database   => 'ETL_CRAFT_AUDIT',
    postgres_tables   => [
        'etl_craft.aud_pipelines_run_log',
        'etl_craft.aud_task_run_log',
        'etl_craft.aud_task_attempts',
        'etl_craft.aud_business_rules_run_log',
        'etl_craft.aud_business_rules_results',
        'etl_craft.aud_cfg_pipelines_history',
        'etl_craft.aud_cfg_tasks_history',
        'etl_craft.aud_event_keys',
        'etl_craft.aud_uploads'
    ],
    postgres_schemas  => NULL,
    refresh_interval  => '1 hour'
);
```

Reports read `ETL_CRAFT_AUDIT.ETL_CRAFT.AUD_TASK_RUN_LOG`, which follows the refresh interval, or
`AUD_TASK_RUN_LOG$live`, which is about 30 seconds behind. The role that created the mirror gives
others access: `GRANT DATABASE ROLE etl_craft_audit.etl_craft_audit_admin TO ROLE analysts;`.

!!! warning "List the tables; never mirror the whole schema"
    - Snowflake blocks updates and deletes on a mirrored table without a primary key.
      `AUD_GATE_WAITS` has none, and pipelines that wait update it.
    - `CFG_ACCOUNTS` and `CFG_API_TOKENS` hold password and token hashes.

Snowflake refuses to change the type of a mirrored column. If `etl-craft migrate` stops on `cannot
alter column type`, drop the mirror, migrate, and create it again with a new `target_database`:
Snowflake does not accept a name that a mirror has used.

## Where the copies go

Each table is copied to the Warehouse profile's `Schema`, under its own name, such as
`analytics.etl_craft.CFG_PIPELINES`. The schema must already exist: etl-craft never creates
warehouse schemas, and `doctor` and every run's connection test check it. On Snowflake with
Iceberg tables, the copies use Snowflake-managed storage; set both `External_volume` and
`Base_location` in the Cloning section to put them on a volume of your own. On Databricks,
`Base_location` makes the copies external tables under that path.

Cloning refuses a warehouse schema that is the Engine DB's own, in the same PostgreSQL
database: it would empty the tables it copies. `doctor` reports that as a failed `Cloning` check.

## How a table is copied

- A copy that does not exist is created, with the Engine DB table's columns in portable types:
  whole numbers `BIGINT`, other numbers `DECIMAL(38, 10)`, timestamps the warehouse's timestamp
  with time zone, and everything else text. JSON, such as `PIPELINE_PARAMETERS`, is copied as its
  text.
- The first clone of a table copies every row. After that, an audit table's copy receives only the
  rows that changed since the last clone; a config table's copy is replaced each time. A full copy
  is one transaction, and changed rows go in batches, where the warehouse has transactions.
- A copy is never dropped, so views built on it keep working. When an upgrade adds a column to
  an Engine DB table, the column is added to its copy (`ALTER TABLE ... ADD COLUMN`); a column the
  copy has that the Engine DB table no longer does stays, `NULL` in every row. Cloning writes
  nothing else: only these copies, only in that schema.
- A copy that no clone has refreshed for seven days is copied in full the next time. Until then the
  Engine DB records each change for it, also when you turn cloning off or take the table out of
  `Scope`; the controller deletes those records after two weeks.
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
