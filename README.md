# etl-craft

> [!IMPORTANT]
> **Alpha release.** etl-craft is published as `0.9.0aN` alphas while `0.9.0` is prepared.
> Alphas are previews: an Engine DB created by an alpha is not upgraded to 0.9.0; install 0.9.0
> into a new Engine DB. From 0.9.0 on, every release upgrades in place with `etl-craft migrate`.
> While no stable release exists on PyPI, `pip install etl-craft` installs the latest alpha.

etl-craft is a metadata-driven ETL/ELT engine for moving data. Pipelines, their tasks and the
dependencies between them are rows in the Engine DB. etl-craft reads those rows and runs the work
against one warehouse. The controller schedules and supervises its pipelines.

## Install

Use Python 3.11 or newer. For a local DuckDB warehouse, install the alpha with:

```bash
pip install 'etl-craft[duckdb]'
```

Use `pip install etl-craft` for PostgreSQL, or select the `trino`, `databricks` or `snowflake`
extra for your warehouse. While no stable release exists on PyPI, `pip install` selects the
latest `0.9.0aN` alpha.

## Start here

- **[Quick Start](https://docs.etl-craft.dev/quick-start/)**: one small pipeline from
  `pip install` to a run, its lineage, the catalog and the browser UI, in about five minutes.
- **[Package demo](https://github.com/etl-craft/etl-craft/tree/main/examples/demo)**: a feature tour of five pipelines, with Python
  ingestion, business rules, alerts, a failure on purpose and its recovery.
- **[Support Insights](https://github.com/etl-craft/support-insights)**: a production-shaped
  project, with source systems, layers, stewardship and environments, to model your own on.

Operate a server from your own installation without Engine DB or warehouse credentials:
[Remote CLI guide](https://docs.etl-craft.dev/guides/remote-cli/).

[Documentation](https://docs.etl-craft.dev)

> [!CAUTION]
> On Iceberg warehouses, give every frequently written table, Engine DB copies included, a
> snapshot retention in `tables.csv`. Iceberg metadata grows with every commit and is never
> trimmed on its own; see
> [Storage on Iceberg warehouses](docs/deploying/cloning.md#storage-on-iceberg-warehouses).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for contributor setup and workflow.

## License

Apache License 2.0. See [LICENSE](LICENSE).
