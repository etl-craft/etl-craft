# Python scripts

A task with `HANDLER = 'PYTHON'` runs your team's Python code. Ingestion is one use: it reads
its source from where the last run left off and writes a warehouse table. The engine runs it,
captures everything it prints and logs, records reported counts, and keeps ingestion offsets.

Project upgrades move `ingestion_scripts/` to `python_scripts/` and change each Python task's
`SCRIPT_NAME` parameter to `SCRIPT_FILE` in its config CSV, written as a path from the project
directory (`python_scripts/load.py` instead of `load.py`). `etl-craft migrate` updates existing
Engine DB parameter rows the same way. Rename `Orchestration.Local_ingestion_slots` to `Local_python_slots`
in `craft-connector.yml`; the old setting and folder are not aliases. SQL files move from
`sql_files/` to `sql_scripts/`, shared by managed SELECTs and unmanaged SQL scripts, and
`SCRIPT_FILE` values gain the `sql_scripts/` prefix.

## Script kinds

Every Python task requires a `SCRIPT_KIND=INGESTION` or `SCRIPT_KIND=UTILITY` task parameter.
Supply it in `task_parameters.csv` for new tasks; partial updates need not repeat a stored kind.
Apply, validate and re-parse refuse metadata with missing or invalid values. An upgrade
adds `INGESTION` to existing tasks and preserves their offsets, including partitions.

- `INGESTION` reads source data. Its `row_count` is required (zero is a measured empty batch),
  and its offset commits with success, or with the run's success under
  [`COMMIT_POSITIONS=RUN`](pipelines-and-tasks.md#commit-positions). Partitioned offsets and
  fan-out keep the same rules.
- `UTILITY` performs work such as dropping a delivery file, calling an API or starting an
  Informatica data-movement job. `task.offset` is always `None`, across retries and resumes.
  Returning an offset fails; use `INGESTION` for work with a source position. `row_count` is
  optional. Omit it when rows were not measured: the database stores NULL, never an invented
  zero. Reports omit it or show **Not measured**. A reported zero stays zero.

Utility example ([drop_file.py](../examples/python_scripts/drop_file.py)):

```python
from etl_craft.scripting import ScriptResult


def run(task):
    assert task.offset is None
    folder = task.config.host_dir / "outbox"
    folder.mkdir(exist_ok=True)
    (folder / "ready.signal").write_text(str(task.pipeline_run_id), encoding="utf-8")
    return ScriptResult()
```

With utility fan-out, each item retains its reported count. The task total is NULL when any
successful item has no count, and an empty fan-out is also unmeasured. Detail, status and
explain report, for example, `Not measured: 3 of 10 items reported no count`, derived from
stored items. When every item reports a count the total is their sum. Ingestion still requires
a count from every item, and an empty ingestion fan-out reports zero. Totals never reconstruct
an unmeasured task count from its items.

Use `task.config.host_dir` for delivery files: `project_dir` may point at pinned, immutable code.

Utility Python and `SQL_SCRIPT` default to `RETRY_ON=NONE`: repeating external side effects
after a lost connection is unsafe. An explicit `RETRY_ON` parameter overrides it. Ingestion
and managed SQL keep `Orchestration.Retry_on`. `explain` shows the effective policy and source.

## The task

| Parameter | Value |
|---|---|
| `SCRIPT_KIND` | required: `INGESTION` or `UTILITY` |
| `LINEAGE_SOURCE` | optional for INGESTION only: documentation-only external `system.object`; never verified against Python code |
| `LINEAGE_COLUMNS` | optional with LINEAGE_SOURCE: pipe-separated `source_column:target_column` pairs; each target must be an active column of the task target |
| `SCRIPT_FILE` | the script's path from the project directory, inside `python_scripts/`, such as `python_scripts/crm/customers.py` |
| `INPUT_PARAMS` | optional: a JSON object the script receives as a dictionary, such as `{"region": "eu", "days": 30}` |
| `SOURCE_OBJECT` | optional: where the script reads from, for the [catalog](catalog.md)'s lineage graphs |

## The script

The script defines `run`, which takes a `ScriptTask` and returns a `ScriptResult`:

```python
from etl_craft.scripting import Offset, ScriptResult, ScriptTask


def run(task: ScriptTask) -> ScriptResult:
    region, days = task.input_params["region"], task.input_params["days"]
    since = task.offset.value if task.offset else 0  # None on the first run
    rows = fetch_orders(region, after_id=since, days=days)  # your own code
    task.logger.info("fetched %d orders for %s", len(rows), region)
    with task.warehouse() as engine, engine.begin() as conn:
        written = insert_orders(
            conn,
            rows,
            pipeline_id=task.pipeline_id,
            pipeline_run_id=task.pipeline_run_id,
            task_run_id=task.task_run_id,
        )
    return ScriptResult(
        row_count=written,
        offset=Offset.number(max(r.id for r in rows)) if rows else None,
    )
```

`ScriptTask` gives the script:

| Attribute | Holds |
|---|---|
| `offset` | ingestion: where the last successful run left off, an `Offset` with its `value` and `datatype`, or `None` on the first run; utility: always `None` |
| `input_params` | `INPUT_PARAMS` as a dictionary, empty when unset |
| `pipeline_id` | the pipeline definition's id; stamp it on every row you write |
| `pipeline_run_id` | the pipeline execution's id; stamp it on every row you write |
| `task_run_id` | this task execution's id, shared by its retries; stamp it on every row you write |
| `refresh_type` | the pipeline's `FULL` or `INCREMENTAL`; `FULL` in a run that is a [full refresh](run-control.md#full-refresh-once), where `offset` is also `None` and the offset you return is stored |
| `force` | true when the task was run with `--force` |
| `run_date` | the date the run runs as of: the day it started (UTC), the `--run-date` it was given, or the date of a backfill run |
| `backfill` | true in a [backfill](run-control.md#backfill-over-dates) run: `offset` is then `None`, and an offset the script returns is not stored, so read the source for `run_date` |
| `warehouse()` | a connection to the warehouse, queued behind other writers where the warehouse allows only one (a DuckDB file) |
| `table(name)` | `schema.table` as its full name in the active warehouse database, such as `analytics.raw.orders`, so the same script writes to each environment's database |
| `logger` | a logger named after the task |
| `task_params`, `config` | the task's parameters and the loaded `craft-connector.yml` |

`ScriptTask.engine_db` has been removed: scripts never access the Engine DB directly.
`task.warehouse()` remains available locally and on agents, including its shared single-writer
queue. On agents, `task.config` contains no Engine DB connection or credentials.

Repeated `task.warehouse()` calls reuse the task's engine and pooled session, including its
session setup and attempt tag. The engine closes when the task ends; on a single-writer
warehouse the task retains its reservation until those connections close. A new task gets a
new engine. Pooled connections using minted credentials are recycled and authenticate afresh;
do not use temporary tables to carry durable state between tasks or across credential refreshes.

`ScriptResult` holds `row_count`, the rows the script wrote, required for ingestion and optional
for utility work. A supplied count is a nonnegative whole number that the
engine records as the task's source, target and insert counts; `offset`, the new offset, or `None`
to keep the stored one; and `variables`, a mapping of names to any values of your own, listed
in the task log. The engine validates the whole result before storing its offset.

A script that needs neither the offset nor `INPUT_PARAMS` can define `run()` without a parameter;
it still returns a `ScriptResult`.

An offset is a value and its datatype, and the datatype is always declared: `Offset(1042,
"NUMBER")`, `Offset("cursor-9", "TEXT")` or `Offset(latest, "TIMESTAMP")`, or the shorthands
`Offset.number(1042)`, `Offset.text("cursor-9")` and `Offset.timestamp(latest)`. The value is cast
to its datatype, as `CAST(value AS type)` would in SQL: `Offset("1042", "NUMBER")` holds the number
1042, and `Offset("abc", "NUMBER")` fails. The type is never guessed from the value.

The offset is stored as text beside its datatype, so one column holds every kind. The next run
gets it back cast to that datatype: `task.offset.value` is an `int` or `Decimal` for `NUMBER`, a
`str` for `TEXT` and a `datetime` for `TIMESTAMP`, and `task.offset.datatype` names it.
Timestamp offsets keep microsecond precision. A datetime with nonzero nanoseconds, such as a
pandas `Timestamp`, is refused; round it to microseconds before building the offset.

A source with a position per partition, such as a Kafka topic, returns a `PARTITIONS` offset:
`Offset.partitions({"0": 1042, "1": 977})`, a map of partition key (text) to the next position
to read (a whole number, 0 or more). It is stored as JSON with sorted keys, and the next run
gets a read-only mapping back. The engine refuses the result, and stores nothing, when a
partition moves behind its stored position or a stored partition is missing; a new partition is
accepted and named in the task log. A partition that really went away is removed with
`etl-craft mark --offset` (see [Stepping in](run-control.md#reset-a-python-scripts-offset)),
never by leaving it out. [Reading from streams](streams.md) shows the whole pattern.

The offset is stored in `AUD_TASK_OFFSET_TRACKER` if and only if the attempt is recorded
`SUCCESS`. The attempt outcome, task summary, new offset and admitted task-dependency consumption
commit in one Engine DB transaction. A crash before that commit preserves the previous offset;
a crash after it preserves the complete success. A failed attempt is retried from the same place,
and the offset keeps its datatype from one run to the next. Warehouse writes made by the script
commit separately; make them safe to repeat when an attempt must be retried.

Scripts may import helper modules kept beside them in `python_scripts/`.
Each script is compiled from its current source and registered as a module named
`etl_craft_script_` followed by its path relative to `python_scripts/`, with `/` and `.`
replaced by `_`: `crm/customers.py` becomes `etl_craft_script_crm_customers_py`. The script's
own future imports apply; dataclasses, enums, pickling and `typing.get_type_hints` work as in
other modules. A script may use `ProcessPoolExecutor` with the `fork` start method on platforms
that support it. The `spawn` start method cannot re-import the script by its generated module
name; put functions needed by spawned agents in a normally importable helper module.

## Credentials

Read source credentials from `os.environ`. Set them where the task runs, on its agent
pod or on the host for local execution. If your team uses a secret manager, call it from
the script with its own client and credentials. etl-craft does not transport or check
source credentials. Review scripts before deploying them.

API-only agents are the credential boundary. Their task processes inherit the agent
environment without variables whose names begin with `ETL_CRAFT_`. Keep host
credentials off the agent. Local task processes share host trust and need the Engine DB
credentials and privacy HMAC for attempt recording and managed privacy operations.
They inherit the host environment except `ETL_CRAFT_TOKEN` and
`ETL_CRAFT_ATTEMPT_OWNER`. Use API-only agents where task code is not fully trusted.

etl-craft masks connector secret values it knows about in attempt logs. Masking other
values is best effort. etl-craft cannot know arbitrary source credential values, so
scripts must keep them out of logs and results.

```python
import os


def run(task):
    password = os.environ["SOURCE_PASSWORD"]
    # Use the credential with the source client.
```

## Output and logs

The script runs inside the task's own process. Everything it prints, writes to stderr or logs
through `logging` goes to the attempt's log file, and log records carry the task's context.
HTTP and SDK libraries (`urllib3`, `httpx`, `httpcore`, `requests`, `botocore`, `boto3` and
`s3transfer`) are captured at WARNING or above unless etl-craft's log level is DEBUG, to keep
request URLs and credential query strings out of routine logs. DEBUG can include those details.
A script must never print or log secrets, including in its own request URLs or exception messages.

For example:

```
2026-09-25 10:15:02,114 INFO etl_craft_script.load_customers [task_run_id=412 pipeline=CRM task=load_customers pipeline_run_id=97 attempt=1]: fetched 120 orders for eu
```

The engine adds its own lines around it: the offset and inputs the script started from, and what
it returned. `AUD_TASK_RUN_LOG` records the row count as the source and insert counts, and
`TASK_LOG` lists them with the new offset and the script's variables:

```
SOURCE_COUNT = 120
INSERT_COUNT = 120
OFFSET = 1042 (NUMBER)
```

## When something is wrong

The task fails with a message that names the script and the problem when:

- `SCRIPT_FILE` is missing, does not start with `python_scripts/`, points outside that folder, or
  names no `.py` file there;
- `INPUT_PARAMS` is not a JSON object;
- the script cannot be imported, or defines no `run`, or a `run` that takes more than the task;
- `run` raises: the message has the exception, and the traceback is in the attempt's log;
- `run` calls `sys.exit`: raise an exception to fail, return a `ScriptResult` to succeed;
- `run` returns something other than a `ScriptResult`, a `row_count` that is not a whole number of
  0 or more, an offset of a different type from the stored one, or `variables` that is not a mapping;
- a timestamp offset has nanoseconds the offset store cannot keep.

The task's time limit covers the script: a script still running when it passes is stopped, and the
task is recorded `FAILED`. Timeout or cancellation sends SIGTERM to the child process group,
then SIGKILL after the grace period if it has not exited. There is no cooperative
stop token on `ScriptTask`; do not rely on cleanup code running after a forced stop.

## Files from event waits

A downstream script receives `task.event_files` from successful file waits under its exact
pipeline run. A top-level `INPUT_PARAMS` value `"$$event_files"` becomes a list of those paths.
Keyed SQL waits also supply `task.event_keys` (a tuple), `task.event_rows` (a tuple of mappings
of the other selected columns), and the `"$$event_keys"` input token. All come from the exact
run's saved successful evidence, including after recovery. See [external signals](external-events.md).
See [Event waits](event-waits.md) for settling, evidence and consumption.

Scripts receive optional `TARGET_OBJECT` from the task's active `TARGET_TABLE_ID` reference.
Set the separate target components in `tasks.csv`; do not write a target parameter row.


## Declaring a retryable failure

An ordinary script exception is `UNKNOWN`, including a driver exception raised by a script,
so the default retry policy stops after that attempt.
Raise `TransientError` for a failure another attempt can resolve, or `PermanentError` when the
input or configuration must change:

```python
from etl_craft.scripting import PermanentError, TransientError

# In run(task), after checking the source response:
# raise TransientError("orders source: HTTP 503; retry after the source recovers")
# raise PermanentError("orders.csv: missing order_id; supply the required column")
```

The [retry policy](running-tasks.md#retries-and-force) still controls whether that class is
eligible and how many additional attempts are allowed. The attempt retains the original
exception class even when the script handler adds its script-name diagnostic.

## Calling an external sync tool

When another tool moves the data (a hosted ELT service, a CLI, a vendor job), a `UTILITY`
script starts it, follows it and ends with it, so the task's status, retries, alerts and log
are the tool's own.

- **A tool you run locally** writes to the task's output: start it with `subprocess.run`
  without capturing its output, and every line it prints lands in the attempt's log as it is
  written. Check its exit code and raise when it fails.
- **A hosted service** has no output to capture. The script starts the sync through the
  service's API, polls its status, copies the service's job log into the attempt log, and
  raises when the sync fails. The UI follows a running attempt's log, so the lines appear
  while the sync runs.

This example uses a generic API; replace the paths and fields with your tool's. Set
`SCRIPT_KIND=UTILITY`, `SCRIPT_FILE=python_scripts/external_sync.py` and
`INPUT_PARAMS={"connection_id": "orders", "poll_seconds": 30}`, and the `SYNC_API_URL` and
`SYNC_API_TOKEN` variables where the task runs:

```text
--8<-- "docs/examples/python_scripts/external_sync.py"
```

- **Fail with the tool.** A sync that ends failed or cancelled raises `PermanentError`, naming
  the job. Returning normally would record the task `SUCCESS`. Server errors and rate limits
  raise `TransientError`; other HTTP errors raise `PermanentError`.
- **Resume instead of repeating.** A utility task defaults to `RETRY_ON=NONE`, because starting
  external work twice can be unsafe. This script first looks for the connection's running job,
  so a retried attempt follows the sync already started; with that in place you can set
  `RETRY_ON=TRANSIENT`.
- **Allow the whole sync.** `TASK_TIMEOUT_SECONDS` covers the polling. Set it above the longest
  sync you expect. A timeout stops the script, not the remote job; the next attempt resumes it.
- **Keep secrets out.** Messages name the method, path and status, never the token or full URL.
  Check what your tool writes into its own job log before copying it.
- **Report what the tool measured.** `rows_synced` becomes the task's row count and the job id
  a task variable, both in `AUD_TASK_RUN_LOG`. Leave the count out when the tool does not report
  one: an unmeasured count stays NULL.

## Work items inside a task

Use `task.fan_out(keys, fn, *, max_items, max_parallel=None, retries=0,
processes=False)` when a script discovers independent files, pages or partitions. `keys` is
an iterable of unique, nonempty text identifiers (at most 512 characters each). The function
receives one key and returns a `ScriptResult` with its row count and an optional PARTITIONS
offset holding exactly that key. Other types, foreign keys, several keys, or a task with a
committed offset of another type fail permanently, naming the item and expected key. A first
run may establish PARTITIONS. Items without offsets keep their existing behavior.

An item position is provisional: it is stored with its success in `AUD_TASK_ITEMS`, never as
the task checkpoint. After every item succeeds, the helper returns the total rows and combines
retained and new positions with the committed task positions. A no-data item returns its
committed position. Return this combined offset; a script cannot override a retained position.
Positions cannot move backwards; deliberate resets use `etl-craft mark --offset`.

A failed or lost attempt publishes no task checkpoint. On retry, successful items are skipped
and their provisional positions reused; failed or unfinished items start from the committed
task offset, never a failed attempt's position. Only successful attempt ending commits the
combined task checkpoint together with its outcome, summary and dependency consumption.

```python
from etl_craft.scripting import ScriptResult


def run(task):
    def load(key):
        rows = read_page(key)  # Your source client, using the key as its stable identity.
        replace_landing_batch(task, key, rows)
        return ScriptResult(len(rows))

    return task.fan_out(discover_page_keys(), load, max_items=1000, max_parallel=16, retries=2)
```

`max_items` is required. Discovery reads at most one key beyond that bound, and refuses an
oversized list, duplicate key or NULL key before recording or executing any items. An empty
list returns zero rows immediately. The bound also covers keys retained from earlier attempts:
unfinished keys remain work even if a fresh listing omits them.

Threads are the default. The default width is the smaller of 16 and the memory bound. Each
worker requires 2 MB of the task's admitted `MEMORY_REQUEST_MB`, with a ceiling of 256 threads;
CPU count does not reduce I/O width. Requesting more fails before any work starts. This is a
scheduling allowance, not a limit on memory an arbitrary Python function can allocate. Size the
task's reservation for its actual workload and set `max_parallel` at or below the source's
rate limit. Items share the task's one slot and reservation.

`processes=True` uses spawned processes, requires an importable top-level function and allows
64 MB per worker, bounded also by admitted CPU. Put that function in an importable project
module; a nested function, lambda or captured `task` is refused. Use this mode for independent
processing with its own explicitly passed inputs. Threads can close over `task` and use
`task.warehouse()`. The helper serializes those warehouse contexts within the task, retains
the existing warehouse reservation, and preserves the attempt's session tag. Open warehouse
contexts inside the item function, never around `fan_out` itself.

Every item start and ending is append-only evidence in `AUD_TASK_ITEMS`, attributed to the
requesting actor. Agents read and write it through the API; they open no Engine DB connection.
Completed items are recorded as they finish, with at most `max_parallel` submitted futures.
Retries skip committed successes and retry only unfinished items. A timeout, lost attempt or
controller restart keeps finished evidence. Explicit `PermanentError` failures are not retried, and retain that class on the task.
Every item failure remaining after its retries
fails the task, naming its key and error. The attempt's offset is not committed on failure.

### Repeatable landing batches

Use `task.replace_landing(rows, *, item_key=None)` for the task's declared landing target.
`rows` is an iterable of mappings with exactly the business columns declared in `CFG_COLUMNS`.
The full table contract also declares its generated audit/tag columns; omit those from input
rows because the helper supplies them. Bootstrap the table shape before validation.
Every value is cast to its declared type; types are never inferred. The helper streams bounded
batches into scratch storage before atomically replacing the live batch. A failed cast leaves
the previous live batch intact. Scripts do not supply pipeline/task run identities or item tags.

Outside fan-out, omit `item_key` to replace every row owned by this task. Inside the item
function, pass its own key: `task.replace_landing(rows, item_key=key)`. A foreign key, an item
key outside fan-out, or an omitted key inside fan-out is refused before a warehouse write.
Other tasks' and items' rows are preserved. The helper supplies `landing_task_id`, `item_key`,
`pipeline_id`, `pipeline_run_id`, `task_run_id` and generated row identities. Landing ownership
uses the immutable task definition ID, so replacement also removes that task's previous runs.

The live publication is one dialect-owned atomic unit. Scratch batches may commit separately;
they are never read as a published batch. Native transactional warehouses commit replacement
as a transaction; Iceberg/Delta publish the target through one MERGE. Retrying after publication
but before the item result commits replaces the same owned batch instead of appending it.
The return value is the measured number of new rows that landed, including zero for an empty
replacement.

`task.replace_landing` enforces the same `config/load_rules.csv` rules and strict defaults as
managed SQL tasks (excluding merge-key problems `NULL_KEY` and `DUPLICATE_KEY`). Native Python
`date` and `datetime` values bypass `DATE_FORMAT` even when other rows in the same column hold
text; `int`, `float`, and `Decimal` values are formatted without scientific notation (`1e16` as a
`float` loads into `BIGINT`, whereas the text `'1e16'` fails as `BAD_NUMBER`); and `UploadReader`
reads whole finite Excel numbers stored with an exponent (such as `9.1987654321E+11`) as `int`.
Without rules, over-long text fails immediately naming the column, row, and length on every
warehouse. Rejected rows go to `<landing table>__rejects`, scoped by `landing_task_id` (and
`item_key` inside `fan_out`) so a repeated file in a later run replaces only its own rejects;
`ROW_LIMIT` (and `--param TASK.ROW_LIMIT`) applies per `replace_landing` call while
`AUD_LOAD_RULE_COUNTS` and `REJECT_COUNT` sum across all `fan_out` items of the attempt. Set
`SKIP_REJECTS_OVER_LIMIT=true` to write no rejects when a limit is exceeded.

Every Python value in `rows` must match its declared column type. Text into a binary, array,
struct, or map column is refused (earlier alphas accepted it, such as `'{1,2}'` into an array),
and any unsupported Python type or mismatched column type is refused naming the task, item (when
set), row, column, Python type, and remedy — values are never converted with `str()` or `repr()`. Zero-dimensional NumPy scalars (`np.int64`, `np.bool_`, etc.)
are unwrapped with `.item()` before these rules run.

| Python type | Column types it may go into | What is stored |
|---|---|---|
| `None` | Any nullable column | `NULL` |
| `str` | Text, date/timestamp, number, boolean, JSON, UUID, interval | Parsed and screened under the column's load rules; refused for binary, array, struct, and map columns |
| `int` | Integer, decimal, float, text | Exact decimal digits (no scientific notation) |
| `float`, `Decimal` | Integer, decimal, float, text | Exact digits without scientific notation; fractional values into integer columns round half away from zero (`VALUE_CHANGES`); `NaN`/`Infinity` fail as `BAD_NUMBER` on integer/decimal and are kept on float/double |
| `bool` | Boolean, integer, decimal, float, text | `true`/`false` for boolean/text; `1`/`0` for numeric columns |
| `bytes`, `bytearray`, `memoryview` | Binary (`BYTEA`, `BLOB`, `BINARY`, `VARBINARY`) | Exact bytes; refused for non-binary columns |
| `date`, `datetime` | Date, timestamp, text | Native date/timestamp bypassing `DATE_FORMAT` (aware `datetime` converted to UTC); ISO 8601 text in text columns |
| `time` | Time, text | ISO 8601 time |
| `timedelta` | Interval, text | Exact interval (`<days> days <seconds>.<microseconds> seconds`) |
| `UUID` | UUID, text | Canonical UUID text |
| `dict`, `list`, `tuple` | JSON (`JSON`, `JSONB`, `VARIANT`) | Strict JSON: `date`/`datetime`/`time` as ISO text, `UUID` as text, finite `Decimal` as an exact JSON number, `tuple` as a JSON array; `NaN`/`Infinity`, non-string keys, and other types are refused |
| `list`, `tuple` | Array (`T[]`, `ARRAY<...>`) | Native array elements |
| `dict` | Struct / Map (`STRUCT(...)`, `MAP(...)`) | Native struct/map value |

```python
def load(key):
    count = task.replace_landing(read_partition(key), item_key=key)
    return ScriptResult(count)
```

Each staged batch is bounded by the warehouse's bind-value limit and a 256 KiB byte allowance.
An individual row above the 16 MiB conservative allowance is refused. Readers must still
bound their own source buffers and use measured `MEMORY_REQUEST_MB`; the helper cannot
bound memory already allocated by a caller. See the [executable example](../examples/python_scripts/fan_out.py).

### Inspecting and controlling items

```bash
etl-craft items list --pipeline-code P --task-code load --run-id 42
etl-craft run --pipeline-code P --task-code load --run-id 42 --rerun \
  --item-key page-17 --reason 'Source repaired'
etl-craft items mark --pipeline-code P --task-code load --run-id 42 \
  --all-failed --status SKIPPED --reason 'Pages deliberately excluded'
etl-craft items cancel --pipeline-code P --task-code load --run-id 42 \
  --item-key page-18 --reason 'Withdrawn by the source owner'
```

All controls require an operator grant and a reason. Each decision records its item key in
`AUD_RUN_INTERVENTIONS`. Select exactly one key or `--all-failed`. A rerun requires the task to
have ended, reuses the existing task-rerun path and executes only the selected items; other
failed items remain failed. New discovery keys are refused during an item-scoped rerun;
use a full-task retry or a new run to admit them. Marking changes item evidence; retry the task to settle its
summary after all required items are successful or skipped.

Cancelling a queued item prevents it from starting. Cancelling a running thread records
`CANCEL_REQUESTED`: it remains pending until the function returns, then becomes `CANCELLED`.
It does not pretend to interrupt a thread or roll back a write. Cancelling the whole task
uses the existing process and query cancellation; it stops all its workers. A pending
cancellation on a lost owner stays unknown until its ending can be established.

The attempt log reports progress and a projected finish time. The failed count includes
cancelled items; they need a rerun or an explicit skip before the task can succeed. `status`, `explain`, the run
API and catalog show counts from the same item rows. `items list` returns each key's current
status, item attempt number, row count, timestamps, error and task attempt id; that id links to
the existing attempt log API. The item API routes and their exact requests are in the
[operations reference](../reference/actions.md). Interactive graph strips and runs-grid
segments are delivered with the S7.A web UI.

## Published project files

A bundled run uses the admitted Python files and metadata for every attempt. Editing the
working tree does not change it. Install imported dependencies in the agent image and check
with `etl-craft doctor --agent --api URL`. See [project bundles](../deploying/project-bundles.md).
Every run uses the version that last passed `etl-craft pipelines re-parse`. A script runs from
that version's verified copy, with the project directory as its working directory, so relative
paths it writes land in the project directory and the copy stays unchanged. Read the version's
own files through `task.config.project_dir`; bytecode is not written into the cache.

For stewardship files, import `UploadReader` from `etl_craft.scripting` and stream
`UploadReader(upload, "CSV").rows(schema={"LOCKED": bool})`. The header is preserved; the optional
column becomes bool or None. CSV accepts trimmed case-insensitive true/false or empty NULL;
XLSX accepts boolean cells or empty NULL. Other values fail with upload, row, column and remedy.
Only bool schemas are supported. Without `schema`, the reader returns its original raw values.
Carry the typed control into a BOOLEAN landing column and explicitly SELECT it beside UPLOAD_ID.
See the [reference loader](../examples/python_scripts/reference_upload.py) and
[validator](../examples/validation_scripts/reference.py), and the [stewardship guide](stewardship.md).

See [declaring an ingestion mapping](../examples/python-lineage.md) for table-level and column-level catalog declarations.

## Runnable contract examples

These exact files run in `tests/integration/docs/test_python_contract_examples.py` against
DuckDB. Install the `duckdb` extra. Both use an existing `main.orders` table with `id` (a unique
integer key), `amount`, `pipeline_id`, `pipeline_run_id` and `task_run_id` integer columns.
The ingestion input is a JSON array sorted by increasing, unique `id`, such as
`[{"id": 1, "amount": 7}, {"id": 2, "amount": 9}]`, in `orders.json` beside the host connector.
The producer must finish writing that file before the task starts.

Set `SCRIPT_KIND=INGESTION` and `SCRIPT_FILE=python_scripts/contract_ingestion.py` for:

```text
--8<-- "docs/examples/python_scripts/contract_ingestion.py"
```

This bounded-file example replaces business keys in one warehouse transaction, making a replay
safe if warehouse commit succeeds before Engine DB success. It returns zero and no new offset
for an empty batch. The engine, not the script, saves the offset on successful completion.

Set `SCRIPT_KIND=UTILITY` and `SCRIPT_FILE=python_scripts/contract_warehouse.py` for:

```text
--8<-- "docs/examples/python_scripts/contract_warehouse.py"
```

This read-only summary reports variables, leaves its row count unmeasured and returns no offset.
For Engine DB reads, see [Export Engine DB data](export-engine-data.md).
