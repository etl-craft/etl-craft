# Package demo: a feature tour

Five pipelines, checked, traced, failed on purpose and recovered, in about ten minutes: two
clients' support interactions landed by Python scripts, parsed and built into a small data mart,
with business rules, alerts, a failure and a retry. Start with the
[Quick Start](../../docs/quick-start.md) for a first pipeline;
[Support Insights](https://github.com/etl-craft/support-insights) is the production-shaped
project to model your own on.

The Engine DB is a SQLite file and the warehouse a DuckDB file, both created beside the demo's
`craft-connector.yml`. The release tests run these steps, as written here, from the built
package.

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
[run control](../../docs/guides/run-control.md) explains. The alert email's subject starts with the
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

- `generate-docs` writes the [catalog site](../../docs/guides/catalog.md) to `catalog/`: open
  `catalog/index.html` for every pipeline's DAG, every table with its columns, lineage graphs,
  business rules and last runs.

The data is in `warehouse.duckdb`, in the `lnd`, `prs`, `ds`, `cdc`, `pre_dm` and `dm` schemas,
and on its own schedule the Engine DB's tables are cloned into its `aud` schema.

### See it in the browser

The same runs are available in the [browser UI](../../docs/guides/browser-ui.md). Install the UI extra
(`pip install "etl-craft[duckdb,ui]"`), provision an admin service token using the
[account example](../../docs/examples/accounts/README.md), and run `etl-craft controller` from the demo
project with that token in `ETL_CRAFT_TOKEN`. The controller logs
`web interface at http://127.0.0.1:8730/ui` by default. Use the all-in-one controller for this
SQLite demo; standalone `etl-craft ui` requires PostgreSQL.

Open <http://localhost:8730/ui> and sign in with the USER account created during setup. Chrome,
Edge and Firefox accept the UI's secure cookies on `localhost`; anywhere else, put HTTPS in
front of it, preserving the Host header as in the [browser setup](../../docs/guides/browser-ui.md).
CLI sign-in and browser sign-in are separate sessions. The UI shows the run grid, live task graph, attempts and logs.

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
HTTPS. See [Operating a server from your own installation](../../docs/guides/remote-cli.md) for a laptop
or CI runner operating a remote server, including deployment and run control.

## What the demo covers

This project is the installed-package contract fixture, with two small Python
sources, offsets, all nine managed SQL actions, business rules, dependency
consumption, alerts, timeouts and stopped-run recovery.

`SOURCE_A` lands two rows per run; `SOURCE_B` lands one. `DEMO` starts when both
succeed and `SOURCE_B` writes rows. It fails once at `flaky_feed` before succeeding.
The demo sets `Gate_wait_minutes: 0` so a third run with consumed inputs skips immediately. `EXPORT` deliberately
exceeds its timeout and SLA. `BACKFILL` supports stopping and resuming a run.
`DEMO.setup_fact` waits for `interactions` to succeed and write rows and for
`retire_agents` to succeed. The conditions live in
[the demo metadata](metadata/demo.sql), and deploy derives their edges.
Three `ALERT` tasks email through the `oncall` and `leads` channels that `prepare.py`
sets: a failure of `DEMO`, every ending of `DEMO`, and `EXPORT`'s SLA breach. The
controller sends them, so start `etl-craft controller` to receive them.
The three reference agents exercise insert, change history, preserved NULL values
and soft deletion; one area label support rule and lineage checks.

The separately loaded `metadata/event_waits.sql` and `python_scripts/delivery.py`
exercise file delivery; the installed tests also check warehouse-row evidence.
Run `etl-craft controller` for server mode after signing in and provisioning a
service token; see the [deployment guide](../../docs/deploying/index.md).

The full domain walkthrough lives in [Support Insights](https://github.com/etl-craft/support-insights).

For the browser walkthrough, see [See it in the browser](#see-it-in-the-browser).
The SQLite demo uses the all-in-one controller with the UI extra and an HTTPS reverse proxy.

Run selections accept an exact stored label as well as the integer: copy the label from
`etl-craft status --pipeline-code DEMO`, then use `etl-craft history --run-id COPIED_LABEL`. Replace `COPIED_LABEL` with the complete
shell-quoted label from text output or the browser's copy button; it already includes the quotes.
The label is case-sensitive; a mismatched label is refused instead of selecting by suffix.

In Home, select a one-to-four-day window to read dated run counts and average durations as
numbers. Longer windows keep a slot per day in the chart. In a pipeline or catalog graph,
**Fit view** keeps task names readable; drag to pan to tasks outside the pane.

When starting the demo in a STRICT project, include `--reason "requested demo load"` with
`etl-craft run`. RELAXED projects permit an empty reason; production projects remain STRICT.


The ingestion tasks declare their external systems with `LINEAGE_SOURCE` for the native
catalog. These declarations document the Python code; the engine does not verify them.
Use the pipeline Graph and task Mapping tabs for the shared collapsed/expanded views.
For a strict catalog build of the deployed seed sources, use `generate-docs --strict --with-warehouse`.
