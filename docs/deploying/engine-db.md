# Setting up and upgrading the Engine DB

Run these setup and migration commands on the controller's host; they do not accept `--api`.

`etl-craft setup` checks every connection and then does both steps below, as needed; see
[Checking a deployment](doctor-and-setup.md). This page describes each step on its own.

When project migration files exist, set `Orchestration.Project` or run
`etl-craft --project CODE setup`. Setup without a selected project only handles Engine
DB migrations and refuses project migration files before writing.

## A new Engine DB

Point the `Engine` section of `craft-connector.yml` at an empty database (see
[Engine DB](../connectors/engine-db.md)), then run:

```bash
etl-craft init-db
```

`init-db` creates every table and records the packaged migrations in one transaction under
the `MIGRATE` lock, so a failure leaves neither a partial schema nor a partial migration ledger. It refuses a
database that already has Engine DB tables and names them: use `migrate` for a database that
already holds an Engine DB. `--force` applies the schema anyway, for a database you know is empty
apart from a leftover table.

## Upgrading

Every published version from 0.9.0 on upgrades in place: install the new version and run
`etl-craft migrate`. Every Engine DB starts from the 0.9.0 baseline that `init-db` (or `setup`)
records in `AUD_MIGRATIONS`, with the SHA-256 of the `schema.sql` it applied. An Engine DB
with no baseline entry was created by a development build and is refused, with the remedy:
recreate it with `init-db` and apply the project's config files again.

An Engine DB created by a 0.9.0 alpha (`0.9.0aN`) is not upgraded. `migrate`, `doctor` and every
command that checks the schema refuse it before anything changes, naming the alpha its ledger
shows. Create a new, empty Engine DB with `init-db` (or `setup`) and deploy the project to it;
alpha run history is not migrated.

After installing a new etl-craft version, and whenever your own migrations change, run:

```bash
etl-craft migrate
```

It applies two streams of `*.sql` files, each in filename order:

1. **ENGINE**: the migrations packaged with etl-craft, always first. A new Engine DB created by
   `init-db` already includes them.
2. **PROJECT**: your own migrations, from `--migrations-dir`, else `$ETL_CRAFT_MIGRATIONS_DIR`,
   else `migrations/` in the [project directory](project-layout.md) when that folder exists.

`AUD_MIGRATIONS` records every applied file with the SHA-256 of its content. Each file runs in
its own transaction together with that record, so a failing file changes nothing and stops the
run before any later file. Running `migrate` again applies only what is new.

Before applying anything, `migrate` checks every file it has applied before: a file that was
removed or edited stops the run. Released migrations are never edited; add a new file instead.
Keep your project migrations directory for every later run, since `migrate` needs it for that check.

A packaged ENGINE migration that rebuilds a SQLite config table starts with the header
comment `-- etl-craft: rebuild-metadata`, which runs it inside SQLite's guarded metadata
rebuild. Any other `-- etl-craft:` header is refused, and the marker is refused in PROJECT
migrations.

Name project files `NNNN_short_description.sql` so they sort in the order they must apply. Each
statement runs exactly as written: colons, percent signs and semicolons inside string literals
are safe.

Two `migrate` runs against the same Engine DB never overlap: the second waits for the first, then
finds nothing left to apply.

## Query indexes

The Engine DB indexes pending runs, gate decisions, rule runs, upstream consumption,
interventions and documentation requests on SQLite and PostgreSQL.
It also covers run and consumption retention. The existing attempt-number index already
starts with `TASK_RUN_ID`, so attempt writes gain no additional index to maintain.

Index creation is transactional and can block writes while it builds. Plan an upgrade
window appropriate to the size of the run and audit tables; apply the migration before
starting the controller and UI copies. No rows, results or configuration change.

## Pipeline and task code checks

Pipeline and task codes start with an ASCII letter and contain only letters, digits and
underscores, at most 128 characters. Before the code-check migration applies, `migrate` lists
all codes that break this rule, including inactive rows. Rename them and run `migrate` again.

PostgreSQL adds and validates named check constraints. SQLite rebuilds the metadata tables in
one transaction, preserving ids, identity counters, dependencies, audit rows, indexes and
triggers, and checking foreign-key references before commit. It restores foreign-key enforcement
on both success and failure. A SQLite metadata table with extra project columns is refused
before rebuilding: move their values into a project table and remove the extra columns first.

## Run backfill constraint

PostgreSQL reports advisory-lock contention as a lock timeout. Other connection failures
report an Engine DB error naming the lock; check connectivity and authentication before retrying.

## Run identity and attempt history

Each run has a unique `RUN_KEY` per pipeline, a checked `TRIGGER_TYPE`, nullable owner, lease
and configuration fingerprint fields, and `OUTPUT_REVISION` starting at 1. Command-created runs receive `manual:<uuid>`, `backfill:<date>:<uuid>` or `stand-in:<uuid>`
keys. Engine inserts default to a generated manual key and `MANUAL`; other trigger kinds
are supplied explicitly by the engine.

`AUD_TASK_ATTEMPTS` stores attempt identities, lifecycle timestamps, ownership, process details,
counts and logs. `FAILURE_CLASS`, `FAILURE_SOURCE`, `FAILURE_CODE` and `RETRY_ON` hold the
attempt's original failure evidence and effective retry policy; they are written with the
outcome and remain immutable afterwards. `FAILURE_CLASS` is meaningful only for failed outcomes
(`FAILED`, `LOST`, `TIMED_OUT`): the column keeps `NOT NULL DEFAULT 'UNKNOWN'` in storage for
additive schema compatibility, and API, CLI, catalog and condition readers treat non-failed
attempts as having no failure class (`null` in JSON). Skipped tasks have summaries without an
execution attempt.
There can be only one queued, claimed or running attempt per task run.

`AUD_GATE_DECISIONS` holds a downstream run or attempt's admission decision, exactly one dependency,
selected upstream identities and revision, result, reason and decision time. Consumption records
start at revision 1; dependency `CONSUME_REPAIRS_FLAG` flags default to `Y`. The schema reference lists
all fields and constraints. Execution writes immutable attempts and updates their task summaries atomically. Run and
  attempt supervisors renew ownership leases; reconciliation fences expired attempts as `LOST`.
`SYS_GATE_WAITS` retains each run’s pipeline or task gate polling budget across restarts.
`TASK_ID` is NULL for pipeline admission; `FIRST_CHECKED_AT`, `NEXT_CHECK_AT`, `CHECK_COUNT` and
`WAIT_UNTIL` track the original budget. Settled gates clear `NEXT_CHECK_AT`. Waiting gates
occupy no task agents. See [gate waits and dispatch](controller.md#gate-waits-and-dispatch).

Admission records the selected upstream identities and revisions in `AUD_GATE_DECISIONS`,
and successful downstream work consumes only its recorded satisfied decisions.

`REPAIR_PENDING_FLAG` on a pipeline run is set when the run is reopened; successful publication
increments `OUTPUT_REVISION` once and clears it.

## Actors and write guards

Every action and metadata change is attributed to its actor.

The CLI resolves its actor once from a registered account's session or `ETL_CRAFT_TOKEN`.
Account names must be non-empty, contain no control characters and fit 128 characters.
Use `etl-craft setup` and `etl-craft login` for people; provision a SERVICE account and
store its token in your CI secret manager for automation. See [account security](security.md).
Library callers scope their actor explicitly with `etl_craft.core.actor.acting_as(actor)`.

A run records its starter, and its ending actor: system finalization, or the person marking or
cancelling it. Pauses, resumes, interventions and attempts record their actor kind too.

`AUD_ACTIONS` contains one immutable request per state-changing command. `OUTCOME = REQUESTED`
means the action was to request work, whether the flow subsequently runs or is refused. Its
start and end timestamps describe recording that request, and `EXIT_CODE` remains empty. No
completion update is required: run and attempt tables hold execution outcomes. Sensitive argument
names are masked before recording. Read-only commands, including `audit`, make no audit writes.
Catalog generation also appends an immutable completion row: `SUCCESS` or `FAILURE`,
with an exit code and the same start timestamp and arguments as its request. The request row
is never updated. This applies to manual and controller-scheduled catalog builds.

For an empty or older database, initialization or migration records its request after the audit
table becomes available.

### Configuration history

All `CFG_` tables require one primary-key column and non-null `CREATED_BY`, `CREATED_AT`,
`UPDATED_BY`, `UPDATED_AT` and `ACTIVE_FLAG`. Actor/date types and the `Y`/`N` active values
are checked for project tables too.

Stop running Engine DB writers during this schema upgrade and resume them after migration
succeeds. Before upgrading, bring custom `CFG_` tables into this contract using the previous etl-craft
version. The upgrade refuses incomplete custom tables rather than guessing their key or types.
On SQLite, extra columns on rebuilt core config tables are refused before rebuilding; move
their values into project tables first. Migrations are transactional per file: `0025` may
commit its safe token date rename before a refused `0026`, and retry resumes at `0026`.

Every change to a `CFG_` row is a version in that table's history table, `AUD_<table>_HISTORY`
(`AUD_CFG_PIPELINES_HISTORY`, `AUD_CFG_TASKS_HISTORY` and so on), in the slowly changing
dimension type 4 pattern: the `CFG_` table holds the current rows, the history table every
version. A version holds each non-secret column of the row, typed as in the `CFG_` table: its values
after an insert or update, or its values when deleted. With them are:

| Column | Holds |
|---|---|
| `CHANGE_ID` | the change's place in the order of every change, across the tables |
| `VALID_FROM`, `VALID_TO` | when the version held: from its change until the next one; `VALID_TO` is 9999-12-31 while it still holds, and a deletion's version holds for no time at all |
| `CURRENT_FLAG` | `Y` for the version that holds now; `N` for the rest and for a deletion |
| `OPERATION` | `INSERT`, `UPDATE` or `DELETE` |
| `CHANGED_BY`, `CHANGED_BY_TYPE` | who made the change |
| `MIGRATION` | the project migration's filename, or `config@<revision>` for `etl-craft deploy` |

A version never changes, except that the next change closes it: its `VALID_TO` is set and its
`CURRENT_FLAG` becomes `N`. The Engine DB refuses every other update and every delete, except by
retention. Plain SQL answers what a row held and when:

```sql
-- The SALES_MART pipeline as it stood on the morning of 1 October
SELECT RUN_SCHEDULE, SLA_HOURS, ACTIVE_FLAG, CHANGED_BY, MIGRATION
FROM AUD_CFG_PIPELINES_HISTORY
WHERE PIPELINE_CODE = 'SALES_MART'
  AND VALID_FROM <= '2026-10-01 08:00:00+00' AND '2026-10-01 08:00:00+00' < VALID_TO;

-- Every version of it, oldest first
SELECT VALID_FROM, VALID_TO, OPERATION, CHANGED_BY, RUN_SCHEDULE, SLA_HOURS
FROM AUD_CFG_PIPELINES_HISTORY
WHERE PIPELINE_CODE = 'SALES_MART'
ORDER BY CHANGE_ID;
```

Changes to runs are kept apart from these. `AUD_RUN_INTERVENTIONS` records every change an
operator makes to a run (a task or run marked, cancelled, reopened, reset or rerun, a stand-in
run, a gate bypassed) with the status it held before, and `AUD_ACTIONS` records every command
that changes anything, from the command line or the API, with its actor and arguments.

`AUD_METADATA_CHANGES` is a view over the history tables: one row per change, with the row's
values before and after as JSON, which `etl-craft audit` reads. A column a project migration adds
to a `CFG_` table is added to its history table as the migration runs, and a project-created
`CFG_` table gets a history table of its own. Project-created `CFG_`, `AUD_` and `SYS_` tables receive
write guards as their DDL runs. Make metadata changes in the
project's [configuration files](../guides/configuration-files.md) and run
`etl-craft deploy`, or in a new project migration and run `etl-craft migrate`.

A plain connection cannot write `CFG_`, `AUD_` or `SYS_` tables. PostgreSQL requires the engine's
transaction-local actor marker, including for `TRUNCATE`. SQLite requires functions registered
on engine connections; the SQLite shell or a BI tool instead reports `no such function:
etl_craft_actor` (or the corresponding actor-kind function). `CREATED_BY` and `UPDATED_BY` are
stamped with the actor. Interventions, actions, metadata changes, consumption and gate decisions
are append-only; terminal attempts cannot be changed. Only the actor-scoped retention operation may expire eligible history.

### PostgreSQL privileges

The marker guards prevent accidental edits. A database owner or a login that can set the marker
can bypass them; database privileges are the access boundary. Review the suggested grants:

```bash
etl-craft setup --print-grants
```

This prints SQL and executes nothing. Use a DDL owner for schema creation and migrations, a
separate engine login for DML, and a read-only role for people. Transfer existing table and
sequence ownership to the owner role, and remove other write grants. Default privileges must be
set for the role that creates tables. `doctor` reports explicit `INSERT`, `UPDATE`, `DELETE` and
`TRUNCATE` grants reaching other ordinary logins or `PUBLIC`, including inherited roles, with the exact
`REVOKE` against the role holding the grant.
Owners and administrators retain their administrative authority; keep those credentials separate.

### SQLite file access

Restrict the Engine DB file and its containing directory to the deployment account. `doctor`
warns when the file is writable by group or others and suggests `chmod go-w`. Filesystem access
is the boundary: anyone who can replace the file or its triggers can bypass the connection guard.

`SYS_TARGETS` records each warehouse target's published change-hash version and its recomputation
time, and the fingerprint of the statement behind each view. Its key is the target's resolved catalog, schema and table (`TARGET_CATALOG_NAME`,
`TARGET_SCHEMA_NAME`, `TARGET_TABLE_NAME`), and target locks use the same resolved identity. A
target named with or without its catalog therefore shares one lock and one record.
Business-rule flags in `AUD_BUSINESS_RULE_FLAGS` use the same components.

Run admission stores `METADATA_VERSION` and `METADATA_SNAPSHOT`, plus `BUNDLE_ID` when
artifact storage is configured. `AUD_PROJECT_BUNDLES` holds immutable manifests, publication
actors, and `PUBLISHED_PART` (`BOTH`, `CODE`, or `CONNECTOR`; pre-migration `NULL` rows mean
`BOTH`, code and connector). See [pinned project bundles](project-bundles.md) for storage and
upgrade behaviour.

## Keep the Engine DB close

Run the API, UI and controller in the same region as the Engine DB, managed or not. They call it
constantly: starting one task takes about 55 calls, and a whole task about 400. Measured with the same
project:

| One call takes | What happens |
|---|---|
| 1 ms, in the same region | nobody notices |
| 15 to 26 ms, in a region nearby | everything works; each task starts about 2 seconds later, and an agent now and then logs that it repeats a heartbeat |
| 82 ms, in a region far away | not usable: a task of 13 seconds takes over a minute, agents lose contact with the API and attempts end `LOST` |

`etl-craft doctor` measures one call from the host it runs on, and warns at 20 ms.

Agents only talk to the API, so they can run elsewhere, for example next to the warehouse.

## Managed PostgreSQL on Snowflake and Databricks

Set `Engine.<profile>.Managed_provider` to `SNOWFLAKE` or `DATABRICKS`. Omission means
`NONE`, preserving ordinary PostgreSQL and SQLite profiles. Managed engines use the same
PostgreSQL schema, migrations, process reservations, leases and recovery paths. They require
`Auth_mode: OAUTH` and `sslmode=require`, `verify-ca` or `verify-full` on both `Jdbc_url` and
`Listen_jdbc_url` when supplied. Prefer `verify-full` with the provider's trusted certificate.
The connection addresses must name the same Engine DB.

Existing `Client_id`, `Secret` (a variable name), `Token_url` and optional `Scope` authenticate
the issuing platform. Each new PostgreSQL connection obtains a fresh database token; pooled
connections recycle after ten minutes. Long-lived authenticated sessions do not need a new
password until they reconnect. Provider errors identify the profile without repeating token
responses or secrets. Credential requests refuse redirects.

For **Databricks Lakebase**, set `Workspace_url` to the workspace HTTPS origin and `Endpoint`
to `projects/<project>/branches/<branch>/endpoints/<endpoint>`. Set `Token_url` to the workspace's
`/oidc/v1/token` endpoint and `Scope: all-apis`. The client-credentials exchange uses HTTP Basic
authentication; its workspace token is exchanged at `/api/2.0/postgres/credentials` for the
Postgres password. Provision a Lakebase OAuth database role for the service principal named by
`User`, with permission to use the endpoint and maintain the Engine DB schema. See the
[Databricks API connection guide](https://docs.databricks.com/aws/en/oltp/projects/external-apps-manual-api).
No Databricks SDK is required for this flow.

For **Snowflake Postgres**, install `etl-craft[snowflake]` and set `Account` to the Snowflake
account identifier and `Instance` to the Postgres instance name. `Token_url`, `Client_id`,
`Secret` and `Scope` configure an OAuth client-credentials issuer accepted by the Snowflake
account. The optional Snowflake driver presents that platform token, then executes
`GENERATE_POSTGRES_ACCESS_TOKEN_FOR_USER(instance, user)` with bound arguments. The returned
15-minute token becomes the PostgreSQL password. Enable Snowflake authorization on the
instance, map the Postgres `User` to the issuing Snowflake identity, and grant instance access.
The Snowflake platform OAuth token itself is **not** a Postgres password. See
[Snowflake Postgres token authentication](https://docs.snowflake.com/en/user-guide/snowflake-postgres/postgres-token-auth).

Leave cloning off and let the platform share the audit tables: a Databricks warehouse reads them
live, and Snowflake mirrors them. [Cloning](cloning.md#let-the-platform-share-the-tables-when-it-can)
has the steps. With `DATABRICKS`, `Cloning.Enabled: true` fails configuration validation and
`doctor`. With `SNOWFLAKE` you can turn it on, for an instance that cannot be mirrored. The
managed-provider choice and issuer credentials remain host-local when projects use published
bundles.

Complete examples are in [Lakebase](../examples/lakebase-engine.yml) and
[Snowflake Postgres](../examples/snowflake-postgres-engine.yml). Standard
[setup and migration commands](doctor-and-setup.md) apply; etl-craft does not provision cloud
instances, roles or network policies.

For live acceptance, set `ETL_CRAFT_TEST_DATABRICKS_ENGINE_CONFIG` or
`ETL_CRAFT_TEST_SNOWFLAKE_ENGINE_CONFIG` to an absolute configuration path for the managed
Engine DB. The tests create and drop a unique schema, so use a dedicated acceptance database
with schema-creation permission. They run `init-db`, `migrate`, a Python task, process loss
after reservation and a child exit after committing its outcome. Run the affected cloud
marker with `-k managed_engine_db`; missing configuration is reported as unavailable.
Cloud lifecycle commands allow up to 15 minutes for the schema and audit catalog round trips,
within a 20-minute test deadline. The local procedure retains its 30-second command limit.

## Retaining project history

Retention is opt-in and administered on the host. Add `Retention` after the other sections
of `craft-connector.yml`; each period is an integer from 1 to 36500 days. An omitted period
keeps that category forever. See the [complete example](../examples/retention.yml).

```yaml
Retention:
  Run_history_days: 90
  Attempt_log_days: 30
  Consumption_days: 90
  Interventions_days: 365
  Config_history_days: 365
  Daily_at: "03:00"
```

An administrator can inspect and purge one selected project through the same operation on
its host or through `--api`:

```bash
etl-craft --project default purge --dry-run --format json
etl-craft --project default purge
```

`--dry-run` reports a read-only snapshot of currently removable rows and eligible logs. It
writes request/completion audit records but changes no history or files. Parents still blocked
by their children are absent from its counts; a real purge makes repeated passes as children
are removed. Concurrent work can also change eligibility after the snapshot. The real result
reports rows actually removed. Each history batch deletes at most 10,000 rows and commits its
row count and actor to `AUD_ACTIONS` in the same transaction. PostgreSQL uses bounded
candidate arrays for indexed deletion and correlated ownership/reference probes. Exact dry-run
counts visit the complete eligible category as an explicit maintenance operation.

Only terminal, old project-owned history is eligible. Live work, retained gate decisions,
recorded consumption and incoming references prevent parent deletion. Current metadata,
checkpoints, consumed event keys/files, active business-rule results, bundles and the latest
scheduled run cursor remain. So does the last successful run of every active task with
[`PIPELINE_RUN_ID_FILTER=SINCE_LAST_SUCCESS`](../guides/sql-tasks.md#which-runs-rows-to-read), from
which its next run reads on. A pause's record stays as long as the task run it ended.
This can deliberately retain an old run's skeleton. Unscoped
account, token, pool and other deployment history is outside a project purge. Set the separate
consumption and intervention periods when those retained records would otherwise pin history.

Attempt logs expire separately from run history. Until their configured period expires, log
content pins its attempt. Purge retires stored tails/chunks and commits removal evidence plus
pending file work before unlinking a canonical file beneath `Orchestration.Log_dir`. A retained
attempt's log endpoint then shows `removed by retention on <date>`. A missing file during an
ordinary read remains an error. Symlinks and noncanonical paths are refused. Rerunning purge
completes committed cleanup after a crash, including when the period has since been disabled;
no shared artifact or bundle bytes are deleted. Current agents store shared chunks in the
Engine DB; external `Logs.Store` transport belongs to S6.B and is not configured by this change.

`Daily_at` is optional, quoted 24-hour `HH:MM`. The leader checks each project's time
zone and runs maintenance in a background worker, so purges do not stop lease renewal. A
successful manual purge also satisfies that day's schedule. Completion survives controller
restarts; a failed or interrupted day retries, without replaying every missed day. Periods are
host-controlled and are not accepted from developer publications. `setup` shows recommended
periods for a newly created Engine DB; it never rewrites the team-owned YAML. `doctor` reports
when PostgreSQL history is configured to be kept forever.

To archive eligible history before removing it, create a dedicated schema in the configured
warehouse and select it explicitly:

```bash
etl-craft --project default purge --archive-to history --dry-run
etl-craft --project default purge --archive-to history
```

The schema must differ from the working/mirror schema and the Engine DB schema. Archive tables
keep the source `AUD_` names and columns, adding `EC_ARCHIVE_ENGINE_ID`,
`EC_ARCHIVE_ROW_SHA256` and `EC_ARCHIVE_SCHEMA_VERSION`. An Engine DB identity separates
otherwise identical integer keys from different deployments. Changed source rows produce new
immutable content versions; existing versions are never overwritten. Dates, timestamps,
integers and booleans remain native; unconstrained numerics, JSON and binary values use exact
text representations to avoid warehouse coercion. Added source columns are added to the archive;
incompatible existing types fail with exit code 30 (`ArchiveError`).

Each bounded snapshot is committed to `SYS_PENDING_ARCHIVES` before warehouse writes. Purge
reads back and compares every archived value, then locks and revalidates the source and its
owning run before deleting. Source deletion and the batch's `AUD_ACTIONS` counts commit together.
Rows changed during the copy remain in the Engine DB and appear in `retained_changed`. Ancestor
rows are archived as context even when references retain them in the Engine DB. A dry run
creates no archive tables or pending snapshots.

After an interruption, rerun the same command against the original warehouse and schema. Pending
work blocks plain purge and destination changes, even if its retention period was disabled.
Verified rows already delivered are reused. Attempt tails and shared chunks are archived before
retirement; local full log files are removed only after that decision commits. Full file bytes
are not copied to the warehouse. Daily maintenance uses plain purge; pending archives require an
explicit `--archive-to` retry before daily maintenance can continue.

### Warehouse auxiliary retention

Set optional periods on the intended rows of `config/tables.csv`, then run `deploy`:

| Column | Whole days | What it expires |
|---|---|---|
| `REJECT_RETENTION_DAYS` | 1–36500 | Old rows of `<target>__rejects`, using ingestion `EC_CREATED_AT` and this project's pipeline IDs |
| `SNAPSHOT_RETENTION_DAYS` | 7–36500 | Old Iceberg snapshots and files no longer needed by retained snapshots |
| `ORPHAN_RETENTION_DAYS` | 7–36500 | Old files not referenced by Iceberg metadata |

The same daily purge handles these policies when `Retention.Daily_at` is configured; otherwise
run purge manually. An empty cell is SQL `NULL`, meaning forever; older CSV headers may omit
all three columns.
Policies apply to registered table rows, including retired metadata, until cleared. Setup shows
recommended values (rejects 30 days, supported Iceberg maintenance 7 days); doctor reports
unset applicable lifetimes and unsupported maintenance policies. Neither edits team-owned files.

`purge --dry-run` also reports the eligible warehouse reject count and planned maintenance
operations without issuing warehouse writes. Rejects with recent ingestion times remain even
when their business dates are decades old. Another project's rejects remain untouched. The
target and its reject object share mutation exclusion with managed SQL writers; registered
business objects cannot be treated as reject ledgers. Schema, ownership and supported-policy
checks run before Engine history cleanup, then ownership is rechecked under the target locks.

The package currently implements file maintenance through Trino's
[`expire_snapshots` and `remove_orphan_files`](https://trino.io/docs/current/connector/iceberg.html#expire_snapshots).
It leaves the provider's retention floors in force: a catalog may require longer than seven
days, in which case increase the table period. Unsupported dialects refuse configured snapshot
or orphan policies; they do not silently skip them. Current snapshots and their referenced
files remain under the provider's protection, regardless of the business rows' age. These
operations never execute a target-row DELETE. Procedure keys in the result's `counts`, such
as `catalog.schema.table:expire_snapshots`, count operations, not estimated deleted files.

Admission records the intended row counts and periods in `AUD_ACTIONS` before warehouse writes;
acknowledged commits get a separate success record. A killed process can leave an unacknowledged
request rather than a fabricated success count. Rerunning purge safely repeats the predicate or
provider maintenance; earlier committed work remains committed if a later provider operation
fails. No Engine DB transaction stays open during warehouse maintenance.

Cloned mirrors are complete replacements of their source snapshot, rather than an independent
history ledger. Engine history retention bounds their historical content when the next clone
refreshes them; current metadata and active business-rule findings remain. They have no separate
row-age deletion policy. Immutable archive content is preserved. Target business rows are never
subject to purge.

The manual/release volume gate is deliberately outside ordinary test discovery:

```bash
ETL_CRAFT_REQUIRE_SERVICES=1 uv run pytest -q tests/acceptance/retention_volume.py
```

It purges one million PostgreSQL attempts within five minutes and finishes a real pipeline
while the first deletion transaction is still open.

## Incremental warehouse mirrors

Enable `Cloning` for a warehouse profile whose schema already exists. `Scope` remains `CFG`,
`AUD`, `ALL` or `NONE`; team-owned config tables and credential columns are excluded as before.
The controller checks its existing maintenance loop for due projects. `Every_minutes` defaults
to 15 (1–525600 whole minutes). It uses each project's latest approved connection definitions;
without a bundle, only the controller's own project can use its local connector. Start a
controller for periodic clones; standalone `run` never clones during finalization.
`etl-craft clone` still requests an immediate clone.

```yaml
Cloning:
  Enabled: true
  Scope: ALL
  Every_minutes: 15
  Lock_wait_seconds: 60
```

One clone holds the existing Engine DB clone lock. Missed schedule ticks coalesce into one
cycle; they never form a backlog. A manual request covered by a cycle that finishes while it
waits also coalesces. `Lock_wait_seconds` defaults to 60 (1–3600 whole seconds). On expiry the
cycle skips, logging the lock, configured wait and next-cycle remedy, and recording the skip in
`AUD_ACTIONS`. A clone failure leaves run outcomes unchanged and is retried at the next cycle;
manual clone failures name the source table, mirror and recovery action.

The first clone after upgrading does a full copy of each selected table, preserving existing
mirror objects and views. Before a full copy, PostgreSQL waits up to 15 seconds for in-flight
writers on the source table, then releases the lock before reading rows. Config tables
continue to refresh in full. Subsequent audit copies read and upsert only changed primary keys,
in bounded batches. Mutable audit rows gain
`UPDATED_AT`: transitions and other engine writes are stamped by database triggers. Existing
SQLite rows backfill to the UTC epoch; PostgreSQL backfills to upgrade transaction time. Both
are covered by the mandatory first full copy. Append-only rows need no update timestamp.

`SYS_CLONE_TABLES` stores the destination/table baseline checkpoint; `SYS_CLONE_CHANGES` stores
pending primary keys with opaque versions. A full copy records its baseline version, so an
upgraded mirror with an older checkpoint is copied in full once. Both tables are internal and
excluded from mirrors.
Gate waits use their existing unique run/task/kind identity, including a NULL task for a
pipeline-level wait. Clone timestamps are excluded from metadata-history JSON.
Changes are recorded in the source transaction, including insertions and retention deletions.
A version is acknowledged only after its mirror commit. A concurrent update replaces that
version, so acknowledging the older copy cannot discard it. A long transaction that commits
later remains pending even when its timestamp or primary key precedes a completed cycle.
There is no finite overlap window that could silently miss such a transaction.

A crash between warehouse commit and acknowledgement replays an idempotent key replacement;
no new row identity is allocated in the mirror. Source purges delete those exact mirror keys on
the next clone. Retention's active/history protections therefore also govern the mirror: age
alone does not remove a source row that S6.A retains. Dropping a mirror or adding source columns
requires a new full baseline. Tables are never dropped by cloning. Removed source columns stay
in the mirror and are NULL on rows subsequently refreshed.

On Lakebase, cloning is refused: a Databricks warehouse
[reads the audit tables live](cloning.md#databricks-lakebase).
