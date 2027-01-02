# SQL tasks

For procedures, grants and maintenance, use an ordinary [SQL_SCRIPT task](sql-scripts.md).
The managed actions below keep their read-only SELECT contract.


A task with `TASK_TYPE = 'SQL'` supplies a read-only SELECT and names what to do with its rows. The
engine wraps the SELECT in one of nine actions and performs every write itself. The task's
settings are rows in `CFG_TASK_PARAMETERS`.

## The SELECT

Write the SELECT inline, or keep it in a file under the project's `sql_scripts/` folder.
`SETUP_TABLE` and `DROP_TABLE` take no SELECT and refuse one:

| Parameter | Value |
|---|---|
| `SELECT_QUERY` | the SELECT itself |
| `SCRIPT_FILE` | the file's path from the project directory, inside `sql_scripts/`, such as `sql_scripts/sales/orders.sql`; a [warehouse variant](../deploying/project-layout.md#warehouse-variants-of-sql-files) of the file runs where one exists |

Name every table in the SELECT at least as `schema.table`; a bare table name has no schema. The
connection is already in the database of the active `Warehouse` profile, which changes per
environment, so `schema.table` names run unchanged in development, test and production. A
`database.schema.table` name is used as written.

Set exactly one of them. The SELECT must be a single read-only statement (`SELECT`, `WITH`,
`TABLE` or `VALUES`); comments and a trailing `;` are fine. A task holds exactly one query: do
lookups and aggregations inside it, with CTEs or subqueries, not as statements of their own.

The engine reads the SQL, from a file or inline, with sqlglot in the warehouse's dialect, and
refuses it when it is not a query or anything in it writes, such as an `INSERT`, or a `DELETE`
inside a `WITH`; a column named `copy` or `grant_date` is fine. The lexical fallback remains
only a read-only check. Managed SELECTs must also parse in
sqlglot's warehouse dialect before `validate` or pipeline re-parse passes them. A parse failure
names the file, line, column, dialect and parser message. Fix the SQL, or move vendor syntax
sqlglot cannot parse into an unmanaged `SQL_SCRIPT` task. Execution of an already admitted,
pinned run is unchanged.

The columns the SELECT returns are checked before the target is touched, and the task fails,
naming them, when:

- it returns a column the engine writes itself: `EC_PIPELINE_RUN_ID`, `EC_ROW_ID` or one of the audit
  columns below. A `SELECT *` over a table the engine wrote returns them all; list the columns
  you need instead. `validate` reports this too, when the SELECT lists its columns;
- a column's name would need quoting: anything but letters, digits and `_`, or, on a warehouse
  that folds unquoted names (PostgreSQL and Trino to lower case, Snowflake to upper case), a name
  in another case, such as `"CustomerId"` on PostgreSQL. Alias it to a plain name.

### The pipeline-id tokens

Every table the engine writes records its execution identities. Named tokens let a SELECT use
the current pipeline definition, pipeline execution and task execution:

| Token | Enabled by | Becomes |
|---|---|---|
| `$$pipeline_id` | `PIPELINE_ID_SUBSTITUTION = true` | the pipeline definition's `pipeline_id` |
| `$$pipeline_run_id` | `PIPELINE_RUN_ID_SUBSTITUTION = true` | the run's `pipeline_run_id`, such as `97` |
| `$$task_run_id` | `TASK_RUN_ID_SUBSTITUTION = true` | this task execution's `task_run_id`, shared by its retries |
| `$$pipeline_run_id_filter` | `PIPELINE_RUN_ID_FILTER = true` or `SINCE_LAST_SUCCESS` | a condition on [the runs whose rows to read](#which-runs-rows-to-read), or `1=1` when the pipeline's `REFRESH_TYPE` is `FULL` or the run is a [full refresh](run-control.md#full-refresh-once) |
| `$$run_date` | `RUN_DATE_SUBSTITUTION = true` | the date the run runs as of, as `DATE '2026-09-01'`: the day it started (UTC), the `--run-date` it was given, or the date of a [backfill](run-control.md#backfill-over-dates) run |

A task that reads by date follows the run's date, so a backfill of a past day reads that day:

```sql
SELECT order_id, amount FROM raw.orders WHERE order_date = $$run_date
```

A typical incremental load reads only the rows an earlier task wrote in the same run:

```sql
SELECT order_id, amount, $$pipeline_run_id AS loaded_in_run
FROM staging.orders
WHERE $$pipeline_run_id_filter
```

A token is replaced only when its parameter enables it. The task fails before anything runs, naming
the problem, when the SELECT uses a token that is not enabled, when a parameter enables a token
that is missing, or when the SELECT holds any other `$$` token outside quotes and
comments. String literals, quoted identifiers and comments are preserved: `'$$pipeline_run_id'`
is literal text and does not require a substitution switch. Tokens inside dollar-quoted
strings are also preserved; tagged delimiters such as `$literal$...$literal$` distinguish
literal bodies from adjacent bare substitution tokens.

### Which runs' rows to read

`PIPELINE_RUN_ID_FILTER` decides what happens to the rows that a failed run wrote before it failed:

| Value | `$$pipeline_run_id_filter` becomes | The task reads |
|---|---|---|
| `true` | `ec_pipeline_run_id = 97` | the rows this run wrote. A failed run's rows wait until you recover that run |
| `SINCE_LAST_SUCCESS` | `(ec_pipeline_id = 4 AND ec_pipeline_run_id BETWEEN 91 AND 97)` | the rows this run wrote, and those of every run of the pipeline since the last successful one, here run 90. The next run reads what a failed run left |

Both work with either way to [commit positions](pipelines-and-tasks.md#commit-positions), which
lists what each combination does after a failure. With `SINCE_LAST_SUCCESS`:

- The last successful run is the newest earlier run of the whole pipeline that ended `SUCCESS` and
  in which this task and every later task with the same setting succeeded. When a later one was
  skipped or failed, the tasks before it prepare its rows again in the next run. A task that has
  never succeeded reads every run of the pipeline.
  [Purging history](../deploying/engine-db.md#retaining-project-history) keeps that run, however old
  it is.
- A task that an operator [marks](run-control.md#mark-a-task) `SUCCESS` counts as
  succeeded. One that a [task pause](run-control.md#standing-task-pauses) gave its `SUCCESS` does
  not, because it never ran: it reads the rows of those runs after the pause.
- Rows that another pipeline wrote to the same table are not read. The table needs an
  `ec_pipeline_id` column as well as `ec_pipeline_run_id`; every table that etl-craft writes has both.
- A row can be read twice. A merge leaves a row it already has unchanged. An `APPEND_TABLE` writes
  it again unless a `DELETE_ROWS` task clears the target first, and `validate` warns about that.
- When the table that a merge reads keeps the rows of several runs, one key can come from more than
  one of them. Set `MERGE_DEDUPE_ORDER` to keep the newest; `validate` warns when it is missing.
- Set it on every task that reads by run, from the first one on, and on the
  [business rules](business-rules.md#what-a-run-does) between them. `validate` refuses a task that
  reads failed runs' rows after rules that check only the current run's.
- Let the task wait for `<task>.SUCCESS` rather than `<task>.HAS_DATA`. When the next run writes
  nothing new, `HAS_DATA` skips the task, and the failed run's rows wait for a run that does.
- Do not set it on a task that an ordinary run skips: until that task succeeds, every run reads the
  same rows again.
- Once a later run has succeeded, do not recover the failed one: its rows have been read, and it
  would write them over newer ones.

## Recorded business-rule flags

In a managed SELECT, use `$$rule_flags(rules_task, REJECT)` as a text-key subquery:

```sql
SELECT source_system_identifier, customer_id
FROM pre_ods.customer_support_stage
WHERE CAST(EC_ROW_ID AS VARCHAR(40)) NOT IN ($$rule_flags(check_rows, REJECT))
```

Name explicit unique row-rule types: `REJECT`, `INCOMPLETE`, `REPORT`. There is no default.
The SQL task needs a direct same-pipeline SUCCESS dependency on that BUSINESS_RULES task.
The selected ROW rules must share one active target table/key column. Validation and re-parse
refuse missing/incorrect edges and ambiguous contracts; execution also verifies the upstream
is SUCCESS in this exact run. `ANY` does not bypass that requirement.

Only the `AUD_BUSINESS_RULE_FLAGS` flags that the task recorded in the current pipeline run,
when it last checked the rows, are included, and only for the admitted target. Another run's flags
are never used, and what another run finds later does not change them. So read only rows that the
rules check in the same run: through `$$pipeline_run_id_filter`, or from a table that each run fills
again. A task that reads a merged table whole, or belongs to a pipeline with `REFRESH_TYPE=FULL`,
also reads the rows that an earlier run rejected and that have not changed since.
The subquery returns typed text keys (cast the compared column to the warehouse's text type,
`STRING` on Databricks). An empty set stays typed and excludes no rows. More than 10,000 distinct
keys fails before a target write; no keys are truncated. A full refresh is the likeliest to reach
that limit, because its rules check every row. See
[More rows break a rule than a task can exclude](../deploying/troubleshooting.md#more-rows-break-a-rule-than-a-task-can-exclude).
Attempt statement logs record the named task, selected types and expanded key count. The
ordinary task dependency appears in catalog and lineage. Cloned audit tables remain suitable
for reporting; they are not used to gate this run's writes.

## SQL watermarks

A watermark is committed when its task succeeds, or, with
[`COMMIT_POSITIONS=RUN`](pipelines-and-tasks.md#commit-positions), when its run succeeds.

A [full refresh](run-control.md#full-refresh-once) reads every watermarked task from its `WATERMARK_START`
for one run and stores the position it reaches, so the next run is incremental again.

### Scalar lower bounds

For a source table outside etl-craft, an incremental `APPEND_TABLE`, `SCD1_MERGE`,
`SCD2_MERGE` or `DELETE_ROWS` task can track its own position. Set these three parameters:

| Parameter | Meaning |
| --- | --- |
| `WATERMARK_COLUMN` | A plain column name returned by the SELECT; its greatest value is the next position. |
| `WATERMARK_TYPE` | `NUMBER`, `TEXT` or `TIMESTAMP`, matching that column's type. |
| `WATERMARK_START` | The typed lower bound before the first successful run. An empty TEXT start is valid. |
| `WATERMARK_SOURCE_PIPELINES` | Optional JSON array of unique existing project pipeline codes whose running write attempts fence a bounded TIMESTAMP window. Requires `$$watermark_max`. |

```sql
SELECT event_id, changed_at, payload
FROM source.events
WHERE changed_at > $$watermark
```

With `WATERMARK_COLUMN=changed_at`, `WATERMARK_TYPE=TIMESTAMP` and
`WATERMARK_START=2026-01-01T00:00:00`, the token becomes a timestamp literal. After a
successful load, it becomes the last committed position from `SYS_TASK_OFFSETS`.
The SELECT must contain the token outside strings and comments. Its column must be non-NULL,
and timestamp values should use the source column's timezone. The warehouse compares and
orders values using its own timestamp and collation rules. Numbers must be exact
integers or decimals; cast floating-point columns to DECIMAL in the SELECT.

The SELECT is staged once. Its maximum is measured before deduplication and row rejects:
accepted and set-aside rows have both been handled. The new position commits atomically with
SUCCESS and dependency consumption. A failed attempt keeps the old position, so a retry reads
the same range. An empty batch keeps it, and a lower maximum never moves it backwards.
Backfills read from `WATERMARK_START` and record their range, but do not change the scheduled
position. A FULL refresh does not disable an explicitly configured watermark.

`WATERMARK_FROM` and `WATERMARK_TO` record the lower bound and staged high-water mark on the
task run and each attempt, including failed writes after staging. `explain` and the catalog
show these values. They are bounds on the returned batch; the engine does not add an upper
predicate to the author's SELECT. A task that fails before a range can be measured has no
recorded range.

Choose a column whose values advance for every change. A strict `>` predicate does not catch
late rows below the committed position, or a new row equal to it. Use an inclusive predicate
and a merge when repeated boundary rows need to be read again. `OVERWRITE_TABLE` and
`CREATE_TABLE` cannot use a watermark: replacing the whole target with an incremental batch
would discard earlier rows.

To reload an earlier range, use [mark --watermark](run-control.md#reset-a-sql-watermark).
A merge reloads without inserting duplicate keys; an append reset can repeat rows from earlier
successful task runs. See [the parameter and SQL example](../examples/sql-watermark.md).

### Bounded timestamp windows

Use `WATERMARK_TYPE=TIMESTAMP` and both tokens to freeze a half-open window before SQL:

```sql
SELECT customer_id, status, EC_UPDATED_AT AS ods_changed_at
FROM ods.customers
WHERE EC_UPDATED_AT >= $$watermark AND EC_UPDATED_AT < $$watermark_max
```

Set `WATERMARK_COLUMN=ods_changed_at`, a UTC `WATERMARK_START`, and, for example,
`WATERMARK_SOURCE_PIPELINES=["CLIENT_ALPHA","CLIENT_BETA","STEWARD_BUSINESS"]`.
Alias the source `EC_UPDATED_AT`: the target's `EC_UPDATED_AT` is reserved for the engine.
Leave the projected watermark out of `MERGE_COMPARE_COLUMNS`; it is a source position,
not a business change. Configuration apply, validate and re-parse report malformed JSON,
duplicate or unknown codes and incomplete bounded definitions as findings.

The upper bound is the earliest of the reader's recorded attempt start and the recorded
starts of running source attempts. With no source attempts, or no source list, it is the
reader's start. A pipeline waiting on an event without a write attempt does not hold this
bound. Committed source writes are eligible even while their pipeline run remains open.
List every source pipeline that writes the tables, including correction pipelines.
A lost, failed, timed-out or cancelled source attempt with unconfirmed process/query endings
continues to hold its start fence. Its successful retry or confirmed physical endings settle
that fence; an outcome label or an expired lease alone does not prove writes have stopped.
Before admitting a window, a reader asks the warehouse again about source attempts whose
process exit is recorded but whose queries are not yet confirmed stopped, for example
because the warehouse was unreachable when they failed, and records the confirmation once
no tagged query remains. An agent whose claim was fenced reports its process exit once the
attempt is reconciled. While an ended attempt still holds the bound, the reader's task log
warns with that attempt's ID.

Admission records both bounds in `AUD_TASK_RUNS` before executing SQL. Every attempt of
that task run reuses them, including an explicit rerun. Success advances to the admitted
upper bound even when zero rows were read. Failure preserves the committed low and pending
owner/high in `SYS_TASK_OFFSETS`; a lost lease cannot release the window. Another
task run cannot take that cursor. A row stamped exactly at the boundary belongs to the next
window. Repairs of an older source run get a new attempt stamp and enter a later window;
run IDs remain provenance. Backfills keep their frozen ranges without advancing the live cursor.

Managed task writes stamp `EC_UPDATED_AT` with their attempt's recorded Engine DB start:
**written by the attempt that started at**, rather than the warehouse commit time. Every row
one attempt writes shares that stamp. The agent START response supplies the same timestamp;
agent and warehouse clocks do not choose it. Agents must run the controller's package version.
SQLite preserves all six fractional digits. Clock rollback behind a recorded offset write or
pending high is refused, naming the timestamps; restore the Engine DB clock before resuming.

**Upgrade:** existing rows retain their stamps. New managed writes follow the recorded-start
rule. Every existing managed `EC_UPDATED_AT` and bounded source watermark column must preserve
at least microseconds. A coarse column such as PostgreSQL `TIMESTAMPTZ(0)` now fails before
writing; apply a project migration widening it to `TIMESTAMPTZ(6)` (or the warehouse's
`TIMESTAMP(6)` equivalent). etl-craft never widens it automatically. Finer storage, such as
Snowflake `TIMESTAMP_TZ(9)`, is accepted; Engine DB window bounds remain at microseconds.

Cancel/abandon a pending owner only after its processes and warehouse queries are fenced and
confirmed ended. Completion of that control clears the pending pair without advancing the
committed low and retains the range evidence. An explicit reset then uses the same attributed
mutation path as scalar and partition offsets. See [run control](run-control.md#reset-a-sql-watermark).

## The actions

`SQL_ACTION` names the action. The task's `TARGET_TABLE_ID` references its target in `CFG_TABLES`;
config files use separate `TARGET_CATALOG_NAME`, `TARGET_SCHEMA_NAME` and `TARGET_TABLE_NAME`
fields in `tasks.csv`. A missing catalog resolves once against the active warehouse profile.
Handlers receive the derived `TARGET_OBJECT` as `catalog.schema.table` or `schema.table` when
there is no catalog. A bare table name is refused. See [Configuration files](configuration-files.md).

| `SQL_ACTION` | What happens | Also needs |
|---|---|---|
| `CREATE_TABLE` | replaces the target with the SELECT's rows | — |
| `SETUP_TABLE` | creates the target, empty, from its columns in `columns.csv` plus the audit columns of the action that writes it, when it does not exist; an existing target is left as it is | the target's columns in `columns.csv`; no SELECT; `SETUP_FOR` when no task in the pipeline writes the target |
| `OVERWRITE_TABLE` | replaces the target's rows from the SELECT | an existing target |
| `APPEND_TABLE` | replaces this task run's previous batch, then inserts the SELECT's rows, without comparing the shapes | an existing target |
| `SCD1_MERGE` | updates changed rows in place, by merge key, and inserts new keys | an existing target, `MERGE_KEY`, `MERGE_COMPARE_COLUMNS` |
| `SCD2_MERGE` | closes the active version of each changed key (`EC_ACTIVE_FLAG = 'N'`) and inserts a new active one | an existing target, `MERGE_KEY`, `MERGE_COMPARE_COLUMNS` |
| `DROP_TABLE` | drops the target if it exists, once this pipeline's `CREATE_TABLE` task for it has succeeded in the run; a target already gone is not an error | no SELECT |
| `DELETE_ROWS` | flags the target rows whose `MERGE_KEY` the SELECT returns (`EC_DELETE_FLAG = 'Y'`), or deletes them with `HARD_DELETE = true` | an existing target, `MERGE_KEY` |
| `CREATE_VIEW` | creates or replaces the target as a view over the SELECT; refuses when a table has that name | no table of that name |

### Views

`CREATE_VIEW` keeps the SELECT as a view, so readers always see current data and nothing is
copied. A run creates the view, or replaces it when the statement it would run changed: the
SELECT, from its file or inline with its tokens replaced, or `SECURE_VIEW`. Otherwise the view
is left as it is, with its locks, grants and policies untouched; etl-craft records each view's
statement in `SYS_TARGETS`, and a view dropped by hand is created again. A view
records no row counts. A view has no audit columns,
no table format and no storage, so `TABLE_FORMAT` and the storage parameters fail the task.
PostgreSQL replaces a view only when its existing columns keep their names, order and types
(new columns may follow them); otherwise the task fails with PostgreSQL's reason. DuckDB over
an Iceberg catalog cannot create views there, so the task fails; keep the result as a table with
`OVERWRITE_TABLE`.

### Replacement failures and table properties

`CREATE_TABLE` and `OVERWRITE_TABLE` stage the SELECT before changing the target. The warehouse
then protects publication using the strategy below. A rejected SELECT or a failed publication
retains the old rows; successful replacements report the staged row count.

A replacement whose SELECT returns no rows empties the target, which is right for a source
that can be empty. Where an empty result means the source failed, set `ALLOW_EMPTY = false`:
the task then fails before the target changes, naming the task and target, and the last good
rows stay. `CREATE_TABLE` does not create a missing target from an empty SELECT either.

| Warehouse | Publication strategy |
|---|---|
| PostgreSQL and native DuckDB | The replacement runs inside one transaction. An exception rolls back the old rows and definition. `CREATE_TABLE` carries the table comment; it refuses partitioned PostgreSQL parents. |
| Snowflake native tables | `CREATE OR REPLACE TABLE AS SELECT` carries the existing table properties and grants; `INSERT OVERWRITE INTO` retains the definition for overwrite. |
| Databricks Delta and Delta with Iceberg compatibility | `CREATE OR REPLACE TABLE AS SELECT` carries the existing table properties; `INSERT OVERWRITE TABLE` retains the definition for overwrite. |
| Trino Iceberg | `CREATE OR REPLACE TABLE AS SELECT` publishes one replacement, retaining the declared properties, partitioning and table comment. Overwrite casts each value to its target type. |
| DuckDB over Iceberg and Snowflake Iceberg | A prepared candidate replaces the target after its original object has been retained under a recovery name. Overwrite first copies the old rows and restores them into the existing definition if a later statement fails. |

Atomic CTAS refuses column constraints, defaults or comments that it cannot carry forward.
Use a write that retains the existing definition; on Snowflake and Databricks,
`OVERWRITE_TABLE` does this. On DuckDB over Iceberg, `CREATE_TABLE` carries table properties
but refuses partitioning, sort order and column metadata; use `OVERWRITE_TABLE` for those tables.
Snowflake Iceberg replacement refuses customer storage, clustering and column metadata it
cannot reproduce. Replacement at an explicitly supplied existing storage path is refused;
use overwrite to retain that table's location. PostgreSQL and native DuckDB still rebuild the
columns for `CREATE_TABLE`, so indexes, grants and column metadata are not copied.

The recovery strategy is compensation, with a brief window during rename or truncate when
readers can see a missing or empty target. It restores the original on a caught exception;
a hard process exit or outage can interrupt recovery. If restoration fails, the error names
`<target>__etl_keep_<token>`, which is retained for manual recovery. Stop writers and restore
that original object or its rows before retrying. A successful non-transactional publication
remains successful if scratch or backup cleanup fails; the warning names the table to remove.

### Creating tables

Only `CREATE_TABLE` and `SETUP_TABLE` create tables, and `CREATE_VIEW` creates views. Every other
action needs its target to exist, and fails with the remedy when it does not. Give each table a `SETUP_TABLE` task that runs before
its writers, or create the table yourself with the columns below.

`SETUP_TABLE` works out the audit columns from the other SQL tasks in the pipeline with the same
`TARGET_OBJECT` that write rows to it. It fails when they write with actions that need different
audit columns, such as an `SCD1_MERGE` and an `APPEND_TABLE` on one table, and when none writes
it, as when another pipeline or a script fills the table: then set `SETUP_FOR` to the writing
action.

`SETUP_TABLE` builds the table only from its contract, the target's active rows in
`columns.csv`: in `COLUMN_POSITION` order, each with its `DATA_TYPE`
([types that work on every warehouse](lineage.md#source-definitions-and-stars)), and `NOT NULL`
where `NULLABLE_FLAG` is `N`. Then come `EC_PIPELINE_RUN_ID`, the writing action's audit columns and
`EC_ROW_ID`, which etl-craft adds itself. It fails before any DDL, naming the target and the fix,
when the target has no contract, or when the contract lists a column etl-craft adds (such as
`EC_PIPELINE_RUN_ID` or `EC_CREATED_BY`); `etl-craft validate` reports both too. To adopt an existing
table, `etl-craft config export` writes the business columns of each `SETUP_TABLE` target that
exists and has no contract yet.

`MERGE_KEY` and `MERGE_COMPARE_COLUMNS` are column lists separated by `|`, such as
`customer_id|region`. Each list must name each column once: `customer_id|CUSTOMER_ID` is a
repeat too, since unquoted column names compare case-insensitively. The error names the task,
parameter and repeated column; remove the repeated entry while keeping the intended order.
These settings stay in `CFG_TASK_PARAMETERS` and `task_parameters.csv`. The reader preserves
valid list order and spelling; it never silently deduplicates or sorts the list.

A row counts as changed when the MD5 of its compare columns (`EC_ROW_HASH`)
differs from the target's. Every merge key column must be set: a row with a NULL in one would
match no target row, so the merges and `DELETE_ROWS` fail on it, with the count. A key that
`DELETE_ROWS` flagged deleted comes back when a merge's SELECT returns it again: `SCD1_MERGE`
updates it with `EC_DELETE_FLAG = 'N'` and `EC_ACTIVE_FLAG = 'Y'`; `SCD2_MERGE` inserts a new live
version. A soft `DELETE_ROWS` sets `EC_DELETE_FLAG = 'Y'` and `EC_ACTIVE_FLAG = 'N'` on current live
rows only. It leaves already deleted rows and closed SCD2 history unchanged, including their
audit stamps. Reviving an inactive deleted SCD2 key counts as one insert and no version closure.
Both SCD actions preserve creation stamps and stamp updates; unchanged input writes nothing.
SCD1 and SCD2 must not share a target, even though their audit column sets match.

### Human corrections

SCD targets on every supported warehouse and format can retain authorized human corrections across ETL
refreshes, with row/value locks and independent column provenance. See
[Protecting human SCD edits](human-overrides.md) for the admin service/API, effective hashes,
delete behavior and the atomicity/outside-writer contract. Ordinary non-SCD tables gain no locks.

### Change hash version 2

`EC_ROW_HASH` remains a 32-character MD5 digest. Its input encodes each compare column as `N`
for NULL, or `V<character-length>:<canonical-value>` for a non-NULL value, in the configured
column order. NULL and empty text are distinct; embedded separators and Unicode text cannot
shift column boundaries. Booleans use `true`/`false`, dates use `YYYY-MM-DD`, timestamps use UTC
ISO text with six fractional digits, and decimals keep their declared scale, including trailing
zeroes. Naive timestamps represent UTC. Every new warehouse connection starts in UTC, and the
hash expressions normalize timestamps even if the session time zone is changed afterwards.

Floating-point compare columns are refused: cast them to `DECIMAL(p,s)` in the SELECT and use
that declared decimal type in the target. Decimal columns without a declared scale and
unsupported types such as arrays are refused too; cast them to a supported scalar type.

A fresh `SETUP_TABLE` target for a merge records hash version 2 after its warehouse transaction
commits. Existing targets have an unknown or older version and refuse merges until upgraded:

```bash
etl-craft rehash --target sales.customers --dry-run
etl-craft rehash --target sales.customers
```

The command reads the active merge tasks for that qualified target; they must declare one
common ordered `MERGE_COMPARE_COLUMNS` list. Dry-run validates the types and prints the
planned mutation and row count without changing hashes or their version. Rehash uses one
target MERGE (a transactional UPDATE on PostgreSQL before 15), including inactive SCD2 history.
It changes `EC_ROW_HASH` and the engine-managed protection fingerprint/request stamp, preserving
business values, ordinary audit columns and existing per-cell locks and writers. Hash-only
PENDING intent precedes the warehouse commit; COMMITTED and version 2 in
`SYS_TARGETS` are recorded together afterwards. If the process dies between
commits, recovery reads the request stamp and publishes the version before another mutation.
Target locks coordinate SQL writes and rehashing. Dropping or replacing a target clears its
recorded hash version.

### Correcting an existing repeated compare column

Removing a repeated `MERGE_KEY` entry does not change the hash contract. Removing a repeated
`MERGE_COMPARE_COLUMNS` entry does: old `EC_ROW_HASH` values include that column more than once.
Fixing the parameter alone would make unchanged rows look changed on the next merge.

1. Pause every pipeline that writes the target and let its active writes finish. Coordinate
   external writers too; do not resume writes until the correction and rehash are complete.
2. Remove repeated compare entries from the task parameters, keeping the intended remaining
   order. All active merge tasks sharing the target must use the same ordered compare list.
   Apply the configuration and run `etl-craft validate`.
3. Run `etl-craft rehash --target sales.customers --dry-run`, then the same command without
   `--dry-run`. Use the same qualified target identity as its writers. Rehash changes only
   stored hashes, including inactive SCD2 history; it preserves business values and audit
   fields. Do this even when the target already reports hash version 2.
4. Resume the pipelines. Unchanged input now leaves rows and SCD2 versions untouched.

For example, correct `name|city|NAME` to `name|city`, then rehash. Do not reorder it to
`city|name`: ordered compare values define the hash. No schema migration or new config file
is needed, and existing valid contracts require no rehash.

### Joined merge updates

SCD1 updates and inserts use one target `MERGE`. SCD2 closes changed active versions and
inserts their successors in one target `MERGE`, including on Iceberg and Delta, so a failed
statement cannot publish only the closed versions. PostgreSQL before version 15 uses separate
statements in one transaction instead. Staging, rejects and the later Engine DB outcome commit
are separate from this target-statement guarantee; existing protection support is unchanged.
Every merge-key column participates in the join. `PRESERVE_TARGET` still keeps target values
where SCD1 source values are NULL and hashes the values actually stored; unchanged rows keep
their audit fields. PostgreSQL indexes the stage's merge keys and runs `ANALYZE` before joined
updates so the planner has current stage statistics.

`DUPLICATE_COUNT` counts source rows removed by `MERGE_DEDUPE_ORDER` after load
rejects. A measured batch with no removals reports zero. A merge without an order,
and actions without merge dedupe, leave the count unknown. Unchanged target rows and
older SCD2 versions do not contribute. Stewardship merges count within each file and sum
those counts for the attempt. A later file winning the same key does not add a duplicate.

### Load rules

A messy source need not fail the whole load, and strict defaults stop silent truncation or
ambiguous date parsing on every warehouse. Declare per-task, per-column rules in
`config/load_rules.csv` (`CFG_LOAD_RULES`) for `APPEND_TABLE`, `OVERWRITE_TABLE`, `SCD1_MERGE`,
and `SCD2_MERGE`:

- **Problems:** `TEXT_TOO_LONG`, `BAD_DATE`, `BAD_NUMBER`, `BAD_VALUE`, `EMPTY_TEXT`,
  `NULL_VALUE`, `NULL_KEY`, `DUPLICATE_KEY`, `VALUE_CHANGES`.
- **Actions:** `FAIL` (default for every problem except `VALUE_CHANGES`, which defaults to
  `LOAD`), `REJECT` (set the row aside in `<target>__rejects`), `TRIM` (truncate text to the
  declared length for `TEXT_TOO_LONG`), `SET_NULL` (store `NULL` for nullable non-key columns),
  and `LOAD` (for `VALUE_CHANGES`).
- **Precedence:** a rule that names `COLUMN_NAME` beats a rule with empty `COLUMN_NAME` (every
  column). When a row has several problems, `FAIL` beats `REJECT`, and `REJECT` beats `TRIM` and
  `SET_NULL`. The first problem met is the one counted.
- **`ROW_LIMIT`:** required on every `REJECT`, `TRIM`, and `SET_NULL` rule (a whole number of
  rows such as `100`, or a percentage `0%`–`100%` of the staged rows). Each rule counts the rows
  it acts on. Over any rule's limit, the task fails without writing the target, naming the
  exceeded rule, count, limit, and most common reasons; rejected rows are still set aside unless
  `SKIP_REJECTS_OVER_LIMIT = true`.
- **Date formats:** set `DATE_FORMAT` (for example `DD/MM/YYYY`, `DD/MM/YYYY HH24:MI:SS`,
  `EPOCH_SECONDS`, `EPOCH_MILLIS`) and optional IANA `TIMEZONE` (for example `Asia/Kolkata`) on
  a `BAD_DATE` rule. Without `DATE_FORMAT`, text values for `DATE` and `TIMESTAMP` columns load
  only as ISO 8601 (`YYYY-MM-DD`).
- **Strict defaults without rules:** even with no `load_rules.csv` rows, text longer than the
  declared length in `columns.csv` fails on DuckDB, Iceberg, and Databricks as well as PostgreSQL
  and Snowflake; non-ISO text dates (such as `05/06/2026`) fail; whole-number and decimal columns
  refuse exponents (such as `1e5`), `NaN`/`Infinity` (from text in any case/sign or from a
  `FLOAT`/`DOUBLE` column, while `FLOAT`/`DOUBLE` target columns keep them), and values beyond
  the range of the `INT`, `SMALLINT`, or `BIGINT` that `columns.csv` declares (also on Snowflake,
  where the column itself is wider; declare `BIGINT` instead); `BOOLEAN` text other than
  `true`/`false`, `t`/`f`, `yes`/`no`, `y`/`n`, and `1`/`0` fails (so `'on'` and `'off'` fail);
  numbers and booleans with spaces around them, and `'1.'`, fail (use `TRIM` or a cast in the
  `SELECT`); and `VALUE_CHANGES` still loads. Python landing tasks (`task.replace_landing`) share
  the same `config/load_rules.csv` rules and defaults.
  Columns that are already the target type and enforced by the warehouse run no extra screening
  statement.

Example `config/load_rules.csv` covering phone numbers, postcodes, and `DD/MM/YYYY` dates:

```csv
PIPELINE_CODE,TASK_CODE,COLUMN_NAME,PROBLEM,ACTION,ROW_LIMIT,DATE_FORMAT,TIMEZONE,ACTIVE_FLAG
SALES,load_customers,phone,BAD_NUMBER,REJECT,1%,,,Y
SALES,load_customers,postcode,TEXT_TOO_LONG,TRIM,100,,,Y
SALES,load_customers,signup_date,BAD_DATE,REJECT,0.5%,DD/MM/YYYY,,Y
SALES,load_customers,,DUPLICATE_KEY,REJECT,10,,,Y
```

The rows that fit load, cast to the target's types (checked on stored values so `'0044'` and
`'44'` are the same `BIGINT` key, and a value emptied by `SET_NULL` is `NULL`). Rejected rows
go to `<target>__rejects` in the target's schema, storing every column as text:

| Column | Holds |
|---|---|
| the SELECT's columns | each value as text, as the SELECT returned it |
| `EC_PIPELINE_RUN_ID`, `EC_PIPELINE_ID`, `EC_TASK_RUN_ID` | the run and task run that set the row aside |
| `EC_CREATED_AT`, `EC_CREATED_BY` | when, and the warehouse user the task ran as |
| `EC_REJECT_REASON` | why, such as `BAD_DATE: expected ISO 8601 date (YYYY-MM-DD)` or `NULL_KEY: NULL in MERGE_KEY` |
| `EC_REJECT_COLUMN` | the column that failed; the key columns for a duplicate key |

The engine creates the rejects table the first time a row is set aside and adds a column when
the SELECT returns a new one. An attempt replaces its task run's earlier rejects, so a retry
never doubles them. Per-rule row counts are committed atomically in `AUD_LOAD_RULE_COUNTS` with
the attempt's outcome (on both `SUCCESS` and `FAILED`) and shown by `status` and `explain`.

To relax limits for one run without editing `load_rules.csv`, pass `--param TASK.ROW_LIMIT=5%`
(which overrides every active limited rule of that task). Projects that still set the retired
`REJECT_LIMIT` parameter are refused with the exact `load_rules.csv` rows to write instead.

```sql
-- Rows set aside by the latest run of a task
SELECT EC_REJECT_COLUMN, EC_REJECT_REASON, COUNT(*) AS rows_set_aside
FROM sales.orders__rejects
WHERE EC_TASK_RUN_ID = 412
GROUP BY EC_REJECT_COLUMN, EC_REJECT_REASON;
```

### Optional parameters

| Parameter | Applies to | Effect |
|---|---|---|
| `MERGE_DEDUPE_ORDER` | the merges | when the SELECT returns a merge key more than once, keep the first row in this order, such as `updated_at DESC`; without it, duplicate keys fail the task. An order that ties between rows that differ fails the task too: add a column that breaks the tie |
| `SKIP_REJECTS_OVER_LIMIT` | `APPEND_TABLE`, `OVERWRITE_TABLE` and the merges with load rules | `true` writes nothing, rejects included, when a load rule exceeds its `ROW_LIMIT`; otherwise rejected rows are still set aside. The task fails either way |
| `SETUP_FOR` | `SETUP_TABLE` | the action whose audit columns the table gets: `CREATE_TABLE`, `OVERWRITE_TABLE`, `APPEND_TABLE`, `SCD1_MERGE` or `SCD2_MERGE` |
| `ALLOW_EMPTY` | `CREATE_TABLE`, `OVERWRITE_TABLE` | `false` fails the task, before the target changes, when the SELECT returns no rows; absent or `true` replaces the target with no rows. See [Replacement failures](#replacement-failures-and-table-properties) |
| `SCHEMA_EVOLUTION` | `OVERWRITE_TABLE` and the merges | `true` appends nullable columns the SELECT returns but the target lacks, with their complete types |
| `PRESERVE_TARGET` | `SCD1_MERGE` | `true` keeps the target's value where the SELECT returns NULL. An optional `BLANK_COLUMNS` column of the SELECT names the cells to set to NULL instead, separated by `\|` ([clearing cells](stewardship.md#correcting-single-cells-and-clearing-them)) |
| `HARD_DELETE` | `DELETE_ROWS` | `true` deletes rows instead of flagging them |
| `SECURE_VIEW` | `CREATE_VIEW` | `true` creates a secure view: `SECURE` on Snowflake, `security_barrier` on PostgreSQL; other warehouses have none, and the task fails |
| `TABLE_FORMAT` | all | `NATIVE` or `ICEBERG`, for this task's target, where the warehouse lets a task choose |
| `EXTERNAL_LOCATION` | tables it creates, on Databricks and Trino (Iceberg) | where the table's files live, such as `s3://lake/sales/orders` |
| `EXTERNAL_VOLUME`, `BASE_LOCATION` | tables it creates, on Snowflake Iceberg | the customer volume and the path in it; set both, or neither for Snowflake-managed storage |
| `CATALOG` | tables it creates, on Snowflake Iceberg | a catalog integration for an externally managed Iceberg catalog |

A storage parameter a warehouse does not use fails the task rather than being ignored: the table
would otherwise land somewhere other than intended. Schema evolution adds columns in place, retaining the table's storage location. See
[Warehouses](../connectors/warehouses.md#storage-outside-the-warehouses-own) for each warehouse.

Yes/no parameters take `true` or `false`; anything else fails the task.

### One table format per target

A task resolves its format from `TABLE_FORMAT`, or from `Warehouse.Table_format` when the
parameter is absent. `etl-craft validate` compares active SQL writers across pipelines: every
writer and setup task on the same qualified target must resolve to the same format. Case
variants and targets qualified with the active database refer to the same table; an explicitly
different database refers to another target. Validation reads metadata without connecting to
the warehouse, so it cannot inspect tables created outside the engine.

Before `CREATE_TABLE`, `SETUP_TABLE`, `OVERWRITE_TABLE` or either merge acts on an existing
target, the engine checks its format under the target mutation lock. A mismatch fails before
the source is staged or the target is changed, including a setup that would otherwise do
nothing. Set `TABLE_FORMAT` to the existing format, or choose another target. Changing the
parameter is not a table migration.

Databricks distinguishes ordinary Delta (`NATIVE`) from Delta with UniForm Iceberg reads
(`ICEBERG`) using [table details](https://docs.databricks.com/aws/en/delta/iceberg-reads).
Snowflake reads [the table's `IS_ICEBERG` flag](https://docs.snowflake.com/en/sql-reference/info-schema/tables)
in its own database. Warehouses with only one supported table format use that fixed format.

### The columns the engine adds

After the SELECT's own columns, every table the engine creates has:

| Column | Added by |
|---|---|
| `EC_PIPELINE_ID`, `EC_PIPELINE_RUN_ID`, `EC_TASK_RUN_ID` | every action |
| `EC_UPDATED_AT` | `OVERWRITE_TABLE` |
| `EC_CREATED_AT` | `APPEND_TABLE` |
| `EC_ROW_HASH`, `EC_CREATED_AT`, `EC_CREATED_BY`, `EC_UPDATED_AT`, `EC_UPDATED_BY`, `EC_DELETE_FLAG`, `EC_ACTIVE_FLAG` | `SCD1_MERGE`, `SCD2_MERGE` |
| `EC_ROW_ID` | every action; a generated key that business rules refer to |

`EC_PIPELINE_ID` identifies the pipeline definition, `EC_PIPELINE_RUN_ID` its execution, and
`EC_TASK_RUN_ID` the task execution that last inserted or changed the row. All three are BIGINT
columns. Merge updates, closed SCD2 versions and soft deletes stamp the executing task's
identities; unchanged rows retain their provenance. `EC_CREATED_BY` and `EC_UPDATED_BY` hold the
warehouse user the engine connects as.

`EC_ROW_ID` is an internal key, not a business key or a gap-free row counter. It is computed the
same way on every warehouse: `EC_ROW_ID = EC_TASK_RUN_ID × 2^32 + n`, where `EC_TASK_RUN_ID` is the task
run that wrote the row and `n` numbers its rows. `EC_ROW_ID / 2^32` therefore names the writing task
run. Task run IDs are unique and only increase, so an ID is never reused: not after a replace, a
drop and recreate, a hard delete or a warehouse restore, and nothing about it is stored in the
Engine DB. A write continues after the largest ID its task run already holds in the target, so a
retry after a committed write, or a second landing item in the same run, never repeats one.
Writes outside a task run (`seed` loads during `deploy`, `adopt`) use their audited request ID,
negated, so their IDs are negative and never meet a task run's.

Limits: fewer than 2^32 rows per task run and target, and task run and request IDs below 2^31.
A write past the first limit fails before it writes, naming the target and the count.

Targets have a plain `BIGINT` `EC_ROW_ID` column, a primary key where the warehouse enforces keys
(PostgreSQL, native DuckDB). The target mutation lock coordinates writes with table replacement
and hash upgrades. Targets created by earlier etl-craft builds with an identity or sequence
`EC_ROW_ID` cannot be replaced atomically on Databricks and Snowflake: recreate them.

## When the target and the SELECT disagree

Before `OVERWRITE_TABLE` or a merge writes a row, the target is compared with the SELECT, and the
task fails with the reason when:

- the target lacks a column the action maintains, such as `EC_ROW_HASH` for a merge: run a
  `SETUP_TABLE` task for it, or add the column;
- the target has a column the SELECT no longer returns: columns are never dropped, so return it,
  NULL if need be;
- the SELECT returns a new column and `SCHEMA_EVOLUTION` is not `true`.

With `SCHEMA_EVOLUTION = true`, new columns are appended with `ALTER TABLE ... ADD COLUMN`.
They are nullable and NULL in existing rows. The engine reads complete types from the materialized
stage, preserving precision, scale, declared lengths and nested types where the warehouse supports
them. It keeps the existing table, rows, `EC_ROW_ID` values, storage location, comments, grants,
partitioning and snapshot history. An overwrite still replaces rows using its publication strategy.
Writes name their columns explicitly, so the SELECT's order need not match the table's order.

Evolution never changes an existing column's type. With `SCHEMA_EVOLUTION = true`, the engine
compares the complete types of existing business columns even if no columns need adding, and
refuses differences before any additions. The error names the target, column and both types:
cast the SELECT to the target's declared type or migrate that column explicitly. Without schema
evolution, ordinary writes retain the warehouse's existing conversion behavior.

The warehouse's stored types govern evolution: DuckDB normalizes `CHAR` and bounded `VARCHAR`
to `VARCHAR`, and Iceberg stores strings without declared lengths. DuckDB over Iceberg cannot
add nested columns with `ALTER TABLE`; the engine refuses a batch containing such an addition
before adding any columns. Add arrays, maps or structs through a capable catalog engine, such
as Trino, then return those columns from the SELECT.

All types are checked before additions begin. PostgreSQL and native DuckDB roll back additions
if the action fails. On warehouses whose DDL commits independently, a failure during additions
or a later write can leave some nullable new columns in place; existing rows survive the failed
addition. Retry the same SELECT to complete from the current column set. Evolution does not
rebuild the table as a fallback.

## Logs and counts

Every statement is logged with what it does, the rows the database reports and how long it took;
`--log-level DEBUG` adds the SQL itself:

```
INFO etl_craft.handlers.sql [task_run_id=412 pipeline=SALES task=load_customers ...]: SCD1_MERGE analytics.sales.customers from SCRIPT_FILE='sql_scripts/customers.sql' on PostgreSQL
INFO etl_craft.handlers.sql.session [...]: stage the SELECT (0.84s)
INFO etl_craft.handlers.sql.session [...]: changed rows = 12
INFO etl_craft.handlers.sql.session [...]: update changed rows: 12 row(s) (0.21s)
```

When a statement fails, the task fails with the action, the target and the step, followed by the
database's own message, and the failing SQL is written to the attempt's log:

```
SCD1_MERGE analytics.sales.customers: stage the SELECT failed: UndefinedTable: relation "raw.custmers" does not exist
```

`AUD_TASK_RUNS` records the source, target, insert, update and delete counts, and
`ROWS_WRITTEN`, their sum of inserts, updates and deletes, which a `HAS_DATA` dependency reads.
Each count comes from its own `COUNT(*)` query, not from the driver.

## Running a task again

On PostgreSQL and DuckDB an action's statements commit or roll back together. Trino, Databricks
and Snowflake commit each statement, so an action that fails part-way can leave its work half
done. Every action works out what to do from the target's current state, so running the task
again completes it. Scratch tables the action creates (`etl_stage_<task_run_id>_<token>` and similar,
with a token of its own per attempt) are dropped even when it fails. Where the warehouse has no
temporary tables (Trino, Databricks) they are created in the target's schema.

A try can also commit its rows and be lost before it reports them, when its process is killed for
example. A later try of a merge or a soft `DELETE_ROWS` finds nothing left to change, so it counts
every row its task run wrote: the counts stay right, and tasks that wait for `HAS_DATA` still run.
The same holds when you rerun one that already succeeded. A hard delete leaves no row to count, so
its later try reports only what it deleted itself. Give a task that must follow a `HARD_DELETE` the
`SUCCESS` condition.

### Retrying an append

Every new SQL target includes `EC_TASK_RUN_ID BIGINT`. An append stamps each inserted row with its
existing task-run identity, alongside `EC_PIPELINE_ID` and `EC_PIPELINE_RUN_ID`. Under the target
mutation lock, an append first stages its SELECT, deletes rows with that task run's `EC_TASK_RUN_ID`,
then inserts the staged batch. Retrying the same task run replaces its earlier attempt's rows;
other task runs and historical rows with NULL task-run identities remain untouched. A new pipeline
run gets a new task-run identity and appends another batch. An empty retry removes its earlier
batch. `insert_count` and `ROWS_WRITTEN` describe the inserted batch, not the retry cleanup.

PostgreSQL and native DuckDB commit the delete and insert together. On warehouses that commit
each statement, a failure between them can leave the batch absent until its retry completes.
`EC_ROW_ID` values may change when a batch is replaced; they are internal keys, not stable source
identities. Writers outside etl-craft do not participate in the target lock.

An append refuses a target without `EC_TASK_RUN_ID`, because a retry could duplicate rows, and every
action refuses a target that lacks the columns it maintains. `SCHEMA_EVOLUTION` adds only the
SELECT's own columns.

## Adopting an existing table

`etl-craft adopt-target` takes over a table that etl-craft did not create, such as one from a
previous ETL tool, as the target of its configured SQL writer (`APPEND_TABLE`,
`OVERWRITE_TABLE`, `SCD1_MERGE` or `SCD2_MERGE`, directly or through `SETUP_FOR`). It needs the admin
role and runs from the CLI or the browser UI's console; no page offers it:

```bash
etl-craft adopt-target --target sales.customers --dry-run
etl-craft adopt-target --target sales.customers
# Keep the original table as sales.customers_pre_adopt:
etl-craft adopt-target --target sales.customers --keep-original
# Map existing columns to the managed ones:
etl-craft adopt-target --target sales.customers --select "SELECT id, name, loaded_at AS EC_CREATED_AT, loaded_at AS EC_UPDATED_AT, CASE WHEN is_deleted THEN 'Y' ELSE 'N' END AS EC_DELETE_FLAG, CASE WHEN is_deleted THEN 'N' ELSE 'Y' END AS EC_ACTIVE_FLAG FROM sales.customers"
```

Adoption builds a new table with the writer's full managed shape and `EC_ROW_ID`, fills it in one
`INSERT` from the SELECT (default `SELECT * FROM` the target), checks the managed values and then
swaps it in under the target lock.

**By default the original table is dropped** once the adopted table replaces it. Pass
`--keep-original` to keep it as `<target>_pre_adopt`; adoption refuses when that name is already
taken. Either way, a failure before the swap leaves the original untouched.

The SELECT returns the business columns and, optionally, `EC_CREATED_AT`, `EC_CREATED_BY`,
`EC_UPDATED_AT`, `EC_UPDATED_BY`, `EC_ACTIVE_FLAG` and `EC_DELETE_FLAG`, which keep their values. Columns it
does not return start as the adoption time, the writer `adopt-target`, `EC_ACTIVE_FLAG = 'Y'` and
`EC_DELETE_FLAG = 'N'`. A NULL stamp or a flag other than `Y`/`N` refuses the adoption before the
swap. A table's own audit columns map by alias (`inserted_at AS EC_CREATED_AT`); columns already
named like managed ones map without one. The result and the dry run list which managed columns
come from the SELECT and which start with the defaults. The engine assigns `EC_ROW_ID`, `EC_ROW_HASH`,
the protection columns and the run identities,
which stay NULL for adopted rows; a SELECT returning any of them is refused.

Merge targets are then rehashed, which publishes hash version 2. Python script targets are not
adopted; give the script its own table. A target that already has every managed column is left
unchanged. A dry run validates the SELECT and prints the SQL; its request is still recorded in
`AUD_ACTIONS`.

