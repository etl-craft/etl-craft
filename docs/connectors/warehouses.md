# Warehouses

A deployment writes to one warehouse, named in the `Warehouse` section of `craft-connector.yml`.
What the engine creates there depends on the warehouse and the table format:
`Warehouse.Table_format` (`NATIVE` by default), which a task may override with its own
`TABLE_FORMAT` parameter where the warehouse allows it.

| `Warehouse.Name` | `NATIVE` | `ICEBERG` | Extra to install |
|---|---|---|---|
| Postgres | ordinary tables | not available | none |
| DuckDB | tables in one local file | tables in an Iceberg REST catalog | `etl-craft[duckdb]` |
| Trino | Iceberg, whatever is asked: the catalog decides | Iceberg | `etl-craft[trino]` |
| Databricks | Delta tables | Delta tables with UniForm, readable as Iceberg | `etl-craft[databricks]` |
| Snowflake | ordinary tables | Iceberg tables | `etl-craft[snowflake]` |
| Generic | ordinary tables | not available | the database's own SQLAlchemy dialect; see [any other database](#any-other-database) |

PostgreSQL needs no extra. The Quick Start demo uses the DuckDB extra.

`etl-craft[databricks]` keeps SQLAlchemy below 2.1: the Databricks connector returns rows
that SQLAlchemy 2.1 does not accept. Every other warehouse runs on SQLAlchemy 2.0 and 2.1.
etl-craft switches off the usage reports that the connector otherwise sends to Databricks.

A DuckDB file admits one writing process at a time, so tasks writing to it queue behind each
other; every other warehouse runs tasks in parallel. On DuckDB, the table format is fixed by the
connection and a task cannot override it.

## The warehouse schema

Every Warehouse profile names a `Schema`. It is where cloning copies the Engine DB's tables, and
the session's default schema on Databricks, Snowflake and DuckDB over Iceberg; DuckDB over Iceberg
cannot connect at all while it is missing. It must already exist: etl-craft never
creates warehouse schemas. A run with cloning on checks it before starting, and stops naming it
when it is missing. On Trino, whose `Jdbc_url` ends in `/<catalog>/<schema>`, the two must name the
same schema.

Tasks write wherever their own `TARGET_OBJECT` (`schema.table`) says, whatever this setting is.
Every profile names its database (or catalog): in the `Jdbc_url`, or in `Database`/`Catalog`
where the warehouse takes separate fields. The engine connects in it, so SQL and `TARGET_OBJECT`
can name tables as `schema.table` and move between environments unchanged; a
`database.schema.table` name is used as written. A profile whose database cannot be told fails
when the file is loaded.

## Connecting and authenticating

Each warehouse accepts the auth modes below. `Secret` and `Token` always name a variable, never a
value. Modes not verified here follow the vendor's documentation and can be used, but success is
not guaranteed.

| Warehouse | `Auth_mode` (verified here in bold) |
|---|---|
| Postgres | **`PASSWORD`**, `TOKEN`, **`KEY_FILE`**, `OAUTH`, `SSO`, `STS` (as for a [PostgreSQL Engine DB](engine-db.md)) |
| DuckDB file | **`NONE`** |
| DuckDB over Iceberg | **`NONE`**, `TOKEN`, **`OAUTH`**: how DuckDB logs in to the REST catalog |
| Trino | **`NONE`**, `PASSWORD`, `TOKEN`, `OAUTH`, `SSO`, `KEY_FILE` |
| Databricks | **`TOKEN`**, `OAUTH` (a service principal), `SSO` (browser login) |
| Snowflake | **`PASSWORD`**, **`TOKEN`**, `KEY_FILE` (key pair), `OAUTH`, `SSO` (browser), `STS` (workload identity) |
| Generic | **`NONE`**, **`PASSWORD`** |

Databricks and Snowflake can also be given as separate fields instead of one JDBC URL; see the
[examples](../examples/README.md).

## Any other database

A database without a dialect of its own can be the warehouse when it follows the SQL standard and
has a SQLAlchemy dialect. Install that dialect and its driver where etl-craft runs, and name it in
the address after `jdbc:generic:`:

```yaml
Warehouse:
  Name: Generic
  Profile: dev
  dev:
    Jdbc_url: jdbc:generic:mysql+pymysql://db.example.com:3306/sales
    Schema: dwh
    User: etl
    Auth_mode: PASSWORD
    Secret: WAREHOUSE_SECRET
```

A database kept in a file has no host: `jdbc:generic:<name>:////data/warehouse.db`.

It is tested on MySQL 8.4, PostgreSQL 16 and DuckDB. Any other database is untested. The supported
warehouses above keep their own dialects, which are faster and do more: use those where you can.

**What it needs from the database.** `etl-craft doctor`, and every SQL task before it writes, try
these on a small work table, and refuse a database that fails one:

- a rolled-back `INSERT` is gone;
- `'a'`, `'A'` and `'a '` are three different values. MySQL's default collation treats the first two
  as equal: create the schema with `COLLATE utf8mb4_0900_bin`;
- text that is not a number is refused by an `INTEGER` column, not stored as 0.

**How it loads.** etl-craft sends standard SQL only, the same on every database:

- Every target of `OVERWRITE_TABLE`, `APPEND_TABLE`, `SCD1_MERGE` and `SCD2_MERGE` is declared in
  `columns.csv`, with types the database accepts, and its SELECT returns exactly those columns.
- The SELECT runs once, into a work table with the declared types. A value that does not fit fails
  there, with the database's own message. Values the database converts by itself, such as `12.7`
  into an `INTEGER`, are stored as it converts them.
- The target is written in one transaction with no `CREATE` or `DROP` in it, so a failed or killed
  task leaves its rows as they were. Work tables that a killed task left are dropped by its next
  try. A column added by `SCHEMA_EVOLUTION` can stay after a failed load; the next try uses it.
- Merges compare `MERGE_COMPARE_COLUMNS` themselves. `EC_ROW_HASH` stays NULL, and `rehash` does not
  apply.
- `CREATE_TABLE` is for quick, throwaway tables and needs no `columns.csv`. The new table is
  complete before the old one is dropped. On a database that commits at every `DROP` and `CREATE`,
  such as MySQL, a crash between the two leaves no table until the task runs again. Use
  `SETUP_TABLE` and a writing action for a table to keep.
- `CREATE_VIEW` checks a changed SELECT, then drops the view and creates it, with the same gap on
  those databases. Grants on the old view go with it, and it cannot use `$$rule_flags`.
- Uploads, row and cell locks, and erasure work as on any warehouse. `EC_PROTECTION` is filled only
  for rows that a person or an upload wrote, and a write compares those rows in Python, so its extra
  time follows the number of edited rows, not the size of the load. On other rows, etl-craft keeps no
  value history and does not notice a change made outside it.
- To release a lock, upload the row again with `LOCK_LEVEL` `NONE`. Editing, unlocking and the value
  history in the browser and the CLI need a supported warehouse.
- Uploaded rows need a kept table: a task with uploads cannot use `CREATE_TABLE`. A cell that
  `BLANK_COLUMNS` clears must be in a column that allows NULL.
- Python scripts land rows with `replace_landing`. Each value is sent as its column's type, and a
  refused one is named with its row and column.
- A seed replaces the table's rows in one transaction. When its columns change, the table is dropped
  and created first, with the same gap as `CREATE_TABLE`.
- Each statement of a SQL script is committed when it ends, as it is on Snowflake and Databricks.
- Business rules run as on any warehouse, as long as their SQL works on the database.
- `$$event_files`, `$$event_keys` and a text watermark refuse a value with a backslash, because
  databases read one inside a text literal differently.

**Load rules.** Standard SQL cannot try a conversion and go on when it fails, so some choices are
left out, and `validate` names a rule that makes one:

| Problem | Actions on a generic warehouse |
| --- | --- |
| `TEXT_TOO_LONG`, `EMPTY_TEXT`, `NULL_VALUE`, `NULL_KEY`, `DUPLICATE_KEY` | all, as elsewhere |
| `BAD_DATE`, `BAD_NUMBER`, `BAD_VALUE` | `FAIL`, with the database's own message; no `DATE_FORMAT` or `TIMEZONE` |
| `VALUE_CHANGES` | `LOAD` |

**What it does not do.** `validate` names each task that needs secure views, `TABLE_FORMAT`
`ICEBERG` or storage parameters. Single-value edits, cloning, table maintenance and `adopt-target`
are refused where they are asked for. `REJECT_RETENTION_DAYS` is
refused too, so the rows in reject tables stay until you delete them. Tasks run on one machine:
`Deployment.Topology` is `LAPTOP` or `CONTROLLER`, because standard SQL cannot stop another
session's statement.

## Storage outside the warehouse's own

Where the data files live can be chosen per task, with task parameters:

- **Databricks**, native or Iceberg: `EXTERNAL_LOCATION` is the table's own path in cloud storage
  (`s3://…`, `abfss://…`, `gs://…`), which makes it an external table; Unity Catalog must cover the
  path with an external location. Without it, the table is managed and stored where its catalog or
  schema says, so a catalog backed by external storage needs nothing extra. Cloning mirrors go
  under the Cloning section's `Base_location` when it is set.
- **Snowflake, Iceberg:** `EXTERNAL_VOLUME` and `BASE_LOCATION` put the table on a customer volume
  (both are required together); without them it uses Snowflake-managed storage. `CATALOG` names a
  catalog integration for an externally managed Iceberg catalog, which needs a customer volume;
  whether Snowflake accepts writes there depends on the integration. The Cloning section's
  `External_volume` and `Base_location` do the same for cloning mirrors.
- **Trino, Iceberg:** `EXTERNAL_LOCATION` is the Iceberg table's `location`, which must be empty;
  without it, the catalog places the table under its schema's location.
- **Snowflake, native**, **PostgreSQL**, **DuckDB** and **DuckDB over Iceberg** take no storage
  parameters: ordinary tables live in the database's own storage, and the Iceberg REST catalog
  places DuckDB's Iceberg tables itself.

A storage parameter the warehouse does not use fails the task, naming it and the ones that apply,
instead of being ignored. A table given an `EXTERNAL_LOCATION` cannot be rebuilt by
`SCHEMA_EVOLUTION`; add its new columns yourself.

The Databricks and Snowflake options above have not been run against a live account in this
project; tables that the platforms store themselves have, in both formats. Trino's option is tested
against the local services.
