# etl-craft

etl-craft is a metadata-driven ETL orchestration engine. Pipelines, their tasks and the
dependencies between them are rows in a database, the **Engine DB**. etl-craft reads those rows
and runs the work against one **warehouse**. The controller schedules and supervises its pipelines.

[Concepts](concepts.md) explains execution and project boundaries; [Access](guides/access.md) explains roles and bindings.

## Start here

- [Quick Start](quick-start.md): one small pipeline from `pip install` to a run, its lineage,
  the catalog and the browser UI, in about five minutes.
- [Package demo](https://github.com/etl-craft/etl-craft/tree/main/examples/demo): a feature tour
  of five pipelines, with Python ingestion, business rules, alerts, a failure on purpose and its
  recovery.
- [Support Insights](https://github.com/etl-craft/support-insights): a production-shaped
  project, with source systems, layers, stewardship and environments, to model your own on.
- [Operate a server from your own installation](guides/remote-cli.md) without Engine DB or
  warehouse credentials.

## Core ideas

**Pipelines are data, not code.** A pipeline is a row in `CFG_PIPELINES`; its tasks are rows in
`CFG_TASKS`. The engine derives execution order from [run and start conditions](guides/dependencies.md)
on those rows. Changing a pipeline means changing rows, reviewed like any other
change.

**One verb runs everything.** `etl-craft run --pipeline-code X` runs a pipeline by dispatching
ready tasks after each completion, one child process per task. `etl-craft run --pipeline-code X --task-code Y` runs one task;
Run requests may also be submitted through the HTTP API.

**Runs have explicit identities.** The caller gives each task its run. Commands select
`--run-id`, `--run-key`, or the single non-terminal whole-pipeline run, never a run by recency.
A retry resumes the run: `SUCCESS` and `SKIPPED` tasks are not run again.

**The engine owns every write.** A SQL task supplies a read-only `SELECT`. The engine wraps it
in one of nine actions (`CREATE_TABLE`, `SETUP_TABLE`, `OVERWRITE_TABLE`, `APPEND_TABLE`, `SCD1_MERGE`,
`SCD2_MERGE`, `DROP_TABLE`, `DELETE_ROWS`, `CREATE_VIEW`) and adds the audit columns the action
needs.

**Two databases.** The Engine DB (SQLite for local use, PostgreSQL in production) holds
configuration and audit tables. The warehouse (PostgreSQL, DuckDB, Trino over Iceberg,
Databricks or Snowflake) holds your data.

## How a run works

```mermaid
flowchart LR
    cfg[("Engine DB<br/>CFG_ tables")] --> resolve["Resolve the ready<br/>tasks"]
    resolve --> spawn["One child process<br/>per task"]
    spawn --> handler{"Task handler"}
    handler -->|SQL| sql["SQL action"]
    handler -->|PYTHON| script["Python script"]
    handler -->|BUSINESS_RULES| rules["Business rules"]
    handler -->|ALERT| mail["Alert"]
    sql --> wh[("Warehouse")]
    script --> wh
    rules --> wh
    spawn --> aud[("Engine DB<br/>AUD_ tables")]
    aud --> resolve
```

Each finished task records its outcome in `AUD_TASK_RUN_LOG`; the next wave is resolved from
those outcomes and the dependency graph derived from conditions.

## How the code is organised

```mermaid
flowchart TB
    cli --> services --> execution --> handlers
    handlers --> engine & warehouse
    engine & warehouse --> dialects --> config --> core
```

Each package imports only the packages below it. The [Python API](api/etl_craft/index.md)
reference is generated from the code.
