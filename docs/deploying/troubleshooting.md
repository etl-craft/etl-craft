# Troubleshooting a first deployment

etl-craft fails rather than guesses, so a new deployment usually stops on a message that names
what it found and what it expected. These are the messages a first install meets most often,
in the order a deployment reaches them. `etl-craft doctor` checks many of them before anything
starts (see [Checking a deployment](doctor-and-setup.md)).

## The image build needs BuildKit

```text
DEPRECATED: The legacy builder is deprecated and will be removed in a future release.
...
the --mount option requires BuildKit
```

Docker's buildx component is missing, so it fell back to its old builder, which cannot build the
[project Dockerfile](Dockerfile). With `DOCKER_BUILDKIT=1` set, Docker says `BuildKit is enabled
but the buildx component is missing or broken` instead. Install the package,
`docker-buildx-plugin` in Docker's own repositories and `docker-buildx` in some distributions,
and check it with `docker buildx version`.

## The project image build finds two versions

```text
BASE_IMAGE has etl-craft 0.9.0a2, but ETL_CRAFT_REQUIREMENT (etl-craft[duckdb]==0.9.0a1)
installs etl-craft 0.9.0a1. Use the same version in both.
```

The [project Dockerfile](Dockerfile) adds your warehouse's extra to the base image, so both build
arguments must name the same version. Change them together when you upgrade.

An older copy of this Dockerfile does not check. Given two versions it still builds, and the image
reports the base image's version while it runs the other version's code. This command lists one
folder for a good image and two for a mixed one, which you need to build again:

```sh
docker run --rm --entrypoint sh IMAGE \
  -c 'ls -d /opt/etl-craft/lib/python3.11/site-packages/etl_craft-*.dist-info'
```

## The Engine DB schema does not exist

```text
error: the Engine schema 'etl_craft' does not exist in database 'etl_craft'; create it first
(CREATE SCHEMA etl_craft) — etl-craft does not create PostgreSQL schemas
```

etl-craft creates its tables, never the PostgreSQL database or schema that holds them. Create
the schema named by `Engine.Schema` as the database owner before `etl-craft setup`, in the
same step of your deployment that creates the database:

```sql
CREATE SCHEMA etl_craft;
```

Warehouse schemas work the same way: create every schema your tasks write to before the first
deploy. Only SQLite files are created by etl-craft.

## The connector names an unknown warehouse

```text
error: craft-connector.yml: Warehouse.Name 'PostgreSQL' must be one of ...
```

`Warehouse.Name` takes the spellings the message lists (`Postgres`, `DuckDB`, `Trino`,
`Snowflake`, `Databricks`), not the database's own product name.

## A connector variable is not set

```text
error: craft-connector.yml: Secrets.Profile: no variable named ETL_CRAFT_PROFILE is set;
defined profiles are ['prod']; set the variable to a defined profile
```

Every process that reads `craft-connector.yml` resolves it in full: the controller, the UI
server, each agent and the CLI that runs `etl-craft deploy` or `validate`. Each of them needs
`ETL_CRAFT_PROFILE` and every variable the selected profile names, including settings read from
a variable such as `Orchestration.Allowed_auto_restarts`. When one process starts and another
refuses, compare their environments.

## The project directory is read-only

```text
PermissionError: [Errno 13] Permission denied: '/etc/project/.catalog.build.lock'
```

The directory holding `craft-connector.yml` is the [project directory](project-layout.md), and
the controller writes there: the catalog site and its build lock, and task logs under
`Orchestration.Log_dir`. Mounting the connector file alone into a read-only folder, as a
Kubernetes ConfigMap or a `:ro` Docker volume does, leaves no place to write. Mount the project
directory writable for the controller's user, or copy the connector into one at start.

## A server command has no account

```text
error: no signed-in account for postgresql+psycopg://engine:5432/etl_craft#etl_craft; run
`etl-craft login`, or set ETL_CRAFT_TOKEN for a service account
```

Every command except `login`, and `setup` on a new Engine DB, acts as an account. People sign
in with `etl-craft login`; long-running processes (`controller`, `ui`) and scripts take a
service token in `ETL_CRAFT_TOKEN`. Create one with `etl-craft token create` after setup, and
give it to the UI server as well as the controller.

The variable wins over a saved sign-in. When it is set, the message names it instead:

```text
error: ETL_CRAFT_TOKEN is not an active token for ...: unknown, expired or revoked; ...
error: ETL_CRAFT_TOKEN is set but empty; ...
```

A rebuilt Engine DB does not know the tokens of the old one, and a container environment often
sets the variable to an empty placeholder until the token exists. Create a new token, or unset
the variable for administrator commands that should use your own sign-in.

With `--api`, a sign-in belongs to one server address, so the message names that instead:

```text
error: not signed in to https://etl.example.com; run `etl-craft login --api https://etl.example.com`
```

Sign in with the exact address the command uses. A container keeps no saved sign-in after it is
replaced; give it `ETL_CRAFT_TOKEN`.

## A production command stops for confirmation

```text
error: project 'SALES', environment PRODUCTION: clone requires confirmation; type 'SALES' at a
terminal, or pass --yes for unattended execution
```

A command that changes a project whose environment is `PROD` asks for the project's code. Without
a terminal, or with `CI` set, nobody can answer, so it refuses before changing anything. Pass
`--yes` in scripts, scheduled jobs and CI. Test and development environments never ask, so a
script that passes there can still stop on its first production run.

## An agent is refused plain HTTP

```text
error: --api 'http://ui:8730': plain HTTP is refused except to localhost; use https://
```

Agents send their token on every request, so they reach the API over TLS unless it runs on the
same host. Put TLS in front of the UI server ([Behind a load balancer](load-balancer.md)), and
point `ETL_CRAFT_API` at the `https://` address. With a private certificate authority, give
the agent its certificate through `SSL_CERT_FILE`.

## Agents give up on an API that is running

```text
WARNING etl_craft.agent.client: agent retry agent renew attempt_id=None after TimeoutError: no answer
within 5 s
WARNING etl_craft.execution.reconcile: attempt_id=6: attempt 1 was lost: owner 7 stopped renewing its
lease at 2026-12-26 06:28:12+00:00
```

The first line is in an agent's log, the second in the controller's. The API answers too late. It
makes hundreds of Engine DB calls for every task, so an Engine DB in a region far away is the usual
cause. Run `etl-craft doctor` on the API's host. If `Engine DB distance` warns,
[move the server processes closer](engine-db.md#keep-the-engine-db-close). If it does not, look for an
overloaded API or Engine DB. A few such repeats, without lost attempts, do no harm.

Up to 0.9.0a15, an agent waited 5 seconds for the API to start a task and then stopped the task
(`agent START report failed`). It now waits 35 seconds; upgrade.

## An agent's token is bound to another pool

```text
error: agent 5: token pool='warehouse', requested pool='default'; expected its bound pool; use
a token created with --role AGENT --pool default
```

An agent token is created for one pool (`etl-craft token create --role AGENT --pool
warehouse`), and the agent must ask for that pool: `etl-craft agent --pool warehouse`. Without
`--pool` an agent asks for `default`. See [Agents and the queue](agents.md).

## A run is still supervised by another process

```text
error: run 12 is supervised by host-a:1422771:...:e435ffb4 (lease until 2026-12-26
03:43:02.833611+00:00); wait for its supervisor, or reconcile an expired lease before resuming
```

A controller or another `etl-craft run` is working on this run, or was killed less than a minute
ago. Its name starts with its host and process id. When that process is gone, repeat your command
after the time in the message (UTC): it releases the run and resumes it.

## A recovered run fails again on SQL that you corrected

```text
SI_CLIENT_BETA: pipeline_run_id=9 ... status=FAILED
... newer_metadata_available=True
```

A run keeps the project version it started with, also when you recover it, so it ran the old SQL
again. `etl-craft status` shows that a newer version exists. Start a new run, which uses the current
version. If the pipeline's tasks read by run with `PIPELINE_RUN_ID_FILTER=SINCE_LAST_SUCCESS`, an
ordinary run also processes what the failed run left. Otherwise make it a full refresh:

```bash
etl-craft run --pipeline-code SI_CLIENT_BETA --full-refresh --reason "the rule is corrected"
```

[After a failure](../guides/run-control.md#after-a-failure-recover-the-run-dont-start-a-new-one)
explains why an ordinary run can leave rows behind.

## More rows break a rule than a task can exclude

```text
SqlGuardError: SI_CLIENT_BETA.publish: $$rule_flags(check_rows, REJECT) on mart.orders: more than
10000 flagged keys, and a statement can list 10000; remedy: correct or delete the flagged rows, load
the source in smaller runs, or repeat the rule's condition in this SELECT instead of the token
```

`$$rule_flags` writes the rejected keys into the task's statement, and a statement has a limited
length. The task stopped before it wrote anything. In an ordinary run, so many rejected rows usually
mean that the source or the rule is wrong. A full refresh checks every row of the table, so it also
finds what earlier runs rejected over months. To get past the limit:

- correct or delete the rejected rows, which `<checked table>__rejects` lists with their reasons;
- or repeat the rule's condition in the task's SELECT, for example `AND amount >= 0`, and drop the
  token.

## A business rule cannot write its reject table

```text
1 of 1 business rule(s) failed in wave WAVE_NUMBER=1: negative_amount on
analytics.sales.orders: copy the rejected rows to analytics.sales.orders__rejects failed:
InsufficientPrivilege: permission denied for schema sales
```

A `REJECT` row rule copies the rows it rejects into `<checked table>__rejects`, so its warehouse user
needs more than the right to read the checked table. Grant it the right to create tables in that
schema, or create the table once as the user who runs the task, then recover the run. If the rule
checks a table in a schema you may not write, use the type `REPORT`, which only records the keys.

`lock unavailable` in this message means that another task was loading the checked table for more
than 30 seconds. Recover the run when that task has ended.

## Scheduled pipelines never start

```text
INFO etl_craft.controller.supervisor: Orchestration.Allowed_auto_restarts=NONE: no scheduled
pipeline runs
```

The controller logs this once when it starts. Its profile's `Orchestration.Allowed_auto_restarts`
leaves out `SCHEDULE`, so no schedule starts a run, while manual runs still work. Set it to
`SCHEDULE|ALWAYS`, the default, where schedules should run, and restart the controller.

When the profile reads the setting from a variable, check the value the controller received, not
the one in your file. Docker Compose takes a variable exported in the shell before the same
variable in `--env-file` or `.env`; `docker compose config --environment` prints the values it
uses. When automatic starts are allowed again, each pipeline's `CATCHUP_FLAG` decides which missed
ticks run (see [Running the controller](controller.md)).

## A pipeline does not start by itself, or sends no alerts

```text
ERROR etl_craft.services.operations.recording: pipeline SALES: no scheduled runs; RUN_SCHEDULE='at
noon': expected five fields; use five-field cron or a supported macro
```

The controller cannot use the pipeline's schedule, `AUTO_RESTART_CONDITION` or alert task. It leaves
that one out, and everything else goes on. `deploy` refuses such a value, so it usually comes from a
direct SQL change in a [`RELAXED` project](project-layout.md). `etl-craft audit --pipeline-code SALES`
shows the message as a refused `run`. The controller records it once, and again when it comes back
after a correction or the controller restarts.

Correct the setting. The controller reads it again within seconds and runs the ticks it missed as
the pipeline's `CATCHUP_FLAG` says. It sends no alerts for events from before the correction.

## A SQL script writes a managed table

```text
[FAIL] SI_REPAIR.repair_input: SQL_SCRIPT sql_scripts/repair.sql statement 1 (UPDATE ...)
writes managed target lnd.transactions, owned by managed task SI_LOAD.load (SQL_ACTION=
OVERWRITE_TABLE); expected managed targets to change only through managed SQL actions; ...
```

A table that a managed SQL task writes changes only through managed SQL actions, so its audit
columns, hashes and lineage stay true. Write the change as a managed task on the same target:
a SELECT that returns the corrected rows, under `SQL_ACTION=OVERWRITE_TABLE`, `SCD1_MERGE` or
`DELETE_ROWS`. `SQL_SCRIPT` may still run statements that change no rows, such as `ANALYZE`,
`VACUUM` or `GRANT`, and change a table's settings with `ALTER TABLE ... SET`. Up to 0.9.0a15,
such a setting was refused too on Snowflake and Databricks; upgrade.

## The warehouse refuses a declared column type

```text
SETUP_TABLE warehouse.ods.interactions: create the target failed: ParserException: Parser Error:
TIMESTAMP WITH TIME ZONE does not take a precision (...); the attempt log shows the statement:
correct the target's types in columns.csv or the schema or storage it names, or rerun if the
warehouse was down
```

`SETUP_TABLE` creates each column with the type that `columns.csv` declares, and the warehouse does
not have that one. Declare a type it has. DuckDB keeps a timestamp with a time zone in microseconds,
so it takes `TIMESTAMP(6) WITH TIME ZONE` and no other precision.
[Source definitions](../guides/lineage.md#source-definitions-and-stars) lists the types that work on
every warehouse. Up to 0.9.0a15, DuckDB, Databricks and Snowflake also refused
`TIMESTAMP(6) WITH TIME ZONE`, and Databricks refused `VARCHAR` without a length; upgrade.

## Snowflake refuses a timestamp for an Iceberg table

```text
002023 (22000): SQL compilation error: Expression type does not match column data type, expecting
TIMESTAMP_LTZ(6) but got TIMESTAMP_TZ(6) for column SOURCE_TIMESTAMP
```

An Iceberg table stores a `TIMESTAMP(6) WITH TIME ZONE` column as `TIMESTAMP_LTZ(6)`, and Snowflake
does not convert another timestamp type to it. Cast the value in the task's SELECT, for example
`CAST(updated_at AS TIMESTAMP_LTZ(6))`. Rows from a Python script or a seed need no cast. Up to
0.9.0a15 they were refused too; upgrade.

## Databricks reports drift for a length nobody declared

```text
source info.data_dictionary: schema drift: column description has warehouse type VARCHAR(255),
defined as STRING; restore its type or update columns.csv
```

`columns.csv` declares this column as `VARCHAR`, and the table has `VARCHAR(255)`. A length you leave
out is not checked, so this is no drift: up to 0.9.0a15, Databricks reported it by mistake. Upgrade.

The other way round, `has warehouse type string, defined as VARCHAR(100)`, is real: the table has no
length. Databricks gives none to a text that a `CREATE_TABLE` query computes, so declare the column as
`VARCHAR` or create the table with `SETUP_TABLE`. Up to 0.9.0a15, seed tables had this gap too. Such a
table gets its lengths when its seed is loaded again, which `deploy` does once either of its files
changes.

## Snowflake reports drift for the timestamps of a cloned table

```text
source aud_mirror.aud_uploads: schema drift: column taken_at has warehouse type TIMESTAMP_NTZ(6),
defined as TIMESTAMP_LTZ(6); restore its type or update columns.csv
```

`columns.csv` declares `TIMESTAMP(6) WITH TIME ZONE`, which describes a cloned timestamp on every
warehouse, but up to 0.9.0a15 cloning created another type on Snowflake. Upgrade, then drop the
cloned tables: the next clone creates and fills them again.

## A generic warehouse is refused before anything is loaded

```text
SCD1_MERGE sales.dwh.orders: text columns treat 'a' and 'A' as equal, so rows with different keys
would overwrite each other; expected them to differ. Give the schema a default collation that
compares text exactly (on MySQL, utf8mb4_0900_bin)
```

etl-craft tries a small work table before it writes to a
[generic warehouse](../connectors/warehouses.md#any-other-database). On MySQL, recreate the schema
with `CREATE SCHEMA dwh COLLATE utf8mb4_0900_bin`: changing the default later leaves existing tables
as they are. The other two refusals name the missing transactions (on MySQL, use InnoDB tables) or
strict mode (`STRICT_TRANS_TABLES` in `sql_mode`).

## MySQL refuses a CREATE_TABLE with a fixed date

```text
CREATE_TABLE sales.dwh.quick: create work table ... failed: OperationalError: (1067, "Invalid
default value for 'seen'")
```

MySQL gives a column made from a date written in the SELECT, such as
`TIMESTAMP '2026-01-31 10:00:00' AS seen`, a zero date as its default, and then refuses that default.
The old table is untouched. Read the date from a table, or use `SETUP_TABLE` with the column
declared in `columns.csv`, and `OVERWRITE_TABLE`.

## A generic warehouse refuses a load rule

```text
load_rules.csv: COLUMN_NAME=amount, PROBLEM=BAD_NUMBER, ACTION=REJECT: a generic warehouse can only
FAIL there, because standard SQL cannot test whether a value converts; write ACTION=FAIL, or clean
the value in the SELECT or the script
```

Set the value to NULL or leave the row out in the SELECT, where you can use the database's own
functions. The [load rule table](../connectors/warehouses.md#any-other-database) lists what each
problem allows.

## A generic warehouse refuses CREATE_TABLE for uploads

```text
CREATE_TABLE sales.dwh.corrections: uploaded rows need a table that is kept on a generic warehouse;
create it with SETUP_TABLE and write it with another action
```

`CREATE_TABLE` makes a new table on every run there. Declare the table in `columns.csv`, create it
with `SETUP_TABLE`, and load it with `APPEND_TABLE`, `OVERWRITE_TABLE` or a merge.

## A generic warehouse does not find the written rows by their key

```text
sales.dwh.people: 2 of 3 written rows were found again by their MERGE_KEY; expected every one; use
key columns whose values the database returns as they are stored
```

A merge into a table with locks writes the values, then stores who wrote them beside each row, which
it finds by the key. The database returned a key that no longer equals the stored one, usually a
`FLOAT`. Nothing was written. Use a whole number, `DECIMAL` or text as the key.

## An operation is not available on a generic warehouse

```text
WAREHOUSE.dev: this operation is not available on a generic warehouse, which is reached with standard
SQL only; use a supported warehouse for it
```

Editing or unlocking one value, its history, cloning, table maintenance and `adopt-target` need a
[supported warehouse](../connectors/warehouses.md). To correct or unlock a row, upload it again, with
`LOCK_LEVEL` `NONE` to release its lock.

## A generic warehouse refuses a value with a backslash

```text
the value 'C:\\in\\orders.csv' has a backslash, which some databases read as an escape inside a text
literal; expected none on a generic warehouse; rename the file or key at its source, or read the value
in a Python task, which binds it
```

`$$event_files`, `$$event_keys` and a text watermark are written into the SELECT. MySQL would read
`\o` in such a text as `o`, and other databases as two characters.

## A landing's target does not exist

```text
sales.land_orders replace_landing sales.raw.orders: the target does not exist; ...
```

`replace_landing` writes rows but never creates their table. Declare its columns in `columns.csv` and
run a `SETUP_TABLE` task for it before the script.

## The daily purge fails on one of the project's warehouses

```text
log/retention maintenance failed: sales.aud_mirror.aud_uploads: expire_snapshots is unsupported by
Postgres; expected a supported Iceberg maintenance dialect; unset this table policy or use Trino
over Iceberg
```

`tables.csv` serves every warehouse the project runs on, and only Trino can apply its
`SNAPSHOT_RETENTION_DAYS` and `ORPHAN_RETENTION_DAYS`. On any other warehouse one such period stops
the whole purge, so no run history expires and the controller tries again every minute. Clear both
columns, and expire snapshots from a maintenance task with a
[script for each warehouse](project-layout.md#warehouse-variants-of-sql-files). `etl-craft doctor`
names every table that has one.

## The warehouse was away

```text
target support_insights.prs.client_alpha_cs_data: the lock stays with attempt:90:a1ac734e..., whose
warehouse statements are not confirmed stopped: ... failed to resolve host 'warehouse'
```

A task that loses its warehouse cannot confirm that its statements stopped, so it ends `FAILED` and
its target stays locked. There is nothing to unlock: once the warehouse answers, the next task that
writes the target confirms the stop and takes the lock over. Meanwhile:

- Retries go on until `RETRIES` is spent, so give important tasks enough of them to outlast the
  outages you expect ([Retries](../guides/running-tasks.md#retries-and-force)).
- `etl-craft run` starts no new run: `a connection test failed, so no run was started`. The
  controller's runs [wait for the warehouse](controller.md#when-the-warehouse-is-away) instead, and
  its log says so for each.
- A task that reads the target by a timestamp window stops before the rows of the lost writer. Its
  log says that the window `is held back by ended source attempt 90`, and its next run reads them.
- An `EVENT_SQL` wait ends `FAILED` after three failed probes in a row. Start its pipeline again, or
  add `FAILED` to its `AUTO_RESTART_CONDITION`.

When the warehouse is back, recover the runs that failed; see
[After a failure](../guides/run-control.md#after-a-failure-recover-the-run-dont-start-a-new-one).

## Another program has the DuckDB file open

```text
load: FAILED — python_scripts/load.py failed: OperationalError: (_duckdb.IOException) IO Error:
Could not set lock on file "/warehouse/sales.duckdb": Conflicting lock is held in /usr/bin/duckdb
(PID 4242) by user analyst. See also https://duckdb.org/docs/current/connect/concurrency
```

DuckDB opens a file for writing in one process at a time. Tasks queue for the file, but a DuckDB
shell, a notebook or a reporting tool is not in that queue. Close the program the message names,
then recover the run. Up to 0.9.0a15, a Python task that an agent runs failed this way in every run
once its target had a registered erasure; upgrade.

## A merge waits for minutes after a crash on Snowflake

A task that was killed in the middle of a merge leaves its transaction open, and the transaction
keeps its lock on the table. The merge of the next try waits for it. Snowflake
[rolls such a transaction back](https://docs.snowflake.com/en/sql-reference/transactions) when it has
been idle for five minutes and blocks another one, and the merge then goes on by itself. To end the
wait sooner, find the transaction with `SHOW TRANSACTIONS` and end it with
`SELECT SYSTEM$ABORT_TRANSACTION(<id>)`, as the user your tasks run as or as an account
administrator.

## The Engine DB server ends an idle transaction

```text
terminating connection due to idle-in-transaction timeout
```

The server limits how long a transaction may wait (`idle_in_transaction_session_timeout`), as
Lakebase and Snowflake Postgres do. Up to 0.9.0a15, `init-db`, `migrate`, `deploy` and cloning held
their lock in a transaction that waited while they worked, so a long one failed as it ended;
upgrade. Its work was already saved: after an `init-db` that failed this way, continue with
`etl-craft migrate`.

## The Engine DB was created by an alpha

```text
error: this Engine DB was created by an etl-craft 0.9.0 alpha (its migrations table is
SCHEMA_MIGRATIONS); Engine DBs from 0.9.0 alphas are not supported: ... Nothing was changed. Create a new, empty Engine DB with
`etl-craft init-db` (or `setup`) and deploy the project to it again; ...
```

Upgrades in place start with 0.9.0; alphas have no upgrade path. Create a new Engine DB and deploy
the project's files to it. Run history stays in the old database, so keep that database if you
still need to read it. See [Setting up and upgrading the Engine DB](engine-db.md).

## After an upgrade, sign-in is refused

```text
error: Engine DB postgresql+psycopg://engine:5432/etl_craft#etl_craft is at migration 0001, this
etl-craft needs 0002; run `etl-craft migrate` as an admin
```

A new package refuses an Engine DB it has not migrated, `login` included. Upgrade in this order:
install the new package, run `etl-craft migrate` (it asks for an administrator's name and
password when no session is valid), then sign in and start the controller, UI and agents. See
[Upgrading etl-craft](operations.md#upgrading-etl-craft).

## After an upgrade, the cloned audit tables drift

```text
source aud_mirror.aud_task_attempts: schema drift: warehouse adds column run_label (VARCHAR);
add it to columns.csv
```

When a release adds a column to an audit table, [cloning](cloning.md) adds it to the warehouse
copy too. A project that declares its copies in `columns.csv` then declares the new column, as
the release notes list it.

## Probes restart a healthy server, or agents exit at start

The controller and UI answer `/health/live` while the process works and `/health/ready` once the
Engine DB is reachable and migrated ([Cluster layouts](cluster.md)). Point liveness probes at
`/health/live`: a liveness probe on `/health/ready` restarts the server whenever the Engine DB is
briefly away. An agent exits when the API does not answer, so start agents after the UI server
reports ready, or let the supervisor restart them.

## The controller has stood still

```text
the controller has stood still for 431 s, expected at most 420; read its last log lines, then restart it
```

`/health/live` answers this with a 503 when the controller's loop hangs, so a liveness probe
restarts it and the next controller takes its runs up again. The limit is five minutes longer than
`Orchestration.Engine_db_outage_seconds`, so an Engine DB outage that the controller is allowed to
wait out never causes it. A warehouse that is away doesn't either. If it comes back, report the last
log lines from before the restart.

## `REJECT_LIMIT` is refused after upgrading

```text
SALES.load_orders: REJECT_LIMIT='50%' in task_parameters.csv was replaced by config/load_rules.csv
```

`REJECT_LIMIT` was removed from `task_parameters.csv` and `--param`. Remove `REJECT_LIMIT` from
`task_parameters.csv`, paste the `load_rules.csv` rows printed by the error into
`config/load_rules.csv`, and deploy. For one-run overrides, pass `--param TASK.ROW_LIMIT=50%`.

## A config file column has an earlier name

```text
IS_NULLABLE is now NULLABLE_FLAG; rename the column
```

The names changed in the last alphas before 0.9.0. Rename the column in the file's first line, as
the message says, and deploy again. In `tasks.csv`, delete the old `TASK_TYPE` column (`INGESTION`
or `ETL`) before you rename `HANDLER` to `TASK_TYPE`. The changelog lists every old and new name,
also those of the Engine DB and of the columns etl-craft adds to warehouse tables, for your own SQL.

## A warehouse table is listed twice

```text
CFG_TABLES lists the same warehouse table more than once: analytics.sales.orders (TABLE_ID 3, 9); ...
```

Two rows name one table, usually once with its catalog and once without. In config files, the
message names the two lines of `tables.csv`: keep one. When direct SQL added the second row, point
the tasks, rules and columns that use it at the first row, and delete it.

## A SQL task fails on a date, long text, or exponent that used to load

With no `config/load_rules.csv` rows, every warehouse enforces the same defaults:

- **Non-ISO date text (`BAD_DATE`):** text values for `DATE` and `TIMESTAMP` columns load only
  as ISO 8601 (`YYYY-MM-DD`). For inputs such as `05/06/2026`, add a `BAD_DATE` rule with
  `DATE_FORMAT` (for example `DD/MM/YYYY`) in `config/load_rules.csv`.
- **Over-long text (`TEXT_TOO_LONG`):** `VARCHAR(N)` lengths declared in `columns.csv` are
  enforced on DuckDB, Iceberg, and Databricks as well as PostgreSQL and Snowflake (for both SQL
  tasks and `task.replace_landing`). Fix the source, widen the column in `columns.csv`, or add a
  `TEXT_TOO_LONG` rule (`TRIM` or `REJECT`) with `ROW_LIMIT`.
- **Exponents, `NaN`/`Infinity`, or 20-digit numbers (`BAD_NUMBER`):** whole-number and decimal
  columns refuse scientific notation (such as `1e5`), `NaN`/`Infinity` (from text or `FLOAT`),
  and values outside `BIGINT` range. Cast or format in the source SELECT, or add a `BAD_NUMBER`
  rule (`REJECT` or `SET_NULL`) with `ROW_LIMIT`.
- **Python task `load_rules.csv` refusals:** `load_rules.csv` on `TASK_TYPE=PYTHON` requires a
  declared landing target (`TARGET_SCHEMA_NAME`/`TARGET_TABLE_NAME` in `tasks.csv`) and active
  columns in `columns.csv`, and refuses `NULL_KEY`/`DUPLICATE_KEY` (landings have no merge key).
  Declare the landing target and columns, or remove the unsupported rule.
