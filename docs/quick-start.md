# Quick Start

A trial needs a running PostgreSQL warehouse or the DuckDB extra. For PostgreSQL, install
`etl-craft` and supply your connection under `Warehouse` in `craft-connector.yml`. For a local
analytical warehouse, install `etl-craft[duckdb]`.

```bash
pip install etl-craft
```

Configure `Warehouse` in `craft-connector.yml` for your PostgreSQL database, then run
`etl-craft setup`, `etl-craft login` and `etl-craft validate`.

The repository walkthrough below uses DuckDB for local analytics.

From nothing to five pipelines running, checked, traced and documented, in about ten minutes. You
run the small package demo from the repository's `examples/demo`: two clients' support
interactions landed, parsed and built into a small data mart, with business rules, alerts, a
failure on purpose and a retry. The Engine DB is a SQLite file and the warehouse a DuckDB file,
both created beside the demo's `craft-connector.yml`.

The release tests run these steps, as written here, from the built package.

## What you need

- Python 3.11 or newer.
- Docker, or another way to run [Mailpit](https://mailpit.axllent.org/), for the demo's alert
  emails.

## 1. Install etl-craft and get the demo

```bash
git clone https://github.com/etl-craft/etl-craft.git
cd etl-craft
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install ".[duckdb]"
cd examples/demo
```

`etl-craft --version` checks the install. The DuckDB extra supplies the warehouse driver, and Python supplies SQLite.

## 2. Start Mailpit

```bash
docker run -d --name mailpit -p 51025:1025 -p 58025:8025 axllent/mailpit
```

The demo's `craft-connector.yml` sends its alerts to port `51025`; you read them at
<http://localhost:58025>.

## 3. Set up the databases

```bash
python prepare.py warehouse
etl-craft setup
etl-craft login
python prepare.py metadata
etl-craft validate
```

- `prepare.py warehouse` creates the schemas the demo writes in `warehouse.duckdb`. etl-craft
  never creates warehouse schemas: your team does.
- `setup` runs every check `doctor` makes (the config, the Engine DB, the warehouse, the email
  relay, the project folders) and creates the Engine DB's tables in `engine.db`.
- `setup` asks for your first admin name and a password of at least 12 characters.
  `login` signs that account in and stores a private, 12-hour session on this server.
- `prepare.py metadata` loads and re-parses the pipelines, their tasks, parameters, run conditions, pipeline dependencies and business
  rules into `engine.db`, as `CFG_` rows, by copying the seed SQL into numbered project
  migrations and running `etl-craft migrate` on the controller's host. In your own project, author these migrations
  directly and review them like code; plain SQL connections cannot edit Engine DB rows.
- `validate` checks all of it without running anything:
  `checked 5 pipeline(s) and 25 task(s): 0 failed, 0 warning(s)`.

## 4. Run the pipelines

```bash
etl-craft run --reason "requested data load" --pipeline-code SOURCE_A
etl-craft run --reason "requested data load" --pipeline-code SOURCE_B
etl-craft run --reason "requested data load" --pipeline-code DEMO      # fails at flaky_feed, on purpose
etl-craft run --reason "requested data load" --pipeline-code DEMO
```

Each run prints its tasks in dependency waves, each in a process of its own, then a summary:

```text
SOURCE_A: pipeline_run_id=1 SUCCESS
SOURCE_B: pipeline_run_id=2 SUCCESS
DEMO: pipeline_run_id=3 FAILED — 1 task(s) did not succeed: flaky_feed (FAILED) [FAIL_PIPELINE_IF_FAILED=Y]; skipped because of the failure: interactions, setup_fact, fact, quality, area_summary, source_counts, drop_source_counts
DEMO: pipeline_run_id=4 SUCCESS
```

`DEMO` waits for both clients' pipelines. Its `flaky_feed` is not ready the first time, so
the tasks that need it are skipped, the run fails and exits `1`, and the alerts in Mailpit say
so. The next run finds the feed and succeeds on the same client runs. Each task attempt has its
own log under `logs/`.

### When a run fails

A failed run names its exact identity and the next commands on stderr:

```console
next: etl-craft status --pipeline-code DEMO --run-id 3 shows the failed task; etl-craft run --pipeline-code DEMO --run-id 3 --recover --dry-run --reason REASON previews its recovery
```

Use those commands with the run id, never "the latest run": another run may have started since.
`status` lists every task of run 3 with its outcome and error. The preview lists the tasks a
recovery would run again, skip, or leave until their upstream tasks end, and changes nothing:

```bash
etl-craft status --pipeline-code DEMO --run-id 3
etl-craft run --pipeline-code DEMO --run-id 3 --recover --dry-run --reason "flaky_feed late"
```

The last command in step 4 starts a new run instead, which suits a missing input that has since
arrived. To finish run 3 itself, drop `--dry-run` and add `--request-key`, as
[run control](guides/run-control.md) explains. The alert email's subject starts with the
environment, and its body names the failed task, try, failure class and error code. In the
browser, a failed run's **Incident handoff** gives the same summary to copy, with links to the
pipeline's audit log and alert deliveries.

## 5. Look at what happened

```bash
etl-craft history --pipeline-code DEMO --all
etl-craft graph --pipeline-code DEMO
etl-craft lineage --table dm.support_fact --column rating --upstream
etl-craft generate-docs
```

- `history` lists the runs; `graph` the waves and dependencies.
- `lineage` traces a column back through every task and pipeline that wrote it:

    ```text
    dm.support_fact.rating
      <- pre_dm.interactions.rating  [copy]  (DEMO.fact)
        <- prs.alpha_interactions.rating  [copy]  (DEMO.interactions)
          <- lnd.client_alpha.rating  [CAST(a.rating AS INT)]  (SOURCE_A.parse)
        <- prs.beta_interactions.rating  [copy]  (DEMO.interactions)
          <- lnd.client_beta.score  [CAST(b.score AS INT)]  (SOURCE_B.parse)
    ```

    Each table has a `SETUP_TABLE` task that creates it from its columns in the project's
    contract, and a task after it that fills it.

- `generate-docs` writes the [catalog site](guides/catalog.md) to `catalog/`: open
  `catalog/index.html` for every pipeline's DAG, every table with its columns, lineage graphs,
  business rules and last runs.

The data is in `warehouse.duckdb`, in the `lnd`, `prs`, `ds`, `cdc`, `pre_dm` and `dm` schemas,
and on its own schedule the Engine DB's tables are cloned into its `aud` schema.

### See it in the browser

The same runs are available in the [browser UI](guides/browser-ui.md). Install the UI extra
(`pip install "etl-craft[duckdb,ui]"`), provision an admin service token using the
[account example](examples/accounts/README.md), and run `etl-craft controller` from the demo
project with that token in `ETL_CRAFT_TOKEN`. The controller logs
`web interface at http://127.0.0.1:8730/ui` by default. Use the all-in-one controller for this
SQLite demo; standalone `etl-craft ui` requires PostgreSQL.

Put a local HTTPS reverse proxy in front of that address, preserving the Host header as in the
[browser setup](guides/browser-ui.md), then open its `/ui` URL and sign in with the USER account
created during setup. Secure browser cookies require HTTPS. CLI sign-in and browser sign-in
are separate sessions. The UI shows the run grid, live task graph, attempts and logs.

### Operate the local server

Keep that demo controller running. In another terminal with etl-craft installed, sign in to
its API using the USER account from setup, then check your identity:

```bash
etl-craft login --api http://localhost:8730 --project default
etl-craft whoami --api http://localhost:8730 --project default
```

An installed-package demo run, with the setup account named `demo-admin`, returned this stdout:

```text
demo-admin admin
```

The project context appeared on stderr:

```console
default · CUSTOM · http://localhost:8730
```

Your account name and environment can differ. This terminal needs no Engine DB or warehouse
credentials. Plain HTTP is permitted for localhost CLI access; browser sign-in still needs
HTTPS. See [Operating a server from your own installation](guides/remote-cli.md) for a laptop
or CI runner operating a remote server, including deployment and run control.

## Next

- [Guides](guides/index.md): how dependencies, the SQL actions, business rules, ingestion
  scripts and alerts work, and how to step in on a run.
- [The project directory](deploying/project-layout.md) and
  [`craft-connector.yml` examples](examples/README.md): starting a project of your own.
