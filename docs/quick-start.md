# Quick Start

> **Alpha release.** etl-craft is currently published as `0.9.0aN` alphas. Alphas are
> previews: an Engine DB created by an alpha is not upgraded to 0.9.0; install 0.9.0 into a new
> Engine DB. From 0.9.0 on, every release upgrades in place with `etl-craft migrate`. While no
> stable release exists on PyPI, `pip install etl-craft` installs the latest alpha.

From `pip install` to a pipeline you have run, traced and browsed, in about five minutes. You
need Python 3.11 or newer and nothing else: no clone, no Docker. The Engine DB is a SQLite file
and the warehouse a DuckDB file, both created in your project folder.

The release tests build this project from this page and run its commands, as written, from the
built package.

## 1. Install etl-craft

```bash
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install "etl-craft[duckdb,ui]"
mkdir hello && cd hello
```

The `duckdb` extra is the warehouse driver; the `ui` extra is the browser UI.

## 2. Write the project

A project is a folder. `craft-connector.yml` says where the Engine DB and the warehouse are:

```yaml title="craft-connector.yml"
Secrets:
  Source_type: ENVIRONMENT
  Profile: dev

Orchestration:
  Project: default

Engine:
  dev:
    Jdbc_url: jdbc:sqlite:engine.db
    Schema: main

Warehouse:
  Name: DuckDB
  dev:
    Jdbc_url: jdbc:duckdb:warehouse.duckdb
    Schema: main
```

A [seed table](guides/seeds.md) gives the pipeline something to read. Its folder is
`seeds/<catalog>/<schema>/<table>/`; a DuckDB file's catalog is its name, `warehouse`:

```text title="seeds/warehouse/main/customers/columns.csv"
COLUMN_NAME|DATA_TYPE|KEY_FLAG
customer_id|INTEGER|Y
name|VARCHAR(100)|N
country|VARCHAR(2)|N
```

```text title="seeds/warehouse/main/customers/data.csv"
customer_id|name|country
1|Ada|GB
2|Grace|US
3|Linus|FI
4|Margaret|US
```

The pipeline's first task counts customers by country. A SQL task supplies only a read-only
SELECT; the task's action decides what the engine does with its rows:

```sql title="sql_scripts/customers_by_country.sql"
SELECT country, COUNT(*) AS customers
FROM main.customers
GROUP BY country
```

The pipeline, its tasks and their parameters are [config files](guides/configuration-files.md),
one CSV per Engine DB table. `count_customers` replaces `customers_by_country` with the SELECT's
rows (`CREATE_TABLE`), and `top_countries` runs after it succeeds and keeps a view over it
(`CREATE_VIEW`):

```text title="config/pipelines.csv"
PIPELINE_CODE,PIPELINE_NAME,DESCRIPTION,REFRESH_TYPE,ACTIVE_FLAG
HELLO,Hello etl-craft,Counts customers by country.,FULL,Y
```

```text title="config/tasks.csv"
PIPELINE_CODE,TASK_CODE,TASK_TYPE,HANDLER,RUN_CONDITION,TARGET_CATALOG_NAME,TARGET_SCHEMA_NAME,TARGET_TABLE_NAME,ACTIVE_FLAG
HELLO,count_customers,ETL,SQL,,warehouse,main,customers_by_country,Y
HELLO,top_countries,ETL,SQL,count_customers.SUCCESS,warehouse,main,top_countries,Y
```

```text title="config/task_parameters.csv"
PIPELINE_CODE,TASK_CODE,PARAMETER_NAME,PARAMETER_VALUE,ACTIVE_FLAG
HELLO,count_customers,SQL_ACTION,CREATE_TABLE,Y
HELLO,count_customers,SCRIPT_FILE,sql_scripts/customers_by_country.sql,Y
HELLO,top_countries,SQL_ACTION,CREATE_VIEW,Y
HELLO,top_countries,SELECT_QUERY,SELECT country FROM main.customers_by_country WHERE customers > 1,Y
```

Every table a task writes or a seed loads is registered in `tables.csv`:

```text title="config/tables.csv"
CATALOG_NAME,SCHEMA_NAME,TABLE_NAME,OBJECT_KIND,ACTIVE_FLAG
warehouse,main,customers,TABLE,Y
warehouse,main,customers_by_country,TABLE,Y
warehouse,main,top_countries,VIEW,Y
```

## 3. Set up and deploy

```bash
etl-craft setup
etl-craft login
etl-craft deploy
```

- `setup` checks the config, the Engine DB and the warehouse, creates the Engine DB's tables in
  `engine.db`, and asks for your first admin name and a password of at least 12 characters.
- `login` signs that account in.
- `deploy` applies the config files, loads the seed and parses the pipeline. It prints each
  change and ends with:

    ```text
    applied 10 change(s)
    warehouse.main.customers: LOADED
    HELLO: re-parse SUCCESS
    deployed
    ```

    Edit a file and run `deploy` again: only the changed rows are applied. Teams run it from CI
    after review, as [configuration through CI](guides/configuration-files.md) describes.

## 4. Run it

```bash
etl-craft run --pipeline-code HELLO --reason "first run"
```

Each task runs in a process of its own, in the order of its run conditions:

```text
HELLO: pipeline_run_id=1 SUCCESS
```

`main.top_countries` now lists `US`, the one country with more than one customer.

## 5. Look at what happened

```bash
etl-craft graph --pipeline-code HELLO
etl-craft history --pipeline-code HELLO --all
etl-craft lineage --table main.top_countries --column country --upstream
```

- `graph` shows the order the tasks run in:

    ```text
    Waves, the order that is always safe:
      1: count_customers
      2: top_countries
    ```

- `history` lists the pipeline's runs, who started them and how they ended.
- `lineage` traces a column back through every task that wrote it:

    ```text
    main.top_countries.country
      <- main.customers_by_country.country  [copy]  (HELLO.top_countries)
        <- main.customers.country  [copy]  (HELLO.count_customers)
    ```

`deploy` also wrote the [catalog](guides/catalog.md): open `catalog/index.html` for the
pipeline's graph, every table with its columns, and their lineage.

## 6. Open the browser UI

The controller schedules and supervises pipelines and serves the UI. It runs as a service
account, so create one and its token, then start it:

```bash
etl-craft account add --name controller --kind SERVICE --role admin
export ETL_CRAFT_TOKEN=$(etl-craft token create --name controller --role admin --expires 30d)
etl-craft controller
```

Open <http://localhost:8730/ui> and sign in with the account you created at `setup`: the
run, its tasks, their logs and the catalog are there. Chrome, Edge and Firefox accept the UI's
secure cookies on `localhost`; anywhere else, put HTTPS in front of it, as the
[browser UI guide](guides/browser-ui.md) describes. Stop the controller with Ctrl+C.

## Next

- [The package demo](https://github.com/etl-craft/etl-craft/tree/main/examples/demo): five
  pipelines with Python ingestion, business rules, alerts, a failure on purpose and its
  recovery.
- [Support Insights](https://github.com/etl-craft/support-insights): a production-shaped
  project, with source systems, layers, stewardship and environments, to model your own on.
- [Guides](guides/index.md): dependencies, the SQL actions, Python scripts, business rules,
  alerts and run control.
- [The project directory](deploying/project-layout.md) and
  [`craft-connector.yml` examples](examples/README.md): starting a project of your own.
