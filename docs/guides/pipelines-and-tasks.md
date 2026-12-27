# Pipelines and tasks

A pipeline is rows in the Engine DB's `CFG_` tables. Your team keeps them in
[configuration files](configuration-files.md), one CSV file per table, and
`etl-craft deploy` merges them into the Engine DB; [configuration
migrations](configuration-migrations.md) write the same rows with SQL. Review the change like
code, then check the rows with [`validate`](validating.md). Plain SQL connections cannot edit
these rows; each change records its actor and before/after values. See also
[Engine DB setup and upgrades](../deploying/engine-db.md).

```mermaid
flowchart LR
    P[CFG_PIPELINES] --> T[CFG_TASKS]
    T --> TP[CFG_TASK_PARAMETERS]
    T --> BR[CFG_BUSINESS_RULES]
```

Set `RUN_CONDITION` on task rows and `START_CONDITION` on pipeline rows to define
[execution dependencies](dependencies.md).

Every `CFG_` row has `ACTIVE_FLAG` (`Y` or `N`): setting it to `N` retires the row without
deleting it, and only active rows are read. Codes are unique among active rows, so a retired
pipeline's code can be used again. `CREATED_BY`, `CREATE_DATE`, `UPDATED_BY` and `UPDATED_DATE`
are kept by database triggers, with the actor as the creator and updater.

The demo's [`metadata/demo.sql`](https://github.com/etl-craft/etl-craft/blob/main/examples/demo/metadata/demo.sql)
writes five pipelines this way, and runs as written on SQLite and PostgreSQL.

## `CFG_PIPELINES`

| Column | Holds |
|---|---|
| `PIPELINE_CODE` | the pipeline's code: one ASCII letter followed by letters, digits or `_`, at most 128 characters. It names the pipeline in every command and log folder |
| `PIPELINE_NAME` | a readable name |
| `DESCRIPTION` | what the pipeline is for; the [catalog](catalog.md) leads its page with it |
| `RUN_SCHEDULE` | a five-field cron expression or supported macro for the controller (see [Schedules](../deploying/controller.md#schedules-and-logical-dates)) |
| `SCHEDULE_TIMEZONE` | nullable IANA timezone; NULL uses `Orchestration.Timezone` (default `UTC`) |
| `SCHEDULE_START_DATE` | nullable local date to begin scheduling; NULL uses the creation timestamp |
| `CATCHUP` | controller: `Y` queues bounded missed ticks; `N` (default) queues only the latest; older missed ticks start nothing and leave no run |
| `MAX_CATCHUP_RUNS` | positive whole number, default 1; maximum retained ticks with catch-up enabled |
| `OVERLAP_POLICY` | controller: `SKIP` (default) starts nothing for a tick due while work is pending and leaves no run; `QUEUE` retains them |
| `AUTO_RESTART_CONDITION` | what may start the pipeline on its own: `SCHEDULE` (default: its `RUN_SCHEDULE`), `NONE` (only a person or a trigger starts it), and run endings `SUCCESS`, `SKIPPED`, `FAILURE` or `ALWAYS` (all three), joined with `|`, for example `SCHEDULE|SUCCESS`. A cancelled run never restarts. The environment's `Orchestration.Allowed_auto_restarts` decides what may start there. The controller starts the next run (trigger kind `RESTART`, run key `restart:<previous run id>`) at least 15 seconds after the previous one ended, when no run is active and the pipeline is not paused; see [Restarting a pipeline](event-waits.md#restarting-a-pipeline) |
| `SLA_IN_HOURS` | how long a run may take; each run is marked `MET` or `BREACHED` (see [Running a pipeline](running-pipelines.md#sla)) |
| `REFRESH_TYPE` | `FULL` or `INCREMENTAL`; SQL tasks read it through [`$$pipeline_run_id_filter`](sql-tasks.md) |
| `PIPELINE_PARAMETERS` | a JSON object of pipeline tags (below) |
| `COMMIT_POSITIONS` | `TASK` (default) or `RUN`: when the source positions the pipeline's tasks reach are committed (see [Commit positions](#commit-positions)) |

`PIPELINE_PARAMETERS` accepts one key, a list of strings:

| Key | Value |
|---|---|
| `TAGS` | labels for the pipeline, such as `["sales", "daily"]` |

Wrong types and unknown keys fail
`validate` and are refused by `deploy`; remove an unknown key or use an allowed one.
The pipeline's `CATCHUP` and `MAX_CATCHUP_RUNS` columns control schedule catch-up.

### Pipeline tag values

`PIPELINE_PARAMETERS.TAGS` is a JSON list of at most 20 unique strings. Each string has 1 to 64
lowercase ASCII letters, digits, `-`, `_` or `:`. For example,
`{"TAGS": ["team:sales", "tier:gold"]}`. Tags are never trimmed or case-folded: `Sales` fails.
`validate` names each invalid value, its rule and its remedy; `deploy` refuses the whole
change. Tags label pipelines and do not change their execution order or permissions.
See [tag filters](inspecting.md#filter-by-tags) and [group controls](run-control.md#pause-or-resume-a-tagged-group).

### Commit positions

A task records how far it read a source:

- an `INGESTION` Python script returns an offset;
- an [event wait](event-waits.md) consumes event keys and matched files;
- a SQL task with `WATERMARK_COLUMN` stores its [watermark](sql-tasks.md#sql-watermarks).

With `COMMIT_POSITIONS=TASK` (the default), each position is committed when its task succeeds.
When a later task of the same run fails, for example the merge after the landing, the position
has already moved, and the next run starts after it.

With `COMMIT_POSITIONS=RUN`, a task that succeeds records its position, but the position is
held until the run ends `SUCCESS` or `SKIPPED`. That ending commits every held position in the
same transaction as the run's status and SLA:

- a run that ends `FAILED` or `CANCELLED` commits none of its positions. The next run,
  scheduled, restarted or started by hand, reads from the last committed position, so it reads
  the failed run's range again;
- recovering the failed run before another run commits finishes its own batch, and its
  successful ending commits its positions;
- once another run has committed past them, recovering the failed run is refused, naming that
  run;
- a source is read at least once. `SCD1_MERGE` and `SCD2_MERGE` absorb a row read twice. An
  `APPEND_TABLE` task appends it again, so `validate` warns about an `APPEND_TABLE` task in
  a `RUN` pipeline, unless it is a delete-and-load: a `DELETE_ROWS` task on the same target runs
  first, reached through plain `.SUCCESS` conditions within the pipeline, so the next run
  deletes the failed run's rows before it appends them again. A condition such as `.FINISHED`
  may run the append without the delete, and the warning stays.

Later tasks read what the run landed by run, through `$$pipeline_run_id_filter`. Each task chooses
[which runs' rows](sql-tasks.md#which-runs-rows-to-read) that is, so there are four combinations:

| `COMMIT_POSITIONS` | `PIPELINE_RUN_ID_FILTER` | After a run that failed |
|---|---|---|
| `TASK` | `true` | The next run starts after the failed run's rows. Recover the failed run before the next one starts: only it processes them. |
| `TASK` | `SINCE_LAST_SUCCESS` | The next run lands what is new and also processes what the failed run landed. The landing table must keep those rows: an `APPEND_TABLE` or a merge does, an `OVERWRITE_TABLE` or [`task.replace_landing`](python-scripts.md#repeatable-landing-batches) does not. |
| `RUN` | `true` | The next run reads the source range again. That is enough while every later task reads a table that each run fills again. A merge, though, leaves the rows that the failed run already merged as they are, under that run's ID, and a task that reads the merged table misses them. `validate` warns about such a task; give it `SINCE_LAST_SUCCESS`. |
| `RUN` | `SINCE_LAST_SUCCESS` | The next run reads the range again and also processes what the failed run merged. |

With `SINCE_LAST_SUCCESS` a row may be processed twice, but none is left behind.

Held positions are kept in `AUD_HELD_POSITIONS`, one row per offset, event key or file, with the
run and task run that reached them. The run page lists them, with their task, kind and value,
under one of three headings:

- "Source positions held until the run succeeds" while the run has not ended;
- "Source positions committed" once it ends `SUCCESS` or `SKIPPED`;
- "Source positions not committed" once it ends `FAILED` or `CANCELLED`: the next run reads
  that range again.

The single-run API read ([`GET /runs/{run_id}`](../deploying/http-api.md)) returns them as
`held_positions` and `positions_state` (`HELD`, `COMMITTED` or `NOT_COMMITTED`).

## `CFG_TASKS`

| Column | Holds |
|---|---|
| `PIPELINE_ID` | the pipeline the task belongs to |
| `TASK_CODE` | the task's code, unique in its pipeline: one ASCII letter followed by letters, digits or `_`, at most 128 characters |
| `TASK_TYPE` | `INGESTION` (it brings data in) or `ETL` (it works on data already in); shown by `steps` and the catalog |
| `HANDLER` | what runs the task (below) |
| `RUN_CONDITION` | Expression that makes this task ready. A blank condition makes it ready when its run starts. See [Run conditions](dependencies.md). |

| `HANDLER` | Runs | Guide |
|---|---|---|
| `SQL` | one read-only SELECT, wrapped by the engine in one of nine actions | [SQL tasks](sql-tasks.md) |
| `SQL_SCRIPT` | unmanaged SQL from `sql_scripts/` | [SQL scripts](sql-scripts.md) |
| `PYTHON` | Python code from `python_scripts/` | [Python scripts](python-scripts.md) |
| `BUSINESS_RULES` | the task's rows of `CFG_BUSINESS_RULES`, flagging the rows that break them | [Business rules](business-rules.md) |
| `EVENT_WAIT` | a durable file or warehouse-row condition without an agent slot | [Event waits](event-waits.md) |
| `ALERT` | a message through a project channel when an event it names happens | [Alerts](alerts.md) |
| `RUN_PIPELINE` | starts a child pipeline; controller-held WAIT or DETACH at QUEUED admission | [Pipeline triggers](pipeline-triggers.md) |

A task's optional `TARGET_TABLE_ID` references `CFG_TABLES`. `TARGET_ACTIVE_FLAG` defaults to `Y`;
`N` preserves the reference while disabling the derived `TARGET_OBJECT` setting. Config files
use separate `TARGET_CATALOG_NAME`, `TARGET_SCHEMA_NAME` and `TARGET_TABLE_NAME` fields.

## `CFG_TASK_PARAMETERS`

A task's settings are name and value rows, one per `PARAMETER_NAME` among its active rows. Each
handler's guide lists the ones it reads. Every task may also set:

| Parameter | Value |
|---|---|
| `TASK_TIMEOUT_SECONDS` | the task's time limit, overriding `Orchestration.Task_timeout_seconds`; `0` for none |
| `RETRY_ON` | `NONE`, `TRANSIENT`, `TRANSIENT_AND_UNKNOWN` or `ANY`; utility Python and `SQL_SCRIPT` default to `NONE`; other tasks use `Orchestration.Retry_on` (default `TRANSIENT`) |
| `RETRIES` | additional local attempts; defaults to `Orchestration.Retries`, or `0` |
| `RETRY_DELAY_SECONDS` | first retry delay in seconds; default `60`, `0` for immediate |
| `RETRY_BACKOFF` | finite multiplier of at least `1`; default `2.0`, delay capped at `3600` seconds |
| `DOCUMENTATION` | what the task does; kept in versions by [`docs-version`](lineage.md) and shown in the catalog |

Python tasks also require `SCRIPT_KIND=INGESTION` or `UTILITY`; see [Python scripts](python-scripts.md).

A parameter no handler reads is a `validate` warning, with the nearest names, except on `PYTHON`
tasks, whose scripts may read any.

## Ordering tasks and pipelines

Task order comes from `CFG_TASKS.RUN_CONDITION`. Pipeline starts are governed by
`CFG_PIPELINES.START_CONDITION`. Deploy derives the edges from both.
See [Run conditions](dependencies.md).

## An example

Put this SQL in a new project migration to load orders and then check them, on SQLite or
PostgreSQL. Apply it on the controller's host with `etl-craft migrate`:

```sql
INSERT INTO CFG_PIPELINES (PIPELINE_CODE, PIPELINE_NAME, DESCRIPTION, REFRESH_TYPE, RUN_SCHEDULE)
VALUES ('SALES_DAILY', 'Daily sales', 'Loads yesterday''s orders and checks them.', 'FULL',
        '0 6 * * *');

INSERT INTO CFG_TASKS (TASK_CODE, TASK_TYPE, PIPELINE_ID, HANDLER)
SELECT v.column1, v.column2, p.PIPELINE_ID, v.column3
FROM (VALUES ('load_orders', 'ETL', 'SQL'), ('check_orders', 'ETL', 'BUSINESS_RULES')) v
JOIN CFG_PIPELINES p ON p.PIPELINE_CODE = 'SALES_DAILY' AND p.ACTIVE_FLAG = 'Y';

INSERT INTO CFG_TABLES (SCHEMA_NAME,TABLE_NAME) VALUES ('sales','orders');
UPDATE CFG_TASKS SET TARGET_TABLE_ID=(SELECT TABLE_ID FROM CFG_TABLES
    WHERE CATALOG_NAME IS NULL AND SCHEMA_NAME='sales' AND TABLE_NAME='orders')
WHERE TASK_CODE='load_orders' AND PIPELINE_ID=(SELECT PIPELINE_ID FROM CFG_PIPELINES
    WHERE PIPELINE_CODE='SALES_DAILY');

INSERT INTO CFG_TASK_PARAMETERS (TASK_ID, PARAMETER_NAME, PARAMETER_VALUE)
SELECT t.TASK_ID, v.column1, v.column2
FROM (VALUES ('SQL_ACTION', 'OVERWRITE_TABLE'),
             ('SCRIPT_FILE', 'sql_scripts/orders.sql')) v
JOIN CFG_PIPELINES p ON p.PIPELINE_CODE = 'SALES_DAILY' AND p.ACTIVE_FLAG = 'Y'
JOIN CFG_TASKS t ON t.PIPELINE_ID = p.PIPELINE_ID AND t.TASK_CODE = 'load_orders'
                AND t.ACTIVE_FLAG = 'Y';

UPDATE CFG_TASKS SET RUN_CONDITION = 'load_orders.SUCCESS'
WHERE TASK_CODE = 'check_orders' AND PIPELINE_ID = (
    SELECT PIPELINE_ID FROM CFG_PIPELINES WHERE PIPELINE_CODE = 'SALES_DAILY'
);
```

After `etl-craft deploy` derives the edges, `etl-craft graph --pipeline-code SALES_DAILY` shows its order. `etl-craft validate
--pipeline-code SALES_DAILY` says what is still missing before it can run:

```text
[FAIL] SALES_DAILY.check_orders: task check_orders has HANDLER=BUSINESS_RULES but no active row in CFG_BUSINESS_RULES
[FAIL] SALES_DAILY.load_orders: SCRIPT_FILE='sql_scripts/orders.sql': no such file .../sql_scripts/orders.sql
checked 1 pipeline(s) and 2 task(s): 2 failed, 0 warning(s)
```

Add `sql_scripts/orders.sql` with the SELECT (see [SQL tasks](sql-tasks.md)) and a rule for
`check_orders` (see [Business rules](business-rules.md)), and `etl-craft run --pipeline-code
SALES_DAILY` runs it.

## Starting child pipelines

Use an ETL task with `HANDLER=RUN_PIPELINE` to launch another pipeline. `WAIT` frees the
agent while the controller waits for the child's ending; `DETACH` ends after admission.
See [Pipeline trigger tasks](pipeline-triggers.md) for parameters, rerun identities and controls.

## Placement parameters

Every task may name an active `POOL` created by `etl-craft pool add`; without it the pool is `default`.
`CPU_REQUEST` and `MEMORY_REQUEST_MB` are positive whole numbers. An omitted request uses the
handler kind's measured-sizing estimate: Python 1 CPU / 512 MB; warehouse 0.25 CPU / 128 MB.
One agent must fit the whole request. Local execution checks the measured local allocation.
The [agent guide](../deploying/agents.md#pools-limits-and-resource-placement) describes limits,
priority, reservations and queue reasons. EVENT_WAIT probes hold no agent slot.

Every task accepts `FAIL_PIPELINE_IF_FAILED` and `FAIL_PIPELINE_IF_NOT_RUN`. See
[How a pipeline run ends](dependencies.md#how-a-pipeline-run-ends).
