# Changelog

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.9.0a18] - 2027-01-02

### Fixed

- Python scripts that land rows with `replace_landing` work on an agent again. In 0.9.0a17 each one
  failed with `actor=None; expected an explicitly scoped account`, because the agent's task process
  did not name the engine as the account behind the rows it writes.

## [0.9.0a17] - 2027-01-02

### Added

- The documentation's [Engine DB schema](https://docs.etl-craft.dev/reference/engine-db-schema/)
  page says in one line what each table holds, draws the links between the tables of each area, and
  offers the whole list as a CSV file for Excel. It is generated from the schema of the release.
- `jdbc:generic:<SQLAlchemy name>://host:port/database` makes any database with standard SQL and a
  SQLAlchemy dialect the warehouse. All nine actions of managed SQL tasks run on it, with standard
  SQL only: every target is declared in `columns.csv`, loads are staged with the declared types, and
  merges compare columns instead of a stored hash. `doctor` and each task first refuse a database
  that keeps a rolled-back row, treats `a` and `A` as equal, or stores text in a number column.
  Python landings, load rules, business rules, seeds, SQL scripts and `EVENT_SQL` work there too.
  So do steward uploads with their locks, rejected rows and protection checks, and erasure. Bad dates
  and numbers can only fail a load, with the database's own message. Single-value edits and cloning
  are refused there by name. Tested on MySQL 8.4, PostgreSQL 16 and DuckDB.
- Load rules (`CFG_LOAD_RULES`, `config/load_rules.csv`) let managed SQL tasks (`APPEND_TABLE`,
  `OVERWRITE_TABLE`, `SCD1_MERGE`, `SCD2_MERGE`) and Python script landings
  (`task.replace_landing`) declare per-column or task-wide handling
  (`FAIL`, `REJECT`, `TRIM`, `SET_NULL`, `LOAD`) for `TEXT_TOO_LONG`, `BAD_DATE`, `BAD_NUMBER`,
  `BAD_VALUE`, `EMPTY_TEXT`, `NULL_VALUE`, `NULL_KEY`, `DUPLICATE_KEY`, and `VALUE_CHANGES`, with
  per-rule `ROW_LIMIT`, custom `DATE_FORMAT` (`DD/MM/YYYY HH24:MI:SS`, `EPOCH_SECONDS`,
  `EPOCH_MILLIS`) and IANA `TIMEZONE` on every warehouse. Landing rejects go to
  `<landing table>__rejects` scoped by `EC_LANDING_TASK_ID` (and `EC_ITEM_KEY` inside `fan_out`) so
  repeated files replace only their own rejects.
- `AUD_LOAD_RULE_COUNTS` records per-attempt row counts by column, problem, and action atomically
  with the attempt's outcome (on both `SUCCESS` and `FAILED`, locally and via remote agents,
  summing across `fan_out` items), surfaced in `status`, `explain`, the browser task panel (with
  Python landing reject breakdowns), and alerts via the new `$$load_rule_counts` token (included in
  the default alert body only when counts exist).
- `--param TASK.ROW_LIMIT=<count|pct%>` overrides every active limited load rule of a SQL or
  Python landing task for one run.
- Whole finite numeric cells stored with scientific notation in Excel workbooks (such as
  `9.1987654321E+11`) are now read as `int` by `UploadReader` while fractions (`1.5`) and text
  cells remain unchanged.
- `NaN` and `Infinity` (from text in any case/sign or from a `FLOAT`/`DOUBLE` column) are
  classified as `BAD_NUMBER` for `DECIMAL` and whole-number columns on every warehouse (including
  PostgreSQL, which previously loaded `NaN` into `DECIMAL`), while `FLOAT`/`DOUBLE` columns keep
  them.
- `WarehouseUnansweredError` (exit code `39`) distinguishes unanswered warehouse control requests
  (timeout, dropped connection, failed handshake) from HTTP refusals.

- `LOCK_LEVEL` in a steward's file says what each row locks: `COLUMN` (or empty) the cells it
  supplies, `ROW` the whole row, `NONE` nothing, releasing existing locks.
- A source row that a row lock keeps out is saved in `<target>__rejects` with the reason
  `ROW_LOCKED: row locked by <account>`, and counted as rejected.
- The rows that break a `REJECT` row rule are copied into `<checked table>__rejects` with the reason
  `BUSINESS_RULE: <rule name>`, one copy per broken rule, and counted as rejected by the rules task.
  They now count in run statistics, in alerts on rejected rows and in conditions such as
  `check_orders.REJECTED > 0`. The warehouse user of a rules task needs the right to create and write
  tables in the checked table's schema.
- `BLANK_COLUMNS`, an optional column of a `PRESERVE_TARGET` merge's SELECT, names the cells to set
  to NULL, so an upload can both leave cells unchanged and clear them, for every type.

### Changed

- **Breaking:** tables, columns and stored values have clearer names before 0.9.0 fixes them. `CFG_`
  tables hold what people set, `AUD_` tables what happened and the new `SYS_` tables what the
  engine needs to work; table names are plural; moments end in `_AT`, days in `_DATE`, Y/N columns
  in `_FLAG`, categories in `_TYPE`, and who did something in `_BY` with `_BY_TYPE`. Create a new
  Engine DB, as after every alpha. Deploy refuses an old column name in a config file and names the
  new one. Change your own SQL, project migrations and dashboards with these lists:
  - **Config files:** `tasks.csv` loses the old `TASK_TYPE` (`INGESTION` or `ETL`, which decided
    nothing), and its `HANDLER` is now `TASK_TYPE`.
    - `business_rules.csv`: `BUSINESS_RULE_KEY_COLUMN` → `RULE_KEY_COLUMN`, `BUSINESS_RULE_LEVEL`
      → `RULE_LEVEL`, `BUSINESS_RULE_NAME` → `RULE_NAME`, `BUSINESS_RULE_SQL` → `RULE_SQL`,
      `BUSINESS_RULE_TYPE` → `RULE_TYPE`, `CATALOG_NAME` → `TARGET_CATALOG_NAME`, `SCHEMA_NAME` →
      `TARGET_SCHEMA_NAME`, `SEQUENCE_NUMBER` → `WAVE_NUMBER`, `TABLE_NAME` → `TARGET_TABLE_NAME`
    - `columns.csv`: `IS_NULLABLE` → `NULLABLE_FLAG`
    - `pipelines.csv`: `BLOCK_ON_REPARSE_ERROR` → `BLOCK_ON_REPARSE_ERROR_FLAG`, `CATCHUP` →
      `CATCHUP_FLAG`, `CONSUME_REPAIRS` → `CONSUME_REPAIRS_FLAG`, `NON_BUSINESS_DAY` →
      `NON_BUSINESS_DAY_POLICY`, `SLA_IN_HOURS` → `SLA_HOURS`
    - `tables.csv`: `OBJECT_KIND` → `OBJECT_TYPE`
  - **Columns etl-craft adds to warehouse tables** start with `EC_`, so they cannot clash with
    yours. `$$` variables and `PIPELINE_RUN_ID_FILTER` keep their names. Recreate the tables of an
    alpha, or rename their columns:
    `ROW_ID` → `EC_ROW_ID`, `HASH_KEY` → `EC_ROW_HASH`, `CREATE_DATE` → `EC_CREATED_AT`,
    `UPDATE_DATE` → `EC_UPDATED_AT`, `CREATED_BY` → `EC_CREATED_BY`, `UPDATED_BY` →
    `EC_UPDATED_BY`, `ACTIVE_FLAG` → `EC_ACTIVE_FLAG`, `DELETE_FLAG` → `EC_DELETE_FLAG`,
    `PIPELINE_ID` → `EC_PIPELINE_ID`, `PIPELINE_RUN_ID` → `EC_PIPELINE_RUN_ID`, `TASK_RUN_ID` →
    `EC_TASK_RUN_ID`, `REJECT_REASON` → `EC_REJECT_REASON`, `REJECT_COLUMN` → `EC_REJECT_COLUMN`,
    `ETL_PROTECTION` → `EC_PROTECTION`, `ETL_ROW_FINGERPRINT` → `EC_ROW_FINGERPRINT`,
    `ETL_PROTECTION_REQUEST_ID` → `EC_PROTECTION_REQUEST_ID`; archive columns `_ETL_ARCHIVE_*` →
    `EC_ARCHIVE_*`.
  - **Engine DB tables** (each `AUD_CFG_*_HISTORY` table follows its `CFG_` table):
    `AUD_PIPELINES_RUN_LOG` → `AUD_PIPELINE_RUNS`; `AUD_TASK_RUN_LOG` → `AUD_TASK_RUNS`;
    `AUD_PIPELINE_PAUSES` → `AUD_PAUSES`; `AUD_BUSINESS_RULES_RUN_LOG` → `AUD_BUSINESS_RULE_RUNS`;
    `AUD_BUSINESS_RULES_RESULTS` → `AUD_BUSINESS_RULE_FLAGS`; `AUD_DEPENDENCY_CONSUMPTION` →
    `AUD_CONSUMED_RUNS`; `AUD_EVENT_FILES` → `AUD_CONSUMED_FILES`; `AUD_EVENT_KEYS` →
    `AUD_CONSUMED_KEYS`; `AUD_ATTEMPT_ACKNOWLEDGEMENTS` → `AUD_ATTEMPT_END_CHECKS`;
    `AUD_DOCS_PUBLICATION` → `AUD_DOCS_PUBLICATIONS`; `AUD_TASK_DOCUMENTATION` →
    `AUD_TASK_DOCUMENTATION_VERSIONS`; `AUD_ALERT_EVENT_DELIVERIES` → `AUD_ALERT_DELIVERIES`;
    `SCHEMA_MIGRATIONS` → `AUD_MIGRATIONS`; `CFG_ACCESS_BINDINGS` → `CFG_ACCESS_GRANTS`;
    `CFG_PIPELINE_DEPENDENCY` → `CFG_PIPELINE_DEPENDENCIES`; `CFG_TASK_DEPENDENCY` →
    `CFG_TASK_DEPENDENCIES`; `AUD_TASK_OFFSET_TRACKER` → `SYS_TASK_OFFSETS`; `AUD_COLUMN_LINEAGE`
    → `SYS_LINEAGE_CACHE`; `AUD_RETENTION_FILES` → `SYS_PENDING_LOG_DELETIONS`;
    `AUD_RETENTION_TICKS` → `SYS_LAST_PURGES`; `AUD_RETENTION_ARCHIVES` → `SYS_PENDING_ARCHIVES`;
    `AUD_CLONE_STATE` → `SYS_CLONE_TABLES`; `AUD_TARGET_HASH_VERSION` and
    `AUD_TARGET_VIEW_STATEMENT` → one table, `SYS_TARGETS`; and, with `AUD_` → `SYS_` only,
    `AGENTS`, `AGENT_REQUEST_RECEIPTS`, `ATTEMPT_LOG_CHUNKS`, `CLONE_CHANGES`,
    `CONNECTION_RESERVATIONS`, `CONTROLLERS`, `ENGINE_IDENTITY`, `GATE_WAITS`, `HELD_POSITIONS`,
    `RESOURCE_LOCKS`, `SCHEDULE_CURSORS`, `TEAM_TABLES`.
  - **Engine DB columns, in every table that has them:** `CREATE_DATE` → `CREATED_AT`,
    `UPDATED_DATE` → `UPDATED_AT`, `START_DATE` → `STARTED_AT`, `END_DATE` → `ENDED_AT`,
    `*_BY_KIND` → `*_BY_TYPE`, and the engine's own change time `UPDATED_AT` → `ROW_CHANGED_AT`.
  - **Engine DB columns, per table:**
    - `AUD_ACTIONS`: `ACTOR` → `REQUESTED_BY`, `ACTOR_KIND` → `REQUESTED_BY_TYPE`
    - `AUD_AGENT_COMMANDS`: `ACTOR` → `REQUESTED_BY`, `ACTOR_KIND` → `REQUESTED_BY_TYPE`
    - `AUD_ALERT_DELIVERIES`: `EVENT_ID` → `ALERT_ID`, `STATUS_CODE` → `HTTP_STATUS`
    - `AUD_ATTEMPT_END_CHECKS`: `ACTOR` → `CONFIRMED_BY`, `EVIDENCE_KIND` → `CONFIRMATION_TYPE`,
      `KIND` → `CHECKED_PART`, `OBSERVED_AT` → `CONFIRMED_AT`
    - `AUD_BUSINESS_RULE_FLAGS`: `BUSINESS_RULE_KEY` → `FLAGGED_KEY`, `BUSINESS_RULE_RESULT_ID` →
      `BUSINESS_RULE_FLAG_ID`
    - `AUD_BUSINESS_RULE_RUNS`: `PASSED` → `PASSED_FLAG`
    - `AUD_CONSUMED_RUNS`: `CONSUMPTION_ID` → `CONSUMED_RUN_ID`
    - `AUD_DOCS_PUBLICATIONS`: `FIRST_PUBLISHED` → `FIRST_PUBLISHED_AT`, `LAST_PUBLISHED` →
      `LAST_PUBLISHED_AT`
    - `AUD_ERASURE_SUBJECTS`: `KEY_CHECK` → `PRIVACY_KEY_CHECK`, `WRITE_ACTION` → `ERASURE_ACTION`
    - `AUD_EVENT_FILE_DECISIONS`: `DECISION_ID` → `EVENT_FILE_DECISION_ID`
    - `AUD_GATE_DECISIONS`: `DECISION_ID` → `GATE_DECISION_ID`
    - `AUD_PIPELINE_REPARSES`: `ACTOR` → `REPARSED_BY`, `ACTOR_KIND` → `REPARSED_BY_TYPE`
    - `AUD_PIPELINE_RUNS`: `BACKFILL` → `BACKFILL_FLAG`, `EXCLUSIVE_RUN` → `EXCLUSIVE_FLAG`,
      `FULL_REFRESH` → `FULL_REFRESH_FLAG`, `OWNER_ID` → `LEASE_OWNER_ID`, `REPAIR_PENDING` →
      `REPAIR_PENDING_FLAG`, `TRIGGER_KIND` → `TRIGGER_TYPE`
    - `AUD_PROTECTION_EVENTS`: `EVENT_ID` → `PROTECTION_EVENT_ID`, `KEY_CHECK` →
      `PRIVACY_KEY_CHECK`, `KIND` → `EVENT_TYPE`, `RECOVERY_ACTOR` → `RECOVERED_BY`, `TARGET_ID` →
      `TARGET_NAME`
    - `AUD_SCRATCH_LEFTOVERS`: `EVENT_ID` → `SCRATCH_LEFTOVER_ID`, `EVENT_KIND` → `EVENT_TYPE`,
      `TARGET_ID` → `TARGET_NAME`
    - `AUD_TASK_ATTEMPTS`: `FIRST_ERROR_ERROR_CLASS` → `FIRST_ERROR_CLASS`,
      `LAST_ERROR_ERROR_CLASS` → `LAST_ERROR_CLASS`, `NOT_BEFORE` → `RETRY_NOT_BEFORE`, `OWNER_ID` →
      `LEASE_OWNER_ID`, `PEAK_RSS_BYTES` → `PEAK_MEMORY_BYTES`, `PID` → `PROCESS_ID`,
      `PROCESS_START` → `PROCESS_BIRTH`, `RETRYABLE` → `RETRYABLE_FLAG`, `SLOT_KIND` → `SLOT_TYPE`,
      `TASK_LOG` → `LOG_SUMMARY`
    - `AUD_TASK_DOCUMENTATION_VERSIONS`: `VERSION` → `VERSION_NUMBER`
    - `AUD_TASK_EVENTS`: `EVIDENCE` → `EVENT_DETAILS`
    - `AUD_TASK_ITEMS`: `ITEM_RECORD_ID` → `TASK_ITEM_ID`
    - `AUD_TASK_RUNS`: `TASK_LOG` → `LOG_SUMMARY`
    - `AUD_UPLOADS`: `ACCOUNT` → `UPLOADED_BY`
    - `CFG_ACCESS_GRANTS`: `BINDING_ID` → `ACCESS_GRANT_ID`, `GRANTEE_ROLE` → `ACCOUNT_ROLE`
    - `CFG_ACCOUNTS`: `ACCOUNT_KIND` → `ACCOUNT_TYPE`, `LOCKED_DATE` → `LOCKED_AT`,
      `MUST_CHANGE_PASSWORD` → `MUST_CHANGE_PASSWORD_FLAG`, `ROLE` → `ACCOUNT_ROLE`
    - `CFG_ALERT_CHANNELS`: `KIND` → `CHANNEL_TYPE`
    - `CFG_API_TOKENS`: `NAME` → `TOKEN_NAME`, `TOKEN_KIND` → `TOKEN_TYPE`
    - `CFG_BUSINESS_RULES`: `BUSINESS_RULE_KEY_COLUMN` → `RULE_KEY_COLUMN`, `BUSINESS_RULE_LEVEL`
      → `RULE_LEVEL`, `BUSINESS_RULE_NAME` → `RULE_NAME`, `BUSINESS_RULE_SQL` → `RULE_SQL`,
      `BUSINESS_RULE_TYPE` → `RULE_TYPE`, `SEQUENCE_NUMBER` → `WAVE_NUMBER`
    - `CFG_COLUMNS`: `IS_NULLABLE` → `NULLABLE_FLAG`
    - `CFG_PIPELINES`: `BLOCK_ON_REPARSE_ERROR` → `BLOCK_ON_REPARSE_ERROR_FLAG`, `CATCHUP` →
      `CATCHUP_FLAG`, `CONSUME_REPAIRS` → `CONSUME_REPAIRS_FLAG`, `NON_BUSINESS_DAY` →
      `NON_BUSINESS_DAY_POLICY`, `SLA_IN_HOURS` → `SLA_HOURS`
    - `CFG_PROJECTS`: `SCHEMA_CHECK_ON_DEMAND` → `SCHEMA_CHECK_ON_DEMAND_FLAG`
    - `CFG_TABLES`: `OBJECT_KIND` → `OBJECT_TYPE`
    - `SYS_AGENT_REQUEST_RECEIPTS`: `COMPLETED` → `COMPLETED_FLAG`
    - `SYS_CLONE_TABLES`: `INITIALIZED` → `INITIALIZED_FLAG`
    - `SYS_CONNECTION_RESERVATIONS`: `ACTOR` → `STARTED_BY`, `ACTOR_KIND` → `STARTED_BY_TYPE`,
      `BACKEND_PID` → `DATABASE_PROCESS_ID`, `BIRTH_TIME` → `PROCESS_BIRTH`, `PID` → `PROCESS_ID`,
      `ROLE` → `PROCESS_TYPE`
    - `SYS_CONTROLLERS`: `PID` → `PROCESS_ID`
    - `SYS_GATE_WAITS`: `EVENT_OBSERVATIONS` → `SEEN_EVENTS`, `FIRST_CHECK_AT` →
      `FIRST_CHECKED_AT`, `LOOKS` → `CHECK_COUNT`, `WAIT_KIND` → `WAIT_TYPE`
    - `SYS_HELD_POSITIONS`: `HELD_ID` → `HELD_POSITION_ID`, `KIND` → `POSITION_TYPE`, `VALUE` →
      `POSITION_VALUE`
    - `SYS_LAST_PURGES`: `PURGED_ON` → `PURGE_DATE`
    - `SYS_RESOURCE_LOCKS`: `ACTOR` → `ACQUIRED_BY`, `ACTOR_KIND` → `ACQUIRED_BY_TYPE`, `OWNER_ID`
      → `LEASE_OWNER_ID`
    - `SYS_TASK_OFFSETS`: `LAST_UPDATED_TIMESTAMP` → `OFFSET_SAVED_AT`
  - **Stored values:** the status `IN-PROGRESS` → `IN_PROGRESS`, also in JSON and the API; roles
    are upper case (`VIEWER`, `OPERATOR`, `DEVELOPER`, `ADMIN`, `AGENT`) and may still be typed in
    any case; slot types `python` and `warehouse` → `PYTHON` and `WAREHOUSE`. `RETRYABLE_FLAG`,
    `INITIALIZED_FLAG` and `COMPLETED_FLAG` hold `Y` or `N` instead of true or false.
  - **Gone:** `AUD_PIPELINE_RUNS` no longer has `CONFIG_SHA256` and `WRITER`, which nothing read,
    and the JSON of `steps` no longer has `task_type`.
- Engine DB columns have one text type, without a length, on SQLite and PostgreSQL; etl-craft checks
  lengths itself, as SQLite never did. The same column has the same type in every table.
- `validate` and re-parses refuse a warehouse table that direct SQL listed twice in `CFG_TABLES`,
  with and without its catalog; deploy and `migrate` already did.
- **Breaking:** the upload control `LOCKED` (true/false) is replaced by `LOCK_LEVEL`: use `COLUMN`
  for true and `NONE` for false, in a text landing column. A new uploaded row is no longer always
  row-locked; it follows its `LOCK_LEVEL`. `UploadReader.rows()` no longer takes `schema`.
- Strict defaults apply to managed SQL tasks even without `load_rules.csv` rows: declared
  `VARCHAR(N)` lengths in `columns.csv` are enforced on DuckDB, Iceberg, and Databricks; text
  dates load only as ISO 8601 unless `DATE_FORMAT` is set; whole-number and decimal columns refuse
  exponents and values beyond the range of the `INT`, `SMALLINT`, or `BIGINT` that `columns.csv`
  declares (also on Snowflake, where the physical column is wider; declare `BIGINT` when needed);
  `BOOLEAN` text other than `true`/`false`, `t`/`f`, `yes`/`no`, `y`/`n`, and `1`/`0` fails (so
  `'on'` and `'off'` fail); numbers and booleans with spaces around them, as well as `'1.'`, fail
  (use `TRIM` or a cast in the `SELECT`); and required-column and merge-key checks run on the
  stored values (`'0044'` and `'44'` match as `BIGINT`). Columns already of the target type and
  enforced by the warehouse run no extra screening statement.
- PostgreSQL warehouses before 16 are supported (tested on 11, 12, 14 and 16; CI runs 16): screening
  creates a session-scoped `pg_temp.etl_input_is_valid` helper when needed (requiring the database
  `TEMPORARY` privilege), with slower input checks before 16 (about 7.5 s per million values).
- `task.replace_landing` enforces strict Python types: text into a binary, array, struct, or map
  column is now refused (previously accepted, e.g. `'{1,2}'` into an array), and any unsupported
  Python type or mismatched column type is refused instead of falling back to `str()`. Inside JSON
  columns, `date`/`datetime`/`time` encode as ISO text, `UUID` as text, finite `Decimal` as an
  exact JSON number, and `tuple` as a JSON array; `NaN`, `Infinity`, and unsupported types are
  refused.

### Fixed

- Connections to Snowflake no longer print the driver's `FutureWarning` about
  `enable_server_session_keep_alive_auto_detection`.
- The action `pipelines re-parse` granted on one pipeline or tag now allows re-parsing those pipelines.
  Before, only a grant on the whole project did, and the refusal asked for `CAN_MANAGE`; it now names
  the action to grant. `CAN_MANAGE` on one pipeline includes re-parsing it. Re-parsing every pipeline
  still needs the action on the project. The browser offers **Re-parse selected** by each selected
  pipeline's own answer.
- An upload into a `PRESERVE_TARGET` merge recorded NULL for the cells it kept, so the next merge
  refused the target as changed from outside.
- `PRESERVE_TARGET` no longer refuses an empty cell of a `NOT NULL` column whose target row already
  has a value.
- On Snowflake with `Table_format: ICEBERG`, a `<target>__rejects` table can gain a column when the
  SELECT returns a new one; Snowflake used to refuse the statement.
- When one run merges several files, each file's rejected rows stay in `<target>__rejects`; the
  last file's used to replace the others.
- Databricks query-stop confirmation now allows a 15 s connection timeout per try, retries
  unanswered requests within `STOP_WAIT_SECONDS`, bounds extra pagination to 5 s, fails at once on
  HTTP 401/403 refusals, and preserves the original task failure in the raised error and audit rows
  when lock confirmation still fails.
- On Trino, a timestamp read from text keeps its microseconds; screening cut it to milliseconds.
- Load rules cast to the warehouse's own name for a declared type, so a contract may say
  `TIMESTAMP(6) WITH TIME ZONE` on DuckDB or `DOUBLE` on PostgreSQL.
- A type in `columns.csv` followed by other text (`INT garbage`) is refused when a script lands rows
  or a seed loads; it was read as `INT`.

### Removed

- `REJECT_LIMIT` is removed from `task_parameters.csv` and `--param`. Projects that still set it
  are refused with the exact `config/load_rules.csv` rows to write instead.

### Security

- The `databricks` extra needs `pyarrow` 26.0.1 or later. Older releases contain a Brotli decoder
  that crafted compressed data can make write outside its memory (GHSA-9v8h-qqgm-4m35). If your
  project pins an older `pyarrow`, raise the pin.
- The UI is built and tested with `minimatch` 11.0.31 (GHSA-p9q2-3w37-w9wr, GHSA-2mvf-44v5-7m6v,
  GHSA-49wm-jrhm-7jr8). The shipped UI files are unchanged.

## [0.9.0a16] - 2026-12-27

### Security

- The `trino` extra needs Trino client 0.341 or later, which no longer installs `orjson`. Every
  `orjson` release has open advisories and none has a fix: it could put a value under the wrong
  key, including in a Trino `MAP`, and write outside its memory (CVE-2026-111182,
  CVE-2026-120506, CVE-2026-111186, CVE-2026-111189). If your project pins an older `trino`,
  raise the pin.
- The published images take Debian's current security updates, including glibc, PAM and zlib.
- Both Dockerfiles use `uv` 0.13.17. Versions before 0.13.4 trust a certificate authority whose
  keys were compromised (CVE-2026-119327). If you copied `docs/deploying/Dockerfile`, update its
  `uv` line.
- The UI is built with Vite 8.3.7 (CVE-2026-140097) and tested with `parse5` 8.1.1. The shipped
  UI files are unchanged.

### Fixed

- A merge or soft delete that commits and is lost before it reports, when its process is killed for
  example, no longer reports 0 rows on its next try. Tasks that waited for its `HAS_DATA` were
  skipped, so its rows never moved on, and the run still ended `SUCCESS`. The next try now counts
  every row its task run wrote.
- An agent with every slot in use starts its next task as soon as one ends. It used to stay idle
  for up to 30 seconds first. An agent told to stop reports `DRAINING` at once, so it takes no
  further task.
- One `columns.csv` can serve several warehouses. `SETUP_TABLE` creates `TIMESTAMP(6) WITH TIME
  ZONE` columns on DuckDB, Databricks and Snowflake, and `VARCHAR` columns without a length on
  Databricks; the warehouses refused those statements. `validate` no longer reports drift for
  `TIMESTAMP(6)` on DuckDB, or for `BIGINT` and `INTEGER` in Snowflake Iceberg tables. "Lineage and
  documentation versions" lists the types.
- Python scripts and seeds can load `TIMESTAMP(6) WITH TIME ZONE` columns into Snowflake Iceberg
  tables. Snowflake refused every such row ("expecting TIMESTAMP_LTZ(6) but got TIMESTAMP_TZ(6)").
  It also refused the length of the `item_key` column that a script's first load adds to a table
  made without it.
- On Databricks, `validate` and `deploy` no longer report drift for a table column `VARCHAR(255)`
  that `columns.csv` declares as `VARCHAR`. As on every other warehouse, a length you leave out is
  not checked.
- Seed tables on Databricks keep the text lengths that they declare. They were created without any,
  so `validate`, `deploy` and the catalog reported drift for them.
- On Snowflake, the timestamps of cloned tables have the type that `TIMESTAMP(6) WITH TIME ZONE` in
  `columns.csv` stands for, as on every other warehouse. Another one made `deploy` refuse a project
  that describes its cloned tables. If you have such tables, drop them, and the next clone creates
  them again.
- A `SQL_SCRIPT` can change a managed table's settings on Snowflake and Databricks, for example
  how long it keeps its history. `ALTER TABLE ... SET` was refused there as a write to the table,
  although the same maintenance passes on Trino.
- When the warehouse refuses a `SETUP_TABLE` statement, the error points at the target's types in
  `columns.csv`. It used to say to correct the task's SQL, which `SETUP_TABLE` does not have.
- On DuckDB, a Python task that an agent runs succeeds when its target has a registered erasure.
  The agent's process kept the file open, so the API could not delete the erased rows and the task
  failed.
- The Engine DB no longer collects changes without end for copies that cloning stopped refreshing,
  for example after you turn cloning off or point it at another schema. The controller deletes them
  after two weeks, and a copy that was not refreshed for seven days is copied in full next time.
- Cloning works with Iceberg tables on Snowflake-managed storage, where every other table already
  goes by default. It demanded an `External_volume` and a `Base_location`, and Snowflake refuses a
  base location there. Set both only for a volume of your own.
- `init-db`, `migrate`, `deploy` and cloning work on a PostgreSQL server that ends idle
  transactions, as Lakebase and Snowflake Postgres do. The server used to end the transaction that
  held their lock: another command could then start alongside, and the long one failed as it ended.
- A lock timeout on DuckDB gives its own cause. Every lock's timeout used to start with "the
  warehouse allows only one writing process at a time", and one advised granting rights that DuckDB
  does not have.
- The controller, the API and tasks notice within 30 seconds that a PostgreSQL Engine DB is gone
  when its connections stay open, as when a managed failover or resize moves it to another address.
  They could hang for 15 minutes or more, although `Orchestration.Engine_db_outage_seconds` promises
  to ride out such an outage. One attempt to connect now takes up to 10 seconds. A statement waiting
  for a PostgreSQL warehouse notices within 40 seconds; it could wait two hours. Settings in
  `Jdbc_url` win.
- The controller and the API ride out an Engine DB outage when a reconnect fails too. At the second
  failure they stopped with "connection reservation ... lost; stopping process".
- An Engine DB connection that drops while a task is being admitted repeats that step. The run used
  to end `FAILED` with "never started", or stayed `IN-PROGRESS` with a task nobody would start.
- One run that loses its lease no longer stops the whole controller. An Engine DB outage longer than
  a lease (60 seconds) did that, with exit code 0, so a service manager that restarts only on
  failure left the controller down.
- A warehouse that accepts connections but does not answer no longer stops the controller for every
  project. Every run, schedule and heartbeat waited for its connection test, until the warehouse was
  restarted. Now only the runs that need it wait, and the log names them once. A run whose warehouse
  refuses the connection is tested again at growing intervals of up to a minute; it used to be tried
  every second, with a traceback each time. "When the warehouse is away" in the controller guide
  describes both.
- On the controller, `GET /health/live` returns 503 once its loop has stood still for five minutes
  longer than `Orchestration.Engine_db_outage_seconds`, so a liveness probe restarts a controller
  that hangs. It used to report only that the listener answers.
- One wrong alert or schedule no longer stops the controller for every project, again after each
  restart. It happened when a run was aborted while its `SLA_BREACH` alert waited, and when direct
  SQL gave an alert task a wrong `ALERT_CHANNEL` or `ALERT_ON`, or a pipeline a wrong schedule or
  time zone. That alert and its task now end `FAILED` with the reason, or the log and
  `etl-craft audit` name the wrong setting each time it appears, and all other work goes on. The
  audit names a wrong `AUTO_RESTART_CONDITION` too, which only the log did. An alert that a fault
  such as an unreachable bundle store holds up is tried again every minute for an hour, while other
  alerts go out.
- An agent gives the API 35 seconds to confirm that a task has started. It used to stop the task
  after 5 seconds, so most tasks failed when one Engine DB call took 80 ms. It also repeats its
  question about leftover scratch tables, and gives a slow API more time with each repeat.
- One stuck task on an agent no longer keeps the logs and endings of its other tasks waiting. It
  did so for as long as the API could not take that task's report, or the warehouse did not answer
  whether its statements were gone.
- A `RUN_PIPELINE` task whose process dies or is stopped while it starts fails, or ends as
  cancelled, and follows its retry settings. On an agent, its run used to wait for ever. A lost
  answer to such a task's start report no longer stops the agent and every task it runs.
- After an API outage longer than a task's lease, an agent reports the exits of the processes it
  stopped and takes new work again, unless the controller has withdrawn it meanwhile. It used to
  send nothing more until it was withdrawn and restarted. A lease renewal that takes long no longer
  makes an agent stop its tasks although the API has renewed them.
- A report that the API refuses ends only the task it is about: that task fails with the reason. The
  agent used to stop, with every task it ran.
- While the store for task logs cannot be written, agents go on. An agent used to stop as soon as one
  of its tasks ended, with every other task it ran. The task keeps its outcome, `etl-craft audit`
  names the failed upload, and the controller uploads the log once the store works again.
- Stopping the controller no longer cancels the tasks its agents are running. It used to cancel them
  all, and the next controller started each one from the beginning. The next controller now takes
  the runs over while their tasks run: at once after a clean stop, and after a crash as soon as the
  old lease expires.
- Stopping the controller gives tasks on its own host the time that
  `Orchestration.Shutdown_grace_seconds` promises, 60 seconds by default. It used to stop them at
  once. Ctrl-C can therefore take that long; set 0 to stop them at once. The systemd unit's
  `TimeoutStopSec` is now 75.
- A run can be resumed when its controller or its `etl-craft run` was killed while one of its tasks
  waited for capacity. Every later try was refused with "is supervised by", so the pipeline could
  not run again.
- A task that fails on its agent after the controller was replaced gets only the retries its
  settings allow. It used to run once more.
- A queued task or retry that may no longer start, because its request exceeds a lowered limit for
  example, ends `CANCELLED` with the reason. It used to be refused again on every step, so its run
  never ended.
- A task runs once when another process, such as a second `etl-craft run --run-id`, ends it at the
  moment the run is about to start it. It could run a second time.
- On a single host, the automatic retry of a forced task or of a rerun keeps that option, as it does
  with agents. A business-rule rerun whose first try failed used to skip the rules that had
  succeeded before.
- `etl-craft run --recover` says that the run keeps the project version it started with. A run that
  failed on SQL or a rule fails again when you recover it after deploying the correction; "After a
  failure" in the run-control guide says what to do instead.
- When the API answers an agent too late, the message says how long the agent waited and points at
  `etl-craft doctor`. It used to say only that the API was unavailable.
- `etl-craft status`, `doctor` and `agents` show an agent's slots as `python=0 warehouse=1`,
  round its CPUs, and line the values up with their headers. The slots were Python text such as
  `{<SlotKind.PYTHON: 'python'>: 0}`.
- `etl-craft doctor` no longer reports `Topology: CONTROLLER_AGENTS`, `Auth_mode: KEY_FILE` and other
  values of etl-craft's own as variables that are not set.
- On Databricks, an `EVENT_SQL` wait no longer logs a traceback ending in
  `KeyboardInterrupt: SIGTERM` after a check that worked.
- On Databricks, a task's log no longer ends with a warning about a thread that is still running, and
  each connection opens about a second sooner. The driver was sending usage reports to Databricks;
  etl-craft now switches them off.
- On Snowflake, a business rule that selects `*` finds its key column. It failed with `invalid
  identifier`, because the column was looked up in lower case.
- With a SQLite Engine DB on Python 3.12 or later, etl-craft no longer uses the date conversion that
  Python has deprecated.
- `docs/deploying/Dockerfile` stops when `BASE_IMAGE` and `ETL_CRAFT_REQUIREMENT` name different
  versions. The build used to succeed, and the image reported the base image's version while it
  ran the other version's code. If you copied the file, take the new one, and see "The project
  image build finds two versions" in the troubleshooting page to check your images. The new file
  needs Docker's BuildKit, the default builder since Docker 23.
- On a PostgreSQL warehouse, a Python script can write again after a failed write. Its next
  `fan_out` item, the failed item's own retry, and a script that catches the failure all stopped
  with `AdminShutdown: terminating connection due to administrator command`, because the task
  ended its own sessions to stop the failed write and then reused one of them.
- When `etl-craft run --init-only` and the controller start the same queued run together, the
  controller drives it. It logged `controller could not finish run` with a traceback, saying that
  another process had started the run and that the same run `stays QUEUED`.
- Starting a run that another process has just skipped, cancelled or finished reports how it
  ended, instead of `another process started pipeline_run_id=None`.
- On a PostgreSQL Engine DB, a process that claims a run at the same moment as another is told
  which supervisor holds it, instead of `expected status IN-PROGRESS (unowned)`.
- A pipeline with `COMMIT_POSITIONS=RUN` can no longer leave a failed run's rows behind unnoticed.
  The next run read them again, but a merge leaves the rows that the failed run already merged under
  the failed run's ID, so a later task with `PIPELINE_RUN_ID_FILTER=true` missed them and the run
  still ended `SUCCESS`. `validate` and `deploy` now warn about such a task; set its parameter to the
  new `SINCE_LAST_SUCCESS` (under Added). To bring back rows missed earlier, run the pipeline once
  with `--full-refresh`.
- `$$rule_flags` excludes every row that the rules rejected in this run. A row that an earlier run
  had already rejected got no new flag, so when a later run read it again, the row was published. A
  rule run now records a flag for every key that breaks the rule and ends the earlier run's flag;
  the `flagged` count still names only the newly flagged keys. A run that is recovered later keeps
  its own decisions, whatever a later run found.
- A task that handles rejected rows on a condition such as `check_orders.INSERTED > 0` also runs when
  an earlier run had already flagged them, or when only a second try of the rules succeeded. A rules
  task's `INSERT_COUNT` now counts every key that breaks a rule in the run. It counted only new flags.
- A full refresh no longer publishes rows that the rules rejected in an earlier run. Its tasks read
  every row, but its business rules checked only the rows that the refresh itself wrote. They now
  check every row, and `--full-refresh --task-code` includes the rules that the task waits on.
- When more than 10,000 rows break a rule, the refusal of `$$rule_flags` names the table and says how
  to get past the limit. It only advised smaller runs, which a full refresh cannot have.
- A run no longer ends `SUCCESS` when one of its tasks never ran because it was refused at its start:
  its pool had been switched off, or the person who started the run had lost the permission. The run
  then committed its positions and released the pipelines that wait for it. A cancelled task now
  counts as failed, as its `FAIL_PIPELINE_IF_FAILED` says.
- Documentation: `Cluster layouts` said an Engine DB created by an alpha upgrades in place. It is
  refused; create a new one. The business-rule examples cast to `VARCHAR(40)`, because Databricks
  refuses a bare `VARCHAR`.

### Changed

- Cloning can be turned on with `Managed_provider: SNOWFLAKE`. It was refused on the grounds that
  Snowflake reads the audit tables itself, but Snowflake cannot query ordinary Postgres tables.
  "Cloning the Engine DB into the warehouse" now recommends letting the platform share them:
  Snowflake's data mirroring, or on Databricks a Unity Catalog registration, which reads them live.

### Added

- `PIPELINE_RUN_ID_FILTER=SINCE_LAST_SUCCESS`: a SQL task or a business-rules task reads the rows
  that every run of its pipeline wrote since the last successful one, so the next run processes what
  a failed run left behind. `true` keeps reading the current run's rows only. Either works with
  `COMMIT_POSITIONS=TASK` and `RUN`; "Commit positions" lists what each combination does after a
  failure. `validate` and `deploy` refuse a task that reads failed runs' rows after rules that check
  only the current run's. `etl-craft purge` keeps the last successful run of each such task.
- `Cloning.Scope` also takes a list of tables, such as
  `[AUD_PIPELINES_RUN_LOG, AUD_TASK_RUN_LOG]`, so a project copies only the tables its reports
  read. `CFG`, `AUD`, `ALL` and `NONE` work as before.
- `etl-craft doctor` measures how long one call to a PostgreSQL Engine DB takes, and warns at 20 ms
  or more: one task start takes about 55 calls, so each task then starts more than a second later.
- Documentation: "Troubleshooting a first deployment" also covers the legacy Docker builder
  warning, `--api` sign-ins, production commands without a terminal, runs another process still
  supervises, recovered runs that fail on the old SQL, schedules that never start, column types
  the warehouse refuses, a DuckDB file another program has open, merges that wait after a crash on
  Snowflake, servers that end idle transactions, mirrored Engine DBs that refuse updates and Engine
  DBs created by an alpha.

## [0.9.0a15] - 2026-12-25

### Fixed

- A PostgreSQL warehouse timestamp created without a precision is reported as the
  `timestamp(6)` it stores, so a contract declaring `TIMESTAMP(6)` no longer shows schema drift.
- An unreadable or non-UTF-8 `craft-connector.yml` is refused with its path and the remedy
  instead of a Python traceback.
- An empty `ETL_CRAFT_TOKEN`, or one the Engine DB does not know, is refused by name instead of
  "no signed-in account".
- A rejected `Allowed_auto_restarts`, `Retry_on`, `Cloning.Scope`, `Warehouse.Table_format`,
  `Warehouse.Name` or `Engine.Name` value says when it is the name of a variable that is not set.

### Added

- Documentation: "Troubleshooting a first deployment" lists the refusals a new install meets,
  with their causes and fixes.

## [0.9.0a14] - 2026-12-24

### Added

- Run payloads (`RunView`) now include an additive optional `scheduled_for` UTC timestamp for
  `SCHEDULE` runs (parsed from `RUN_KEY` by shared `engine.schedule_ticks.parse_schedule_tick`,
  raising `RunStateError` with the run id and key if a schedule key is malformed; `null` for
  manual and backfill runs), and `RecentRun` / `LatestRun` / `CatalogRun` include additive
  `active_seconds` (S7.BV).
- `etl-craft deploy` now accepts `--only code` and `--only connector` (valid with `--plan`;
  omitted publishes both, as before) so teams can keep `craft-connector.yml` in an admin-only
  repository and deploy project code separately (S7.BX). `AUD_PROJECT_BUNDLES` records each
  publication's `PUBLISHED_PART` (`BOTH`, `CODE` or `CONNECTOR`; required, default `BOTH`).

### Changed

- Every run duration view (run header with `Elapsed` shown when wall-clock time differs,
  grid bars, pipeline recent-run charts, run lists, catalog runs, catalog insights
  average/longest, and monitor) now uses active attempt time rather than wall-clock span, and
  run dates display the scheduled tick date and time for scheduled runs while keeping date-only
  for manual and backfill runs (S7.BV).
- Task panels in the browser UI now render through one shared `TaskPanelTemplate` with a
  handler-specific design registry (`ui/src/components/task-panels.tsx`, S7.BT): each handler
  (`SQL`, `SQL_SCRIPT`, `PYTHON`, `FILE_VALIDATION`, `BUSINESS_RULES`, `ERASURE`, `EVENT_WAIT`,
  `RUN_PIPELINE`, `ALERT`) declares its own primary status, facts row, and views, omitting
  views it does not need, with no inline handler branches left in `TaskDetails`.
- `Docs_site.Show_definition` is replaced by two per-profile settings, `Docs_site.Show_code`
  (governs task SQL and script display in both the catalog and the run panel's SQL / script
  view) and `Docs_site.Show_ddl` (governs live warehouse DDL and grants in the catalog), both
  `false` by default (S7.BW). `Show_definition` is refused at load and `validate` naming both
  replacements. Published bundles now inherit the host's `docs_site` settings via
  `pinned_config`. `SQL_SCRIPT` no longer redacts SQL string literals or `INPUT_PARAMS` values
  on its own, while connector secrets remain masked everywhere.
- `docs/reference/compatibility.md`: compatibility promises bind from **0.9.0** final (alphas
  are unsupported once 0.9.0 ships).
- **Alpha Engine DBs need a fresh install (S7.CE).** The Engine DB baseline is now the 0.9.0
  schema: the alpha migrations `0001` to `0009` are folded into both `schema.sql` files and the
  packaged migrations directories start empty. An Engine DB created by any `0.9.0aN` is
  refused by `migrate`, `doctor` and every schema check before anything changes, naming the
  alpha its ledger shows; create a new, empty Engine DB with `etl-craft init-db` (or `setup`)
  and deploy the project to it. Alpha run history is not migrated. Packaged migrations after
  0.9.0 are numbered from `0001`.
- The 0.9.0 baseline tightens columns the alpha migrations had to leave loose:
  `AUD_TASK_ATTEMPTS.FAILURE_CLASS` is `NULL` on attempts that did not fail (it was stored as
  `UNKNOWN`); `CFG_PIPELINES.COMMIT_POSITIONS` is required, default `TASK`, checked to `TASK`
  or `RUN`; `AUD_PROJECT_BUNDLES.PUBLISHED_PART` is required, default `BOTH`, checked.
- Alert delivery ids in history, the API and the UI are positive; they were negative while the
  alpha ledger `AUD_ALERT_DELIVERIES` shared the id space.
- Catalog task pages and the generated `docs/reference/task-parameters.md` reference page now
  read parameter type, default (including config-driven defaults shown as
  `from Orchestration.<Key>`), allowed values, and description directly from the typed
  task-parameter registry (`core/task_parameter_specs.py`, S7.BO.7 slice 3). Unknown task
  parameter refusals now include the handler name and closest valid parameter suggestion
  (`did you mean: ...?`).
- Unknown CPU or memory allocations no longer fall back to sizing as 1 CPU or leaving task
  slots unlimited by memory (S7.BO.6). `size()` and `size_agent()` now raise
  `ConfigurationError` naming the OS calls and cgroup files tried (`os.sched_getaffinity`,
  `os.cpu_count`, `/proc/meminfo`, `sysconf`, and cgroup paths) and the remedy, `doctor`
  reports unknown CPU or memory as `FAIL`, and `Sizing.fallbacks` has been removed.
- All built-in task parameters across every handler (`SQL`, `SQL_SCRIPT`, `PYTHON`,
  `FILE_VALIDATION`, `EVENT_WAIT`, `RUN_PIPELINE`, `ALERT`, plus common parameters) are now
  declared in the typed task-parameter registry (`core/task_parameters.py`,
  `core/task_parameter_specs.py`, S7.BO.7 slice 2):
  - Malformed task parameter values across handlers (`TASK_TIMEOUT_SECONDS`,
    `FAIL_PIPELINE_IF_FAILED`, `FAIL_PIPELINE_IF_NOT_RUN`, SQL boolean flags, `FILE_VALIDATION`,
    `EVENT_WAIT`, `RUN_PIPELINE`, `SCRIPT_KIND`) now consistently raise `MetadataError` (exit
    code `4`) instead of a mix of `HandlerError` (`15`) and `SqlGuardError` (`21`).
  - Blank/whitespace values for SQL boolean flags (such as `ALLOW_EMPTY=""` or
    `PIPELINE_RUN_ID_FILTER=" "`) are now refused with `MetadataError` instead of silently
    defaulting.
  - `handlers.sql.spec.parse_flag` has been removed; all callers use the shared registry
    readers.
- Common task parameters (`RETRIES`, `RETRY_DELAY_SECONDS`, `RETRY_BACKOFF`, `RETRY_ON`,
  `TASK_TIMEOUT_SECONDS`, `FAIL_PIPELINE_IF_FAILED`, `FAIL_PIPELINE_IF_NOT_RUN`, `POOL`,
  `CPU_REQUEST`, `MEMORY_REQUEST_MB`, `DOCUMENTATION`) are now declared in a single typed
  registry (`core/task_parameters.py`, S7.BO.7 slice 1). Invalid common parameter values at
  `validate` and `run` now consistently name the task, parameter, value found, expected
  type/bounds/allowed values, and remedy (`task_parameters.csv`).
- Removed the `macos-latest` runner from PR CI (GitHub consistently left it unplaced with no
  runner); PR CI now runs Linux across Python 3.11, 3.12, and 3.13 without the macOS
  availability workaround.
- Unmanaged `SQL_SCRIPT` statements that write to, alter, truncate, or drop a table owned by
  a managed `SQL` task are now **refused** (previously a warning) at `validate`, `deploy`, and
  `run` before any statement executes. The refusal names the script, statement, managed target,
  owning managed task, and managed action to use instead. Non-row-writing maintenance and
  privilege statements (`VACUUM`, `OPTIMIZE`, `ANALYZE`, `GRANT`, `REVOKE`, and Iceberg
  `ALTER TABLE ... EXECUTE`) remain allowed on managed targets (S7.BO.5).
- Non-failed task attempts now return `failure_class: null` (and `retry_reason: null`) in
  API and CLI JSON, run logs, run-condition facts, and catalog failure summaries instead of
  exposing the storage default `'UNKNOWN'`. `AUD_TASK_ATTEMPTS.FAILURE_CLASS` keeps
  `NOT NULL DEFAULT 'UNKNOWN'` in storage for additive schema compatibility (S7.BO.3).
- Scheduled pipeline `resume` without `--then` now raises `ResumeChoiceRequiredError`
  (exit code `38`, HTTP `400` with `pipeline_code` and `missed_ticks` in the JSON body)
  instead of generic `UsageError` (exit code `2`), so the CLI prompts from the typed error
  and its missed-tick plan rather than matching error message text (S7.BO.2).

### Fixed

- `docs/guides/sql-scripts.md` now states that `RETRY_ON` defaults to `NONE` for `SQL_SCRIPT`
  tasks instead of recommending `NONE` as a workaround (S7.BO.5).
- Erasure on protected targets now reads the business key from the target's published SCD
  merge contract (`MERGE_KEY`) instead of scanning `ETL_PROTECTION` rows and falling back to
  the erased column; a missing or ambiguous contract now fails before any row is deleted,
  naming the table, what was found, what was expected, and the remedy (S7.BO.4).
- Failed warehouse scratch-table drops during `Session.sweep` or replacement cleanup are no
  longer ignored or left as manual-cleanup warnings (S7.BO.3):
  - Each failed drop is logged in the attempt log and recorded as `LEFT_BEHIND` in the new
    append-only `AUD_SCRATCH_LEFTOVERS` audit table (additive migration
    `0008_scratch_leftovers.sql` in both Engine DB dialects, covered by retention and
    append-only guards).
  - The next attempt on the same target drops recorded leftovers under the target lock before
    starting its own work and appends a `DROPPED` event; if a leftover still cannot be
    dropped, the attempt fails naming the leftover object, target, driver error, and remedy.
  - `Session.drop` removes dropped scratch tables from the session's sweep list, avoiding
    redundant duplicate `DROP TABLE IF EXISTS` statements on Trino and Databricks.
- Removed remaining internal message-text decisions in favour of typed errors and findings
  (S7.BO.2):
  - `ConditionError` carries `column` and `object_name`, used by pipeline re-parse and config
    sync instead of inspecting `"START_CONDITION"` in `str(error)`.
  - `$$rule_flags(...)` errors include the owning `PIPELINE.task` where they are raised in
    `core.rule_flags.replace_scopes`, removing the post-hoc text check in `handlers/sql/spec.py`.
  - Catalog warehouse comparison records typed `WarehouseFinding` values (`WarehouseFindingKind`)
    instead of checking `"comparison unavailable:"` string prefixes in `gaps.py` and `live.py`.
  - Rejected bundle project configs now name the failing setting's key path and what was
    expected while withholding resolved host/secret values.
- Run-state checks no longer guess on Engine DB errors or lost admission races (S7.BO.1):
  - Cancellation checks (`run_cancelled`) now raise Engine DB errors so callers keep their
    outage handling instead of continuing a task as "not cancelled".
  - Exclusive run admission carries the winning `pipeline_run_id` read under the same pipeline
    admission lock instead of re-reading after a lost race.
  - Business-rule failure cleanup no longer suppresses Engine DB errors when ending a failed
    rule run; the write failure is recorded in the attempt log and audit tables, and
    `reconcile` ends orphaned `IN-PROGRESS` rule runs whose attempt has ended (additive
    migration `0007_rule_runs_in_progress_index.sql`).
- Seed validation reports warehouse connection, authentication and other cast execution
  failures once, with the affected seed and recovery action. Deploy reports the same cause and
  leaves the target unchanged when a cast cannot run. Invalid seed values still name the file,
  row and column.

### Removed

- `AUD_ALERT_DELIVERIES`, the alert ledger of 0.9.0a6 and earlier, and the separate alert-run
  path that read it (S7.CE); deliveries live only in `AUD_ALERT_EVENT_DELIVERIES`.
- `AUD_CLONE_STATE.BASELINE_VERSION`, which only forced the 0.9.0a13 re-copy of every mirror
  (S7.CE).
- Recognition of Engine DBs created by 0.9.0a1 to 0.9.0a4 (S7.CE); they are refused like every
  other alpha Engine DB.

## [0.9.0a13] - 2026-12-22

### Added

- A `.sql` file a task names can have warehouse variants beside it, such as
  `sql_scripts/ops/maintenance.trino_iceberg.sql` and `sql_scripts/ops/maintenance.postgres.sql`,
  so one project runs on several warehouses. The task names the base file. Each warehouse runs its
  own variant, or the base file when it has none. Validate and deploy refuse a `SCRIPT_FILE`
  that names a variant, a misspelled warehouse key, and variants with no file for the project's
  warehouse. The task log, the run view and the catalog name the file that ran.

### Changed

- The Cloning docs recommend against cloning the Engine DB into an Iceberg warehouse
  (Trino, DuckDB with Iceberg, or Snowflake Iceberg tables): every write is a commit and a
  small file, so frequently changing audit tables fragment. Query the Engine DB directly, or
  clone once a day and compact the copies.

### Fixed

- PostgreSQL Cloning waits for in-flight source writers before a full copy so the first
  baseline includes rows written before mirror registration. Migration 0006 adds a nullable
  `BASELINE_VERSION` to `AUD_CLONE_STATE` in both Engine DBs. The first upgraded Cloning cycle
  copies each existing audit mirror in full once. Expect a longer first cycle on large
  installs. The Support Insights demo has about 2.4 million rows across its mirrors, including
  about 1 million business-rule results and 470,000 protection events.

## [0.9.0a12] - 2026-12-20

### Fixed

- A source writer that failed while its warehouse was unreachable no longer holds every
  timestamp reader's window back for good. Before admitting a window, a reader confirms with the
  warehouse that the attempt's tagged queries are gone and records it. An agent now reports the
  exit of a child whose claim was fenced (a new `EXITED` agent report) once the attempt is
  reconciled as `LOST`; before, only `reconcile --attest-ended` recorded it, after the agent
  was replaced. While an ended attempt still holds the bound, the reader's task log warns with
  its attempt ID instead of loading empty windows silently. Agents and the API upgrade together.

## [0.9.0a11] - 2026-12-18

### Fixed

- A protected merge or delete (a stewardable target, a lock or unlock, a value lookup) ranks
  the versions of only the keys it changes. Before, it ranked every row of the target to find
  each key's latest version, so a three-row steward upload into a 1.5-million-row table failed
  on Trino's per-node memory limit while reading current locks and writers.

## [0.9.0a10] - 2026-12-18

### Fixed

- A seed table whose `columns.csv` rows declare the audit columns its seed load adds
  (`PIPELINE_RUN_ID`, `PIPELINE_ID`, `TASK_RUN_ID`, `ROW_ID`), as 0.9.0a8 required, deploys
  again. 0.9.0a9 stopped expecting those columns in the warehouse but still read them from
  `columns.csv`, so `deploy` refused every pipeline's re-parse with "warehouse lacks column".

## [0.9.0a9] - 2026-12-17

### Changed

- `deploy` applies the config files and `config/renames.csv`, publishes the bundle and
  re-parses every pipeline in one Engine DB transaction, then loads seeds. A refused config,
  a failed re-parse or a failed publication now changes nothing; before, a failed re-parse left
  the config applied, the bundle published and the seeds loaded. Run admission in the project
  waits while that transaction is open; the warehouse is read and the artifact store written
  before it opens, so neither holds admission or the Engine DB. A failed re-parse is reported by `deploy` but no longer
  recorded in the re-parse history, since it is rolled back with the rest. The re-parse
  compares a seed table about to load with the seed's own columns, so a seed column change
  deploys in one step.

### Fixed

- `validate` no longer warns about an `APPEND_TABLE` task in a `COMMIT_POSITIONS=RUN`
  pipeline when a `DELETE_ROWS` task on the same target always succeeds before it in the
  same pipeline. A delete-and-load cannot append a failed run's rows twice.
- A seed table declared in `columns.csv` no longer fails `validate` and re-parse with schema
  drift for the audit columns its seed load adds.

## [0.9.0a8] - 2026-12-15

### Added

- `pipelines.csv` column `COMMIT_POSITIONS` (`TASK`, the default, or `RUN`). With `RUN`, the
  offsets, consumed event keys and files, and SQL watermarks a run's tasks reach are held in
  the new `AUD_HELD_POSITIONS` table and committed only when the run ends `SUCCESS` or
  `SKIPPED`. A failed or cancelled run commits none, so the next run, scheduled or not, reads
  the same range again. Recovering a failed run is refused once another run has committed
  past its positions, naming that run. `validate` warns about an `APPEND_TABLE` task in a
  `RUN` pipeline. Engine DB migration 0005 adds the column and the table. The run page lists
  a `RUN` run's positions as held, committed or not committed, and the single-run API read
  returns them as `held_positions` and `positions_state`.
- `config/renames.csv` declares pipeline and task code renames that travel with the config
  through git and every environment. Deploy applies each row in the config transaction,
  keeping IDs, history, offsets, consumed events and grants. It reports each row as applied,
  already applied or not applicable, and refuses collisions, missing codes, cycles, malformed
  rows and config cells still naming an old code. With `Artifacts.Store`, deploy now checks
  the config and renames before publishing, so a refused deploy publishes nothing.

### Fixed

- The remaining agent reports also survive a short API stall. Item events, watermark windows
  and protection events replay their recorded result under one request key, and CANCEL is
  retried. A repeated trigger START is recognized by its own handoff; before, it was refused
  as stale even though the child run had been admitted.

## [0.9.0a7] - 2026-12-13

### Changed

- End and live-event alerts run as tasks in the pipeline run they report on. Each
  committed ending retains its own status report, including the ending of a recovered
  run. Email retries reuse a stable Message-ID and record uncertain sends in the audit.
  Engine DBs upgrade in place with migration `0003_alert_event_deliveries.sql`.

### Fixed

- A run whose last task finishes during DRAIN commits its outcome while the pipeline stays
  paused. Tasks still waiting to start resume under the original run when the pause is lifted.
- Recover names the run, task and handed-off attempt when exit evidence is missing and
  includes the scoped `reconcile --attest-ended` command.
- An agent keeps working through a short API stall. A timeout, a lost connection or HTTP
  502/503/504 is retried with the same request key until the attempt's lease budget runs
  out, and the server replays the recorded result instead of applying a change twice.
  Before, one 5-second timeout on the lock release could record committed work as FAILED.
  A retried lock request gets the attempt's own lock again. Engine DBs upgrade in place
  with migration `0004_agent_request_receipts.sql`.

## [0.9.0a6] - 2026-12-13

### Fixed

- `reconcile --attest-ended` records the missing exit of a handed-off trigger attempt whose
  agent died before reporting it. Before, such a run could never be recovered. The attempt
  keeps `HANDED_OFF` and its child run.
- A DRAIN pause lets a pipeline trigger that is already running admit its child. Before, the
  trigger failed with exit 35. A trigger whose child pipeline is paused fails at once, naming the
  child, its pause mode and the remedy: resume the child, then recover the parent run.
- An agent task process that fails with an etl-craft error before writing its outcome stores the
  error's class and message as the attempt error. Before, it stored only "agent task process
  exited N; inspect its log".
- A pipeline trigger's agent reports its process exit even when a lease renewal fenced the
  handed-off attempt first. Before, about one trigger run in five kept no exit evidence, and
  Recover refused its run for good ("requires ended ownership and process/query evidence").

## [0.9.0a5] - 2026-12-13

### Changed

- Every published version upgrades in place from 0.9.0a1 on, alphas included: install the new
  version and run `etl-craft migrate`. Recreating the Engine DB is never part of an upgrade.
- New Engine DBs record the SHA-256 of the `schema.sql` that created them in
  `SCHEMA_MIGRATIONS`.

### Fixed

- `migrate` upgrades Engine DBs created by 0.9.0a1 to 0.9.0a4. It recognises the release that
  created the database from its catalog, records the packaged migrations that schema already
  contains, and applies the rest: `0001_erasure_write_action.sql` (the 0.9.0a2 erasure write
  action) and `0002_gate_wait_looks_by_kind.sql` (the 0.9.0a3 event-wait look limit). Before,
  `migrate` reported an 0.9.0a2 Engine DB as up to date and event waits stopped at 30 looks. An
  Engine DB matching none of those releases is refused unchanged.
- The run and trigger task views link to the exact child run under its own pipeline.
- A failed child of a waiting pipeline trigger is considered for its configured retry before
  the controller finishes the parent. The retry keeps the original child run.

## [0.9.0a4] - 2026-12-12

### Fixed

- Remote rename waits for the server to finish re-parsing affected definitions instead of
  returning the ordinary 60-second response timeout during a rename that can still commit.
- Agents record process and query exit evidence after a pipeline trigger admits its child.
  Recovery can preserve the completed trigger and resume a failed downstream task.

## [0.9.0a3] - 2026-12-12

### Fixed

- Event waits continue polling past 30 checks. Dependency gates retain their 30-check budget.
  A rejected Engine DB statement during a run records a failed outcome, with backoff if the
  controller cannot persist it. The run grid, run and task views, and status output show
  pending waits with their timing and probe evidence.

## [0.9.0a2] - 2026-12-12

### Changed

- Standing erasure filters apply at the registered table. Register with `--action DROP` to
  drop matching rows or `--action ANONYMIZE` to clear a nullable identifier on future SQL
  writes. Initial erasure still deletes existing matching rows through lineage. (#593)

### Security

- Vault secret reads refuse HTTP redirects and report the Vault URL and redirect target. (#584)
- The web console limits command request bodies to 64 KiB before parsing. (#587)
- API JSON and browser form bodies default to a 64 KiB limit. Oversized bodies return HTTP 413. (#588)

### Fixed

- GitHub release notes link to the full changelog when the body exceeds 120,000 characters.
  Rerunning the release job accepts a matching tag and preserves an existing release. (#594)
- UI and controller listeners expose `/health/live` for process liveness and `/health/ready`
  for Engine DB and schema readiness. Overlapping readiness requests share one check.
  Standalone UI keeps `/health` as its readiness alias, and the controller keeps it as liveness. (#592)

- Run admission refusals record the requesting actor, pipeline and reason in the action audit. (#585)
- The controller retries interrupted run advancement on a later pass after a transient outage. (#586)

- The Compose smoke run supplies the required run reason. (#589)
- Deployment smoke checks verify the rows written by the installed release. (#590)
- Service shards use their published PostgreSQL ports and wait for the DuckDB writer to exit
  before testing takeover. (#591)

## [0.9.0a1] - 2026-12-12

- **Release preparation and default S8.G gate.** Added `make release-prepare VERSION=0.9.0aN`
  (`scripts/release_prepare.py`) to move `[Unreleased]` CHANGELOG entries into
  `## [VERSION] - <today>`, set `pyproject.toml`'s version, and refresh `uv.lock`.
  `scripts/release_gate.py` now requires the Support Insights example manifest by default for
  `rc` and final versions (alphas skip both cloud suites and the example manifest).
- **Alpha releases on PyPI and GHCR (S7.BY).** Releases start from a `release/<version>`
  branch cut from `main` (accepting `X.Y.Z`, `X.Y.ZaN`, and `X.Y.ZrcN`), build one wheel and
  sdist plus both deployment images from that wheel, smoke-test them with Compose and k3d,
  publish to PyPI via trusted publishing after owner approval in the `pypi` environment, push
  exact version tags to GHCR, tag `v<version>`, create the GitHub release, and deploy the
  versioned documentation site matching PyPI. Alphas promise no Engine DB upgrade path;
  recreate the Engine DB between alphas. `release/required-suites.toml` and `make release-gate`
  now check only the two cloud suites (`cloud-databricks` and `cloud-snowflake`) for `rc` and
  final versions; `make catalog-scale` runs the 5,000-pipeline catalog budget manually.
  Pre-alpha 0.1.0 to 0.3.0 history and evidence are removed.
- **Run duration is the time the run worked.** A run's Duration (run header, grid bars, pipeline
  charts, run lists) is now the time at least one of its attempts was running: parallel tasks
  count once, and the hours between a failure and its recovery do not count. Run JSON gains
  `active_seconds`. The run header also shows Elapsed, the span from start to end, when it
  differs by a minute or more. The SLA still measures elapsed time.
- **Alert tasks show what they sent.** Selecting an `ALERT` task in a run shows its outcome
  (sent, not delivered, sending, skipped or waiting), the reason, and each delivery's channel,
  trigger, time and alert run, in place of the log and source tabs. End alerts have a grid cell
  in every whole run again, drawn from that run's deliveries. `explain` JSON gains an `alert`
  object. Selecting an end alert no longer fails with "Request failed; check the server log".
- **Alerts from run conditions.** An `ALERT` task with a `RUN_CONDITION` is now a condition
  alert: it sends inside its run when the condition is true (`load_a.FAILED OR load_b.FAILED`,
  `load.SUCCESS AND load.REJECTED > 0`), records the delivery with trigger `CONDITION`, and is
  `SKIPPED` when the condition is false. Its built-in body names the condition and the values
  that made it true; `$$condition` gives them to `ALERT_SUBJECT` and `ALERT_BODY`.
- **End alerts no longer appear in their pipeline's ordinary runs.** An `ALERT` task without a
  `RUN_CONDITION` (an `ALERT_ON` alert) used to be scheduled in every run, where it succeeded at
  the start without sending. It now appears only in its own alert run, which the controller
  admits from the recorded ending, as before. Look for its deliveries in those alert runs, not
  in the source run's grid or `status`.
- `validate` and `deploy` refuse an `ALERT` task with both a `RUN_CONDITION` and `ALERT_ON`.
- SQL writes no longer time out asking for erasure filters once a key is erased. The server
  re-traced the project's lineage for every write (2 to 3 seconds on the demo), past the agent's
  5-second limit when several writes asked at once; it now keeps the traced coverage per
  deployed definition and task SQL, whichever pipeline's run asks.
- The Administration page's section list shows links in the text colour, with a hover and an
  accent bar for the current section, so they no longer look like the group headings.

- Cloning copies changes to Engine DB tables whose primary key includes a timestamp, such as
  `AUD_ERASURE_SUBJECTS`. The recorded change key holds the timestamp as text, and PostgreSQL
  refused to compare it with the typed column, so every clone cycle failed at that table once
  an erasure was registered, and the tables after it stopped refreshing.

- Engine DB copies on Trino keep only their ten newest Iceberg metadata files
  (`delete_after_commit_enabled`, `max_previous_versions = 10`). Each commit writes a metadata
  file listing every snapshot, so a frequently refreshed copy grew by gigabytes an hour and its
  catalog ran out of memory. The cloning guide and README warn to set snapshot retention for
  every frequently written Iceberg table.

- Engine DB cloning into a Trino Iceberg warehouse writes each batch in a few statements
  instead of one statement per 20 rows. Iceberg commits every statement as a snapshot, so a
  busy audit table took up to 18 minutes a pass and held back every later table. Each
  warehouse dialect now sets its own bound-value limit (Databricks stays at 250), and every
  statement is also held under 256 KiB of values. Archives and script landing batches use the
  same limits.

- `history --format json` names each run's `bundle_id` and `metadata_version`; it reported
  both as null although the run had recorded them.

- A `FILE_VALIDATION` task's validation script is a script like a Python task's. The UI's
  "SQL / script" tab shows it as deployed for the run, and the catalog links it from the task
  and gives it a script page. Before, the tab said the handler had no script, and a catalog
  built with task definitions shown reported the file as unreadable.

- One SCD2 target can be written by a stewardship upload pipeline and a source pipeline; the
  stewardship guide describes the setup. `validate` and `deploy` now refuse SCD1 and SCD2
  writers of one target, naming each `PIPELINE.TASK (ACTION)`; the run-time refusal and the
  value-edit refusal name both writers too.
- An upload that changes, closes or deletes a row no longer overwrites its `CREATED_BY`; only
  `UPDATED_BY` names the uploader, as for service writes. Before, an upload closing a feed's
  SCD2 version stamped the uploader as that version's creator.
- `PROTECTED_VALUES` counts business values only. A feed writing NULL `UPLOAD_ID` to a
  row-locked key no longer counts `UPLOAD_ID` as a protected value.

- A published project's settings always belong to the project that published them. Runs,
  agents, re-parse, seeds, erasure and warehouse comparisons no longer need
  `Orchestration.Project` in the connector. Before, a connector without it failed deploy's
  re-parse with a bare `NoResultFound`.

- A task's mapping diagram is arranged symmetrically, as a mapping's Arrange All places it:
  tables stack on the left, each step sits one column right of its deepest input and is
  centred on the tables that feed it, and boxes line up on their headers. A chain of joins
  now steps in toward the middle, and the target sits level with the middle of its sources.
  Expanding or resizing a box grows it downward without moving it.

- `deploy` over the API applies config to the selected project when the project's
  `craft-connector.yml` names no `Orchestration.Project`. It used to refuse with
  `project '': expected an active project`.
- The catalog builds itself. `deploy` rebuilds it as its last step, and its JSON output has a
  new `catalog` key with the pages written. A controller start rebuilds each published
  project's catalog once, as the system actor. A deployer needs no separate `generate-docs`
  grant for this.

- Removed the Python task `SECRETS` parameter, `task.secret()`, and the agent claim's
  `secret_values` and `secret_provider` fields. Scripts read source credentials from
  their process environment. Remove `SECRETS` rows before upgrading.
- Local tasks share host trust and inherit the host environment except
  `ETL_CRAFT_TOKEN` and `ETL_CRAFT_ATTEMPT_OWNER`. API-only agent tasks inherit the agent
  environment without `ETL_CRAFT_*` variables. Keep host credentials off agents.
- An agent START report interrupted by a transport error records a transient failure.
  A child waits up to six seconds for START and exits before invoking task code if it
  receives no acknowledgement. The controller observes queued remote retries through
  completion, so a successful retry also finishes the pipeline run.

- `Profile` selects connector environments. Use `Deployment.Topology` for deployment sizing
  and `Object_store` in Artifacts, Logs and Uploads.Archive_to to name an S3 store.
  The loader refuses old sizing values and S3 locations that omit `Object_store`, with the
  replacement named in the message. Doctor and setup results expose `topology`.

- Artifacts and Logs can select storage locations by connector profile. API-only agents can read
  the shared connector without Engine DB or host object-store credentials. Invalid explicit
  profile variables identify the variable, the problem and the defined profiles.

- A run held by DRAIN now continues if the pipeline resumes just as task admission is refused.
  CLI callers that matched exit 10 for a DRAIN dispatch refusal now receive exit 35
  (`DRAIN_REFUSED`).
- A pipeline action refused for a missing permission names the roles that include it, for
  example `roles that include it: CAN_UPLOAD, CAN_RUN, CAN_MANAGE`. Before, it said the action
  needed the viewer role, which the refused account usually already had. When no active role
  includes the action (`data edit` has no built-in role), the refusal names `role add-action`
  instead of an empty list.

- XLSX uploads failed before validation: the staged file has no extension and the reader
  passed its path to openpyxl.

- The pipeline grid's oldest page of runs fills the grid with the oldest runs. Before, it
  showed only the few runs left over after the newer pages and left the rest of the width empty.

- A task's Mapping diagram and Column sources show only the business rules that task runs. A
  task that writes a table no longer lists every REJECT rule that checks that table. A
  `BUSINESS_RULES` task now draws the tables it checks feeding a Rules box with its own rules.
  Before, its Mapping tab only said that lineage is not derived.

- The task Mapping diagram draws the SELECT as the flow it executes. A filter on one table's
  columns sits beside that table, before the joins. Each join has two inputs, the rows so far
  and the table it brings in, and names both its kind and that table. A chain of joins stacks
  in one column. Set operations, derived tables and CTEs are drawn the same way. Catalog
  mapping steps gain `id` and `inputs`, which name the steps each one reads.

- A schedule tick missed while no controller was running, beyond the catch-up count, starts
  nothing and leaves no run row, as an overlapped tick already does; it no longer records a
  `SKIPPED` run. Closed calendar days still record `SKIPPED` runs for their dependents. The
  Monitor no longer counts a tick the overlap or catch-up policy skipped as a missed start.

- The run grid shows every task name in full: its name column is as wide as the longest name
  instead of cutting names off at a fixed width.

- Normal row business-rule checks end flags for keys removed from the target, including keys
  with only inactive versions. The rule reports how many cleared flags were gone and retains
  their history. Existing rows outside the run keep their flags until judged.

- A pipeline run's window has a Log tab: the run's own log (starts, queues, endings, controls) as a
  table to sort, filter by task or event, and search; the run page's Events view is the same Log.
  Its Details tab shows the run's key, label, status, SLA, who ended it and its parent and child
  runs instead of nothing. The task log's Level column names Info and Debug lines too.
- The browser never stalls on a long list: a table draws at most 200 rows and offers more, and a
  row's action asks whether it is available when it is reached (pointer, focus or open), not
  when it is drawn. The Tokens page sent one request per token and froze the browser.
- Tokens: task-attempt credentials are hidden unless asked for, a token past its expiry reads
  Expired, and an attempt's credentials are revoked once its process has ended.
  `etl-craft token create --token-stdin` registers a token etl-craft issued before, for an Engine
  DB rebuilt under a secret store that keeps it.
- Projects are listed as one sortable table, failing first, with each project's last failure.
  Administration sections are a grouped list instead of a tab bar that ran off the page.
- The run grid fills its pane as it is widened ("Fit the width" in Options, the default); a
  fan-out task opens into its work items, and an item a run did not use shows Not used; a task
  whose attempt waits for an agent shows Queued, not Running.
- An attempt log is a table of line, time, level, source and message, with a Source filter. Agent
  log lines carry their level and time, so the Level filter works on them; the closing line lists
  only the counts the task recorded instead of printing `None`.
- A task chosen in a run's task list opens its task run, and a failed try's failure is a tab of
  its own: no panel opens inside another.
- `OVERLAP_POLICY=SKIP`: a schedule tick due while the pipeline's run is still active starts
  nothing and leaves no run row; the new `AUD_SCHEDULE_CURSORS` table remembers it so it is not
  started late.
- `run --rerun` (with or without `--with-downstream`) prepares the rerun and returns: it reopens
  the run, records a `RERUN` request per task and resets what the engine skipped after the task,
  in one transaction. The controller runs the tasks, as it does a started run; on a host without
  a controller the command resumes the run itself. Before, the command ran the tasks in its own
  process while the controller also drove the reopened run, and the controller could end it
  between two of them, refusing the rest. A rerun request answered without running (its
  condition is not met, or it is refused at admission) is a `RERUN` row with an outcome.
- A run reopened after it met its SLA keeps `MET`: the SLA watch marks a breach only while the
  run's SLA is undecided. Before, recovering or rerunning an old run flipped it to `BREACHED`.
- An attempt that fails because the API was unreachable, or a proxy answered for it (HTTP 502,
  503 or 504), is classified `TRANSIENT`, so `RETRY_ON=TRANSIENT` retries it. It was `UNKNOWN`,
  and the message wrongly said to check the URL; it now says the API was unreachable or
  restarting.
- Recovering a run (`run --recover`) runs its failed tasks again even when `Retries` had been used
  up or did not apply to the failure's class. Before, with `Retries` above 0, the recovered run
  ended FAILED at once without a new attempt.
- `Retries` bounds automatic attempts only, counted since the run last started or was
  recovered: a recovered task that fails again gets its automatic retries again. Manual
  recovery and reruns have no limit.
- Recovering a run also decides again the tasks the engine skipped because a task failed (for
  example a merge whose `HAS_DATA` condition read the failed source): they run once the failed
  task succeeds, and `run --recover --dry-run` lists them as depending on it. Before, they stayed
  SKIPPED, so a recovered run landed its data and ended SUCCESS without merging it.
- Agents in separate containers on one node no longer share one CPU and memory allowance. Each
  container sees its own cgroup as `/`, so a task running on any agent used to count against
  every agent on the node, and the node ran one task at a time. Agents now report their cgroup
  namespace (`allocation.namespace` in `etl-craft agents --format json`) and share capacity only
  within one.
- A Trino query the coordinator dropped (`Query not found`, after its client stopped polling) is
  classified `TRANSIENT` and retried; it was `UNKNOWN`.
- When a lock takeover cannot stop the old holder's warehouse statements, the message now
  also names the login right it needs (Trino `kill_query`, PostgreSQL
  `pg_terminate_backend`, Snowflake `SYSTEM$CANCEL_QUERY`), as Deploying agents lists.
- `reconcile --attest-ended` passes over attempts cancelled before any agent claimed them: they
  ran nothing. Before, such an attempt stopped the command before it reached the lost
  attempt that needed attesting.
- `SCD2_MERGE` records every row it wrote as `ROWS_WRITTEN`: new keys, the new versions of
  changed keys and the versions it closed.

- Pipeline run durations leave out the time a run waited for event deliveries: grid bars, run
  headers, overviews and Insights averages show working time, and a run shows "Waited for
  events" separately. Run JSON carries `waited_seconds`.

- Tasks no longer count the whole target table after each write: the `SELECT COUNT(*)` is
  gone, with the `TARGET_COUNT` columns, the `TARGET_ROWS` run-condition fact (`validate` names
  the facts to use instead, such as `ROWS_WRITTEN`) and the "Target rows" statistic. A marked
  run's `--rows` is recorded as `ROWS_WRITTEN`, also in `AUD_RUN_INTERVENTIONS`; `history`
  lists `ROWS_WRITTEN`. Insights and the catalog's row charts show rows written.
- `SCD2_MERGE` counts new keys as inserted and changed keys as updated, as `SCD1_MERGE` does;
  a changed key's new version is no longer counted as an insert as well.
- The attempt statistics show this try's values only: the Median and Samples columns, the
  ▲/▼ marks and the task response's `success_cohort` are gone.

- A cleanly stopped process releases its Engine DB connection budget at once. Behind PgBouncer
  transaction pooling, its session tag stayed on shared server connections and held the budget
  until the pooler closed them (about ten minutes), so restarting every process at once left
  the controller and agents crash-looping. Task children now carry their own
  `etl-craft-child-<reservation id>` tag, which keeps only their allowance charged.

- In a full refresh, `HAS_DATA` on a task the refresh re-reads reads exactly as `SUCCESS`: the
  refresh rebuilds downstream even when no new source rows arrived, while ordinary runs still
  skip downstream work after an empty batch.

- UI: accents, a new personal setting (`on` by default; `etl-craft account settings --accents
  on|off`). The run grid gives each task an icon in its kind's hue, tags take a stable hue,
  DEV/SIT/UAT/SANDBOX environments are tinted (production stays red), and the overview trends are
  coloured. `off` keeps them neutral. The graph JSON names each task's `kinds`.

- UI: filters stay until cleared or sign-out. The pipeline page (per pipeline), run history,
  pipeline lists and the monitor restore the filters last used when opened without any; a link
  that names a filter keeps it. Signing out forgets them all.

- UI: the pipeline and run pages put the run grid on the left and the selection on the right: the
  pipeline overview, a run, a task across runs or one task run, with a remembered divider. They
  stack on narrow screens. Pipeline and task overviews show runs, failures, success rate, median
  duration, and duration and rows-in trends.

- `Docs_site.Show_definition` now also governs task code in the catalog. With it off (the
  default), task pages and the app's catalog **SQL / script** tab show neither `SELECT_QUERY` nor
  `SCRIPT_FILE` content, business rule pages hide their condition, the SQL files are not read,
  and each page says why. Column mapping and lineage are unchanged. Catalog JSON tasks carry
  `source_problem`. Turn it on for development and test profiles to keep showing code.

- UI: a fan-out task (Python work items) shows its item count on its run-grid row, as
  `task [4]`, and each cell names its items and failures. The task panel gets a "Work items" tab
  with each item's status, rows, start, duration, error and controls. History JSON grid cells
  carry `items_total` and `items_failed`.

- Lineage of a task that runs before its table's writer (a delete ahead of the append into a
  shared stage) resolves that table from its `columns.csv` contract instead of failing with
  "column could not be resolved" when the SELECT has a subquery.

- UI: row counts show in full with thousands separators (1,234,567) everywhere, never abbreviated
  to "1k" or "1.4M", and no longer wrap. The try pane beside a task resizes with a divider that is
  remembered per browser.

- `generate-docs --output DIR` over `--api` is refused: the folder would be on the server's host,
  not the caller's. Without `--output` the server writes `Docs_site.Output` as before.

- A full refresh empties only the append targets it reads again (tasks with `WATERMARK_COLUMN`
  or `PIPELINE_RUN_ID_FILTER`), the same ones it asks to confirm. An append that reads only its
  own run's rows appends as in any run instead of failing the refresh.
- An `EVENT_WAIT` task in a full refresh ends at once with a recorded reason and consumes no
  event: the refresh rebuilds from data already delivered, so event-driven pipelines can be
  refreshed.
- On Trino Iceberg, a `VARCHAR(n)` contract is compared as the `VARCHAR` Iceberg stores, so a
  table `SETUP_TABLE` built from it no longer reports type drift in `validate` or the catalog.
- A stewardship merge that reads a contracted stage's engine columns (`LOCKED`) types its upload
  control instead of refusing it.
- UI: result toasts leave after six seconds unless pointed at or focused; the run and pipeline
  task panes keep their heading, tabs and log toolbar in place while the log or details scroll;
  the catalog's task page shows the task's SQL or script source from its latest run.

- A deactivated SQL writer no longer turns off the catalog's contract comparison. A table
  whose writers are all inactive is compared with its contract as a plain source, its engine
  columns included, exactly as `etl-craft validate` reports it and as `config export` seeds it.

- `etl-craft pipelines re-parse --pipeline CODE` checks only that pipeline: its tasks, the
  pipelines its conditions read, and for lineage its SQL tasks and every task writing a table they
  read, transitively. Findings are the same as a whole-project pass gives the pipeline, and an
  upstream writer's breaking change still shows on it. At 5,000 pipelines and 50,000 SQL tasks a
  one-pipeline re-parse takes about 5 seconds instead of 2 to 2.5 minutes. `validate` reads task
  parameters in one statement instead of one per task.

- A catalog rebuild in a running controller no longer parses SQL tasks whose SELECT, target
  and source schemas are unchanged: their read-only check, tables, traced edges and mapping are
  remembered for the process. At 1,000 pipelines and 10,000 SQL tasks, the lineage pass of a
  warm rebuild drops from about 9 to 2 seconds. Results are unchanged.

- Large projects build their catalog and record lineage on SQLite: every data-dependent `IN`
  list in lineage recording, trigger links and the Engine DB table check is bound 400 values at
  a time, below SQLite's smallest limit of 999, so a project with tens of thousands of SQL tasks
  no longer fails with `too many SQL variables`. A cold build writes the lineage cache and table
  versions in batches instead of several statements per task, and catalog pages look up
  triggers, trigger links and edges from one index instead of scanning the whole project for
  each page. The catalog's content is unchanged.

- Incident handoff. Every alert subject, on email, webhook and Slack alike, starts with the
  environment (`[PRODUCTION]` for PROD). The built-in alert body adds the environment, the
  source run's latest failed attempt (task, try, attempt id, failure class, error class and the
  driver's error code) and the SLA deadline. Webhook JSON adds `pipeline`, `environment`,
  `failure` and `sla`, and `links` adds `audit` and `deliveries` beside `run`; links stay paths
  on the server, never built from a request's `Host` or forwarding headers, and nothing carries
  row data, SQL text or parameter values. A failed run's page in the browser has an
  **Incident handoff** to copy, linking to the pipeline's audit log and alert deliveries. A
  failed `etl-craft run` prints the exact `status` and `--recover --dry-run` commands for that
  run on stderr, and `run --recover --dry-run` in text format now prints its preview as a
  table instead of failing. `doctor` warns when no controller leader renewed in the last 60
  seconds (`Controller leadership`). The controller guide covers external monitoring of
  `GET /health`, and the Quick Start walks through the demo's deliberate failure.

- `SETUP_TABLE` creates its target from the table's contract, never from a SELECT: the target's
  active `columns.csv` rows in `COLUMN_POSITION` order, with their `DATA_TYPE` and `NOT NULL`
  where `IS_NULLABLE` is `N`, then `PIPELINE_RUN_ID`, the writing action's audit columns and
  `ROW_ID`. **Breaking:** a `SETUP_TABLE` task with `SELECT_QUERY` or `SCRIPT_FILE` is refused;
  remove the parameter and declare the target's columns in `columns.csv`. A target without a
  contract, or a contract listing a column etl-craft adds (such as `PIPELINE_RUN_ID` or
  `CREATED_BY`), fails before any DDL, and `validate` reports both. `etl-craft config export`
  writes the business columns of each existing `SETUP_TABLE` target that has no contract yet.
  Iceberg targets on Trino and Snowflake are created with their storage settings, as
  `CREATE_TABLE` creates them. The demo and the example config declare their set-up tables.

- Tables and columns carry their own documentation: `DOCUMENTATION` in `tables.csv` and
  `columns.csv` (`CFG_TABLES.DOCUMENTATION`, `CFG_COLUMNS.DOCUMENTATION`), deployed, exported and
  kept in the tables' history. The catalog's table pages show it, or the warehouse's comment
  labelled as the warehouse's where the contract has none; `deploy` never writes comments.
  With `--with-warehouse` and `Docs_site.Show_definition: true` in the profile (off by
  default, so UAT and production can keep it hidden), table pages also show the live table's DDL
  as the warehouse returns it (Snowflake `GET_DDL`, Databricks and Trino `SHOW CREATE`, DuckDB's
  stored statement, PostgreSQL rebuilt from its catalog), manual changes included, and the
  table's grants as `GRANT` statements where the warehouse has them, in one box with a copy
  button, or say why there is none.
  The catalog JSON adds `documentation`, `warehouse_comment`, `ddl`, `ddl_problem`, `grants`
  and `grants_problem` per table
  and `documentation` per column.

- Queue aging: an attempt queued for 30 minutes or more is claimed ahead of newer work,
  oldest first, so higher-priority pipelines can no longer starve lower-priority ones. Local
  runs and agents share the order; pool, project, pipeline, warehouse and resource limits still
  apply. `explain` (`aged_at`) and the task's Waiting panel say when an attempt aged.

- Alerts carry what the source run moved: `$$duration`, `$$tasks_succeeded`, `$$tasks_failed`,
  `$$tasks_skipped`, `$$rows_read`, `$$rows_written` and `$$rows_rejected` in subjects and
  bodies, a figures line in the built-in body, `statistics`, `tasks` and `tasks_more` in email
  templates and webhook payloads, and Tasks and Rows lines with a task table in the built-in
  email. A count no task recorded reads "not recorded" (null in JSON), never 0; at most 50
  tasks are listed, failed and rejecting ones first, with the rest counted.

- Monitor counts failing, late, waiting and running work in this project or across every
  project you can view, with environment badges, a window of 24 hours to 7 days, 15-second
  refresh that keeps the last rows when a refresh fails, and a selected row below the list.
  A scheduled row lists the schedule's next occurrences with calendar skips, pause and start
  condition. Home starts with the same four counts, linked to Monitor. `GET
  /api/v1/projects/{project}/schedule-preview` serves the occurrences (`schedule preview`
  action, held by CAN_VIEW).

- `GET /api/v1/monitor` reads the Operations Monitor across the projects you can see: pipelines
  whose latest whole run failed in the window, late work, waiting runs and running runs, each
  counted once, with exact counts and 50-row pages. Late work includes scheduled starts that
  never happened (derived from the schedule, its calendar, pauses and the definition's last
  change, with a grace of the lesser of five minutes and the schedule interval), scheduled runs
  still queued after their grace, and runs past or over their SLA. A schedule whose calendar is
  missing or inactive says "Schedule coverage unavailable". A successful single-task rerun no
  longer hides a failed whole run.
- Reads that resolve pipeline visibility for non-admin accounts are faster on large projects:
  the effective permission of each pipeline is computed once instead of per pipeline.

- A task that has not started shows **Waiting** in its panel: each recorded blocker (pipeline or
  task pause, retry delay, placement reason, gate or event wait) with since when, its next
  check and its deadline where recorded. A queued try without a recorded reason says
  "Placement reason unavailable", and a queued try no longer asks for a log it cannot have.
- Agents show each running attempt linked to its task and try (unless its pipeline is hidden
  from you), its PID, and on Linux its live memory and CPU at the latest heartbeat; macOS says
  **Not sampled**. `GET /api/v1/agents` adds `running` per agent and `deployment`, and the page
  says first when a deployment runs tasks without agents.

- Attempt logs read as events, 200 at a time: each log record with its traceback or
  indented lines, and any other line (script output, older formats) as severity Unknown. The
  log opens at its end, or at the recorded first error when the attempt failed; **Load
  earlier** and **Load more** page from there. **Find in log**, **Level** and **Step timings**
  search the whole log from its start on the server. **First error** opens the recorded error
  and says when it clears a filter to do so. An expired log says when it expired, and a log
  that cannot be read says so with **Retry**. `GET
  /api/v1/projects/{project}/attempts/{attempt_id}/log/events` serves the pages (`log events`
  action, held by CAN_VIEW); custom roles that list `logs` need `log events` to page events.

- Agents, Groups and Roles show the selected record below their list, kept in the address: an
  agent's running attempts and pending commands with its controls, a group's members with
  **Remove**, a role's commands. The group table counts members instead of listing them, and the
  role dialog is gone. On a phone, Administration picks its section from a grouped list.

- Pipeline and run pages give the grid, graph or Gantt the full width and open the selection
  below it: the pipeline's tabs, a selected run, or a task in a run with its try's evidence
  beside the logs. A run's task instances show a task summary with **Open task**. The details
  expand over the view, collapse to their header and step up with **Esc**; each level remembers
  its height. The grid keeps its scroll position while the details change. A selected run tints
  its grid column and a selected task its row; a task's name opens its definition and history
  below the grid instead of a dialog.

- Pipelines opens a project monitor: active runs, pipelines whose newest run failed, and
  schedules that will not start.
  Its Pipeline list groups scheduled work, pauses and uploads. Run history includes the
  historical calendar. Maintenance opens System health, and the header project switcher
  includes All projects. Existing page and scoped calendar bookmarks still work.

- The shared run and pipeline task panel shows typed failure evidence, exact error-line
  jumps, and recorded attempt statistics with recent success medians. The run's Statistics
  tab sorts and pages tasks, expands earlier tries, and opens the final try's retained reject
  reason counts.

- Failed attempts record typed first and last error events with their outcome. Selected-task
  and attempt reads can resolve the events against authorized live or archived logs and report
  when a stream expired, could not be read, or has no recorded location.

- Attempt evidence now records nullable peak RSS bytes and CPU seconds from the exact child
  `wait4` result. Selected task responses include medians and sample sizes from up to 20 successful
  runs. Resource evidence excludes detached processes started by a PYTHON task.

- Deploy and config plan refuse to retire an upstream still named by another project's
  active run or start condition. Validate reports existing breaks on the upstream row.
  Diagnostics count dependencies the caller cannot view without revealing their names.

- Set `START_CONDITION` in `pipelines.csv` to gate a pipeline on upstream run
  status, counts or duration. Deploy and re-parse derive the edges. The consuming
  pipeline's `CONSUME_REPAIRS` applies to both pipeline and task conditions.
  Backfills evaluate start conditions against assumed delivery. Dependency
  explanations return `kind` and the catalog returns `edge_kind` for edge labels.

- Task run conditions now live in `tasks.csv`. Deploy derives the task edges from
  those conditions. A failed task, including an ALERT task, now fails its pipeline
  unless `FAIL_PIPELINE_IF_FAILED=N`. Set `FAIL_PIPELINE_IF_NOT_RUN=Y` to fail the
  pipeline when a task is skipped by its condition.

- Changed: re-reading pipeline definitions is called **re-parse**, and "refresh" now means
  reloading data only (`REFRESH_TYPE`, `run --full-refresh`). `etl-craft pipelines refresh` is now
  `etl-craft pipelines re-parse`, and `lineage --refresh` is now `lineage --re-parse`; the old
  names are refused. The API routes are `POST /pipelines/re-parse` and `POST /lineage/re-parse`,
  the action names `pipelines re-parse`, `pipeline re-parse history` and `lineage re-parse`
  (role action sets follow), and JSON results list `reparses` with `reparse_id` and
  `previous_reparsed_at`. The UI says **Re-parse pipeline**, **Re-parse all**, **Re-parse
  selected** and **Re-parse lineage**. In the Engine DB, `AUD_PIPELINE_REFRESHES` is now
  `AUD_PIPELINE_REPARSES` (`REPARSE_ID`, `REPARSED_AT`), runs pin `SNAPSHOT_REPARSE_ID`, and the
  `pipelines.csv` column `BLOCK_ON_REFRESH_ERROR` is now `BLOCK_ON_REPARSE_ERROR`.
- Changed: `ROW_ID` is computed the same way on every warehouse, from the task run that writes
  the row: `TASK_RUN_ID × 2^32 + n`, continuing after the largest ID that task run already holds
  in the target. IDs are never reused after a replace, drop, delete or warehouse restore, and
  nothing about them is stored in the Engine DB. Seed loads and `adopt` use their audited request
  ID, negated. New targets get a plain `BIGINT` `ROW_ID` (a primary key on PostgreSQL and native
  DuckDB) instead of an identity column or sequence. `AUD_TARGET_ROW_IDS` and the agent's
  `RESERVE_ROW_IDS` report are removed; agents and the API must run the same version. Limits:
  fewer than 2^32 rows per task run and target. Databricks and Snowflake targets created earlier
  with an identity `ROW_ID` must be recreated before a `CREATE_TABLE` can replace them.
- Changed: every task log opens with the try, attempt, host, pipeline run, run date, refresh
  type, warehouse and task parameters (sensitive ones `[REDACTED]`, `INPUT_PARAMS` as keys only),
  and closes with `task succeeded in <seconds>` and the counts, or `task failed after <seconds>`
  with the failure class and the error. SQL tasks log each step's statement at INFO (cut at 20,000
  characters; a failed statement is logged whole), the watermark window, the reserved ROW_IDs, and
  each business rule's newly flagged keys (the first 20). A failed warehouse statement's message
  now says what to do. `--log-level DEBUG` is no longer needed to see the SQL.
- Fixed: a SQL task whose `TARGET_OBJECT` names its database no longer logs the catalog twice
  (`warehouse.warehouse.pre_ods...`).
- Fixed: an agent's first task after a restart or a deploy no longer waits 20-60 s for the project
  bundle. The agent fetched each file in its own request, and the API built a new object-store
  client for every file (measured on Support Insights: 116 files in 34-56 s). The agent now asks
  for many files per request, the API answers with up to 8 MiB of them through one client, and
  deploys reuse one client too. Agents and the API must run the same version.
- Fixed: every page of the browser UI has a Back button at the left of the top bar, including
  pages that are loading, failed to load or do not exist. It returns to the previous page; on a
  page opened directly (a link or a reload) it goes to the project's home page. The arrow beside
  some page titles, which always went to the list above, is gone.
- Fixed: idle agents no longer keep the API and a PostgreSQL Engine DB busy. A claim that found no
  work rewrote the queued tasks' wait reasons, and the change signal fired even when no row
  changed, waking every waiting agent to do the same again (measured on an 11-agent deployment:
  525 Engine DB commits a second with nothing queued). Signals now fire only for changed rows, and
  wait reasons are written only when they change.
- Fixed: `etl-craft agent health` answers without loading the command tree: about 0.13 s instead
  of about 2 s of CPU per probe, well inside a 3-second Kubernetes probe timeout.
- Fixed: an agent task's log starts the moment the agent takes the task (attempt, try, agent,
  pool and slot), then shows loading the project bundle and the handler starting, so a running
  task's log is no longer empty until its handler logs. Lines the agent's task process logged
  itself, including the traceback of a failed task, were dropped; they now reach the task log.

- Added: a full-width run page with failure summaries, task Graph, sortable List, Gantt with a
  critical path toggle, and filterable Events. Open it from a pipeline run or a run-number link.
  The Recover menu previews tasks before sending the audited recovery request. The same preview
  is available through `etl-craft run --dry-run` with `--recover`, `--restart` or `--rerun`.

- Changed: the pipeline page follows Airflow's layout. A dense grid of tasks by runs (dependency
  order, alerts last, newest run at the right, 10 runs by default) sits beside the details of the
  selected run or task; a path row (`pipeline › Run #n › task`) leads back up. The left panel
  switches between Grid, Gantt (the selected run's timeline) and Graph. A selected task opens on
  its log; its SQL / script tab shows the source as deployed for that run. Tasks, Task status (in
  the selected run) and Run status filters are spreadsheet-style checklists kept in the address.
  Task and attempt addresses open the same selection; a task's address opens its own
  panel (definition, history, lookups). Alert deliveries show one row per delivery.
- Added: `history` accepts `run_status` (repeatable) to list only runs in those states; paging
  keeps to the filter.

- Changed: pipeline grids and pipeline lists load their run cells and action availability in
  batches. Project-wide run history uses a single paged run selection. The History API accepts
  `cells` and `extra_run_id`, and definition capabilities return per-pipeline answers when given
  `pipeline_codes`.

- Fixed: ROW_IDs are no longer reused after a target is replaced or emptied.

- Fixed: catalog comparisons omit the staged upload control `LOCKED` from inferred merge
  target columns.

- Fixed: the diagram view no longer jumps back to its fitted position after you move it.

- Fixed: deploy and validate now tell the caller to ask an administrator to run
  `etl-craft alert-channel set` when an alert task names a missing or inactive channel.

- Fixed: `--api` commands that outlive the read deadline now wait for actions designed to run
  longer, including deployments and warehouse maintenance. Connection and request-send timeouts
  remain in force. Other actions whose response stalls after the request was sent exit 33
  (`API_READ_TIMEOUT`) and tell the caller to check the recorded outcome before retrying.
  Exit 27 still covers unreachable servers and responses that are not etl-craft JSON.

### 0.9.0 overview

etl-craft moves data with metadata-driven ETL/ELT pipelines. The Engine DB holds pipeline
configuration and audit records, and the controller schedules and supervises work against
one warehouse.

- **Warehouses:** PostgreSQL, DuckDB (native and Iceberg), Trino with Iceberg, Databricks
  with Delta or Delta UniForm, and Snowflake (native and Iceberg).
- **Engine DBs:** SQLite and PostgreSQL.
- **Install:** With Python 3.11 or newer, run `pip install 'etl-craft[duckdb]'` for DuckDB.
  Use `pip install etl-craft` for PostgreSQL, or choose the `trino`, `databricks` or
  `snowflake` extra.

From the [compatibility policy](https://docs.etl-craft.dev/reference/compatibility/#forward-upgrades-and-rolling-operation):

> Engine DB migrations are forward-only. Every release after the baseline must upgrade every
> earlier supported released baseline, including every earlier 1.x release once such releases
> exist.

Engine DBs created before 0.9.0 must be recreated with `etl-craft init-db`.

### Detailed changes

- Project and platform action controls use the server's availability answer; grayed-out
  controls show the reason only as an annotation on hover, focus or tap. This covers run and task controls, marks and
  checkpoint resets, item controls, uploads, catalog rebuild/validation/lineage/version and
  table-preview controls, warehouse checks, provenance/edit/unlock, purge/rehash/clone, and
  administration of accounts, groups and memberships, roles and commands, bindings, tokens,
  projects, pools, channels, announcements and erasure; agent commands and personal settings
  and password changes use the same rule. Exact targets additionally explain missing logs,
  invalid group/member identities, unsupported password targets, immutable roles, missing
  role commands, missing projects/channels, and non-merge task definitions. Run log downloads
  and access explanation now consume availability too. Incomplete confirmations name the missing
  input and remain keyboard reachable. Refetching table data keeps open
  action menus in place. The console retains CLI refusals on submit and role-filtered shortcuts.

- Pipeline details offer **Refresh pipeline** and the pipelines list offers **Refresh all**.
  Unavailable actions explain why on hover, keyboard focus or tap. Standalone refresh requires RELAXED
  governance and project management permission across the browser, CLI and API. Authorized
  deploys still refresh on STRICT projects. **Rebuild catalog** keeps its location and operation,
  and shows the server's reason when rebuilding is unavailable.
- Account administrators cannot disable their own account through the browser, CLI or API.
  The Accounts menu shows the disabled action and directs them to another administrator.

- `etl-craft deploy` is the one command that ships a project. With `Artifacts.Store` set it
  publishes the project's files as a bundle; then it applies `config/` (when the project has
  it), loads the seed tables (when the project has `seeds/`) and refreshes every pipeline, pinned
  to that bundle, stopping at the first step that fails. `deploy --plan` runs the same steps
  without writing. Over the API (`POST /api/v1/projects/{project}/deploy`) the server needs
  `Artifacts.Store`. `etl-craft bundle publish`, `etl-craft config apply` and `etl-craft seed
  apply` are removed, with their API routes; `config plan`, `config export`, `validate` and
  `pipelines refresh` stay. The JSON document is `etl-craft/deploy/1`; `config plan`'s
  `etl-craft/config-sync/1` drops `refreshes`. The built-in `CAN_MANAGE` role holds `deploy`
  instead of `bundle publish` and `config apply`.

- Alerts are one task kind, `HANDLER=ALERT`, naming a project channel of kind `EMAIL`, `WEBHOOK`
  or `SLACK`. The controller admits a separate alert run for each event the task's `ALERT_ON`
  names, and every kind is delivered with four attempts and recorded in `AUD_ALERT_DELIVERIES`.
  New events `SUCCESS` and `COMPLETED_WITH_ERRORS` join `FAILURE`, `SLA_BREACH`, `LOST` and
  `GATE_WAIT_OVER_<n>`. `alert-channel set --kind EMAIL --recipients 'a@x|b@y'` makes an email
  channel; `--url-secret` and `--signing-secret` are now only for `WEBHOOK` and `SLACK`.
  `ALERT_SUBJECT` and `ALERT_BODY` (with `$$trigger`) word the message for every kind;
  `EMAIL_TEMPLATE`, `EMAIL_TEMPLATE_TEXT` and `EMAIL_PIPELINES` stay for email channels. Webhook
  bodies gain `subject` and `body`. A subscription covers only events after the task, its
  `ALERT_CHANNEL`/`ALERT_ON` or its channel last changed, so adding an alert never replays
  history. Removed: `HANDLER=EMAIL_ALERT` and its in-run email; `EMAIL_TO`, `EMAIL_SUBJECT`,
  `EMAIL_BODY`, their per-outcome variants and `EMAIL_ON_STATUS`; SLA emails with
  `Orchestration.Email_recipients`, `Orchestration.Email_template` and the pipeline's
  `EMAIL_RECIPIENTS` (use an alert with `ALERT_ON=SLA_BREACH`; `Orchestration.Enforce_sla` still
  decides per environment whether `SLA_BREACH` is admitted); the run-start
  email relay probe (`doctor` still tests it); and `CFG_ALERT_CHANNELS.BODY_FORMAT`. Alert tasks
  need no dependencies. The Email alerts and Webhook and Slack alerts guides are one Alerts guide.

- Access is decided by one evaluator over stored action sets. The built-in `CAN_VIEW`,
  `CAN_UPLOAD`, `CAN_RUN` and `CAN_MANAGE` roles store their actions in `CFG_ROLE_ACTIONS` like
  custom roles (`role describe` shows them; they cannot be changed). Grants only add: a pipeline
  or tag grant raises access on that pipeline and no longer hides it from accounts with project
  access, and a pipeline or tag grant alone now opens its project, limited to that pipeline.
  `CAN_VIEW` alone is refused `upload` at admission (the upload itself already required
  `CAN_UPLOAD`); a batch control needs the action on every pipeline it names; an action escalated
  to admin (such as an Engine DB migration) is refused to custom roles too. `config plan` and
  `config apply` no longer report open/restricted switches: `tag_access_changes` entries drop
  `was_restricted`, `is_restricted` and `policy_change`.

- Both Engine DB `schema.sql` files are regenerated as the schema itself rather than a log of
  migrations: one `CREATE TABLE` per table with its comment and indexes, then functions, built-in
  rows and triggers. A fresh `init-db` builds the same catalog as before; the built-in history rows
  now name `baseline-0.9.0` instead of removed migration files. The Engine DB reference pages no
  longer describe the removed `CFG_PIPELINE_GRANTS` tables.

- Erasure happens at write time. Every managed SQL action whose target an active erasure entry
  covers filters its SELECT with `(column IS NULL OR column NOT IN (erased keys))` on each
  covered column, keys cast to the column's type and bound as parameters, so a resent
  identifier is never written and never reaches a new time-travel version. A Python script
  task deletes erased identifiers from its `TARGET_OBJECT` in the same attempt, after the script
  returns or fails. `HANDLER=ERASURE` is removed (and with it doctor's "no ERASURE task"
  finding); `erase` keeps its one-time delete of existing rows. API-only agents receive the
  keys for their attempt's own target through the new `ERASURE_FILTERS` agent report; the
  `ERASURE` report now serves Python script attempts.

- `etl-craft adopt-target --target T [--select SQL] [--keep-original] [--dry-run]` replaces
  `upgrade-targets`. It takes over a table etl-craft did not create as the target of its
  configured SQL writer: it builds a new table with the writer's managed columns and `ROW_ID`,
  copies the rows from the SELECT (default `SELECT * FROM T`), refuses NULL stamps or flags
  other than Y/N before the swap, and swaps it in under the target lock. The original table is
  dropped by default; `--keep-original` keeps it as `T_pre_adopt`. Managed columns the SELECT
  returns (`CREATE_DATE`, `CREATED_BY`, `UPDATE_DATE`, `UPDATED_BY`, `ACTIVE_FLAG`,
  `DELETE_FLAG`) keep their values; the others start as the adoption time, `adopt-target`, `Y`
  and `N`. Merge targets are rehashed. Admin only, from the CLI or the UI console
  (`POST /api/v1/projects/{project}/targets/adopt`); the Maintenance page no longer offers it.
- Warehouse targets from builds before 0.9.0 are no longer converted: the refusal of old
  `etl_protection_<hash>`/`etl_fingerprints_<hash>` side tables and the SCD1 `ACTIVE_FLAG`
  derivation and SCD2 soft-delete repair are removed. Every SQL task's target read no longer
  probes for the old side tables.

- The Engine DB starts from one 0.9.0 baseline. The 97 development migrations, their
  conversion steps and markers, and the upgrade path from 0.1.0–0.3.0 Engine DBs are removed;
  `init-db` records `baseline-0.9.0`, and `migrate` refuses an Engine DB created by an earlier
  build, naming the remedy: recreate it with `init-db` and apply the config files again. The
  only migration marker is `-- etl-craft: rebuild-metadata`. Removed with it: the
  `unknown environment` notice for pre-environment Engine DBs, `validate`'s metadata
  normalization warnings, and attempt logs outside the `project-<id>` folder.

- Access uses one binding model: accounts, groups and role audiences receive a built-in
  `CAN_VIEW`/`CAN_UPLOAD`/`CAN_RUN`/`CAN_MANAGE` level, a custom role, or one action on the
  deployment, an environment type, a project, a pipeline or a tag. New `role` commands manage
  named action sets; `access explain` shows an account's decision. Administration → Roles
  manages custom roles and deployment/environment bindings. Account base roles remain.
  Migration 0097 converts pipeline grants into `CFG_ACCESS_BINDINGS`, keeping identities and
  typed history, and adds guarded role and role-action tables.
- **Breaking:** access's old audience flag `--role` is now `--audience`; `--permission` is now
  `--role`. Access API fields use `audience`, `role`, `action`, `environment` and `deployment`;
  output schema `etl-craft/access/2` returns `bindings` and a single `change`, with
  `previous_role` and `project_level`. Config tag-match diagnostics use `audience:` principals
  and `role`/`action` fields, and custom matches do not make pipelines restricted. Bulk access CSV input (`access grant --file` and
  `docs/examples/access.csv`) is removed. Bindings of custom roles/actions imply read access
  only within their scope, never deployment-wide; only built-in levels restrict pipelines.
  Role changes and bindings beyond one project require a deployment administrator; identity,
  access and project administration, agent and host-only actions cannot be custom authority.

- `Secrets.Source_type` accepts `AWS_SECRETS_MANAGER` and `VAULT` (HashiCorp Vault KV v2). One
  secret holds every variable as a JSON object or KV entry; `Secrets.Path` names it,
  `Secrets.Region` (AWS) and `Secrets.Address` (Vault, else `VAULT_ADDR`) locate it, and
  `Secrets.Cache_seconds` (default 300) bounds how long a process reuses the values.
  Credentials come from the AWS credential chain or `VAULT_TOKEN`/`~/.vault-token`; Vault must
  use HTTPS except on localhost. No new dependency: AWS uses the existing `aws` extra.
  Error wording changed: `Secrets.Path` with `ENVIRONMENT` now says it is not used.

- Every secret value the engine resolves (Engine DB, warehouse, email, cloning, docs-site and
  privacy secrets) is masked as `[REDACTED]` in that process's logs, stored task logs and
  attempt log files. New `Redaction.Sensitive_patterns` (default `*TOKEN*`, `*SECRET*`,
  `*PASSWORD*`, `*KEY*`) hides team-named task parameters and `INPUT_PARAMS` keys in the
  catalog, the task read (UI, API, CLI) and warehouse clones, including run-captured
  definitions. Package parameter names such as `MERGE_KEY` are always shown.

- The run page has a **Timeline**: queue waits, dependency gates, event and child-run waits and
  attempts on one time axis per task, from recorded rows only. The run read
  (`GET /api/v1/projects/{project}/runs/{run}`) adds `timeline`, a list of segments with
  `task_code`, `kind` (QUEUE, GATE, EVENT, CHILD_RUN, EXECUTION), `started_at`, `ended_at`,
  `outcome` (the attempt status, or OPEN, SATISFIED, BYPASSED, REFUSED, TIMED_OUT, ENDED for a
  wait), `attempt_number` and `deadline`. Run lists and other reads leave it empty.
- Erase results, previews and ERASURE attempt results state, per table, where erased rows stay
  readable through time travel (`old_versions`: Iceberg snapshots, Delta table history or
  Snowflake Time Travel), whether that retention is `bounded`, and a `retention` statement naming
  the bound (`SNAPSHOT_RETENTION_DAYS` on Trino over Iceberg, Snowflake's
  `DATA_RETENTION_TIME_IN_DAYS`) or the setting to configure. `doctor` warns, under
  **Erasure physical retention**, for each erased table with no bound it can confirm. Erasure
  still never expires snapshots, vacuums, restores or rolls back a table.
- **Breaking:** remove `hold`, `release`, `holds`, HOLD/RELEASE controls, the holds API and task
  wait pauses. Pipeline pause now drains admitted runs by default (`--active-runs DRAIN`);
  FINISH lets them complete, and existing pipeline pauses retain FINISH. Replace an open pause
  atomically with `--replace`. Task pauses require an outcome and apply to tasks that have not
  started, including in earlier-admitted runs. The Paused page replaces Held and paused, with
  old browser addresses redirected. Migration 0096 refuses development-only holds/wait pauses
  and asks for recreation of that development Engine DB.

- Top-bar search keeps keyboard-selected results visible and announces the selected option;
  failed searches show their cause and a Retry search button without hiding page shortcuts.
- Full-page navigation focuses the content pane; workspace tabs and run/task selections retain
  focus. Action feedback stays until dismissed, with a larger desktop and touch close target.

- Pipeline Pause/Resume uses one shared confirmation in the pipeline header and Pipelines row,
  including the scheduled resume choices. Held and paused keeps pause facts and pipeline links;
  resume from the pipeline page instead of its duplicate pipeline Resume button. Bulk pipeline
  controls, task Resume/Release, Run now and the distinct Recover/Reconcile actions remain.

- Catalog Mapping keeps one diagram at every width; Column sources now holds its column table,
  stage conditions, rule expressions, provenance and declared table-level sources instead of
  the duplicate Table view toggle.
- Catalog pipeline Runs moves to a link to live Runs filtered by pipeline; old tab addresses
  redirect there. Task-specific Runs remains. Table writer/reader facts appear once in Overview,
  and the Open gaps tile replaces the repeated gap link under Needs attention.
- One Catalog header control collapses or expands its sidebar across all catalog pages,
  replacing diagram Full width controls while keeping application navigation independent.

- Pipeline Overview no longer repeats recent-run lists; the workspace grid and Runs tab keep
  run identifiers, outcomes and durations, while Overview keeps its summaries and history links.
- Pipeline Tasks and Details tabs are consolidated into grid task details, the existing task
  definition/parameter page and pipeline header facts. Old tab links open Overview without
  losing the selected run or task; long parameter values wrap on the task page, and descriptions
  remain in the catalog.
- The pipeline Calendar moves to Scheduled runs as Run history by day, with a pipeline filter
  and earlier-history loading. Old Calendar links retain their pipeline scope.

- Diagram canvases and expanded windows draw persistent scrollbar tracks and thumbs consistently
  across browsers, including when native scrollbars are hidden. Shared controls support thumb
  dragging, track clicks, arrows, Page Up/Down, Home/End and touch; node content keeps native scrolling.

- Selected mapping and lineage columns keep their complete outline visible at the first and
  last rows of a scrolling window.

- Diagrams have framed working surfaces with persistent horizontal and vertical
  scrollbars synchronized with pan, zoom and Fit view. Expanded objects use framed title bars;
  collapsed tasks use type icons with their names underneath. Workspace panes and column lists expose
  clearer frames and neutral scroll tracks. Run grids keep the newest column clear of native
  scrollbars; task identity stays separate from its run status. Connection anchors stay hidden,
  with three-dot resize grips in mapping windows’ scrollbar corners and persistent scrollers
  on both axes in expanded windows.
  Oversized graphs start at their first object. Selecting a wire highlights its recorded path
  and endpoints without navigating or moving the view; Enter/Space and Escape work too.

- Shared tabs support arrow keys, Home/End and contained scroll cues. Table, pane and inline
  targets are easier to use without changing the frame; dense run charts offer a keyboard/touch
  run chooser. Mapping resize grips stay visible, leave column scrollbars clear and support
  keyboard resizing; diagram move buttons pan without dragging. Collapsing a resized node restores its compact header and keeps its size.

- Diagram headers expand on a single click; mouse double-click opens catalog details in a new
  tab without toggling expansion. The shared Node actions menu offers catalog details,
  expansion and a new-tab action for keyboard and touch users. Main navigation and run/task
  inspection stay in the current tab; documentation and external links announce their new tab.

- Table **Lineage diagram** boxes expand into columns and highlight recorded upstream/downstream
  paths, using the same mapping controls. **Column sources** names the upstream-column list and
  offers a Writing task filter for targets with multiple writers. Empty task/table lineage views
  show the recorded cause when tracing is unavailable.

- Column-mapping wires stay attached when a node’s column list scrolls or its box is resized.
  Hidden columns share the visible list boundary instead of leaving detached wire segments.
  Drag mapping headers to move individual nodes; larger resize targets keep the canvas steady.
  Neutral filter/expression markers distinguish row logic from selected lineage, and a visible
  source-alias key explains SQL names beside resolved object/column labels. Aliased subqueries
  and CTEs retain their recorded SQL instead of being presented as physical tables.
- Diagrams use distinct cyan, violet, magenta, teal and brown category families, separate from
  run-state colours. Legends show real renderings of active selections, conditions, dependencies
  and row markers; runtime dependency labels and patterns match their keys.
- Browser polish keeps the conventional frame and sharp edges: distinct table headers, aligned
  diagram toolbars, wider column/pane resize targets and visible keyboard focus. View keys
  start closed unless previously opened and keep their close button visible when scrolled.
  Desktop catalog diagram panes fill the available frame; Fit view fits the whole diagram.
  Mobile branding and resize controls have accessible
  names and values, and decorative sparklines stay out of keyboard navigation.

- Project navigation and dashboard completion: Pipelines lists dependency conditions and the
  last run beside its recent-success marks; pipeline grids put the newest run on the right.
  Old run links retain task and view selections when opening the pipeline workspace.
  Home owns the dashboard implementation; the old Insights address remains a redirect.
  Pipeline list/detail JSON adds `depends_on`, shared with the dependency column.
  On phones, Home tabs scroll within their gutter and run rows become labelled cards with
  single-line run labels, full-label tooltips and stacked filters.

- A new product mark (a hollow layer over a stem and two woven chevrons, sharp mitered line art in the accent colour) in the interface, favicon and catalog pages, with its vector sources in `brand/`. The terminal banner is now a taller, crisper 20-row by 38-column two-tone half-block rendering of the mark beside an `ETL-CRAFT` block wordmark and the aligned facts, drawn only on a terminal wide enough for it.

- Browser interface: a standard application frame (header, flush navigation with a divider and a
  bar on the selected item, footer with the etl-craft and schema versions) replaces the floating
  rounded page; the project and environment are one segmented control; neutrals are slate; the
  accent is kept for actions, links and focus; diagram colours are three role colours instead of
  eight. Every control shares one height token (44 px on a phone) and one segmented toggle, and a
  lint rule and a browser test keep it that way.

- `etl-craft run --full-refresh`, a one-time full refresh of a pipeline, or with `--task-code` (and
  `--with-downstream`) of a task and what reads it. The incremental tasks in scope read from the
  start for that run only, store the position they reach when they succeed, and the next run is
  incremental. `APPEND_TABLE` targets are emptied first, after a confirmation: a terminal prompt or
  `--yes`, HTTP `428` with `empty_targets` over the API, and a switch in the **Run now** dialog;
  the new exit code `31` (`CONFIRMATION_REQUIRED`) means a confirmation is missing. Needs a
  `--reason` and refuses a target with human-protected rows or another writer. Engine DB migration
  `0095` adds `AUD_PIPELINES_RUN_LOG.FULL_REFRESH` and `FULL_REFRESH_PLAN`; runs show `full_refresh`
  in their JSON and as "full refresh" in run lists, and a full-refresh run cannot be restarted.

- Snowflake: a structured `ARRAY(NUMBER(38,0))` (or `OBJECT`) result column is no longer created as a plain
  `ARRAY`, which Snowflake refused on the merge. The driver reports both alike, so `OBJECT` and `ARRAY`
  result types are read from the materialized catalog metadata instead of guessed.

- Native catalog shape `etl-craft/catalog/2` replaces shape 1 with definition-level dependency
  facts, three lineage states and task mapping operators. Rebuild existing catalog folders.
  Pipeline Graph and task Mapping share collapsible symbol nodes and text/table alternatives.
  Expanded mappings trace each named column port through transformations to its target; compact
  views retain the same paths, and task-type symbols stay visible under the status overlay.
  Diagrams retain left-to-right stage order, never render node text below 12 px (a wide diagram
  opens at 100% from its first column and pans), and offer Full width to hide the catalog tree.
  One floating Key lists what each diagram, run graph, run grid and run history strip shows;
  status entries come from the shared status table. Entry and exit boxes show names without a
  kind prefix. The pipeline Graph tab keeps a minimum height on a phone, and fit no longer
  centres and clips a graph wider than its pane.
  Python ingestion tasks may document external sources with owner-approved `LINEAGE_SOURCE` and
  `LINEAGE_COLUMNS`; validation checks their target columns, but execution never reads them.
  Replace pre-0.9 `SOURCE_OBJECT` catalog hints with `LINEAGE_SOURCE=system.object`.
  Dependency edges use neutral patterns and badges; colours remain reserved for run status.

- Channel alerts resolve only administrator-approved references directly, without synthesizing
  or parsing task-level `SECRETS`. Agent claims skip script declarations for channel alerts;
  Python scripts retain their explicit `SECRETS` admission.

- Pipeline Access tabs let delegated managers grant and revoke group, account or role
  permissions on that pipeline, using the existing server authorization and audit.
  Administration retains project and tag grant management.
- Administrators manage webhook and Slack routing through `alert-channel set|list|disable`,
  the API and Administration. Developers choose approved `ALERT_CHANNEL` names and `ALERT_ON`
  selectors on ordinary alert tasks, without `SECRETS` declarations. Recorded failure, SLA, LOST and prolonged-wait events admit isolated
  alert runs even when the source pipeline is paused. Migration 0094 adds channel metadata
  and append-only delivery evidence in both Engine DBs. Signed HTTPS delivery uses bounded
  retries and at-least-once recovery; source runs are unchanged and alerts cannot loop.
  Pipeline and project documents and pages show sanitized delivery history.

- `run --param TASK.PARAM=VALUE --request-key KEY` records immutable per-run data-input
  overrides through the shared RUN operation, API and Run now dialog. Duplicate keys and
  invalid inputs refuse; matching submissions return the recorded run without new dispatch.
  Retries, recovery and agents use the pinned base plus recorded values; explicit restart
  copies them only when its new definition is compatible. Migration 0093 adds the guarded
  `AUD_RUN_PARAMETER_OVERRIDES` table in both Engine DB dialects. Run documents and details
  show `parameter_overrides`; existing configuration is untouched.

### Rolling compatibility checks (S7.G)

- Agent admission accepts same-major package peers through one shared range rule; refusals name
  both versions, the compatible range and the upgrade remedy. Wire schema generations stay exact.
- From package 0.9.0, known Engine migration checksums stay immutable while later additive Engine
  ledger entries are accepted. The additive SQL gate applies after the `v0.9.0` baseline tag;
  unreleased pre-baseline migrations are unchanged. Actual old/new-binary acceptance awaits 0.9.0.
- Settings, CSV columns, built-in parameters and CLI options have one installed introduction
  registry. Unknown inputs name the installed version and upgrade remedy; known unsupported
  inputs also name their required release. Built-in unknown task parameters now fail validation
  and execution rather than warning and being ignored. Python scripts retain their own arguments.

### Compatibility policy and pre-public inventory (S7.G)

- Document the approved 0.9.0 compatibility baseline, retained 0.9.0 contracts through 1.x,
  removal no earlier than 2.0.0 after one complete minor of warnings, and additive rolling-upgrade
  obligations. The policy distinguishes those obligations from current exact-version checks.
- Core runtime dependencies before and after: `jinja2>=3.1.6,<4`, `psutil>=6.0,<7`,
  `psycopg[binary]>=3.3.6,<4`, `pyyaml>=6.0.3,<7`, `sqlalchemy>=2.0.54,<3`,
  `sqlglot>=30.22,<30.23`, `watchdog>=6,<7`. All seven have direct runtime use; none moved or removed.
- Deleted public names: none. Retain released-schema conversion/history readers, warehouse
  upgrade commands, documented exports and active dialect fallbacks; deleting them changes
  behavior and needs a contract-specific owner decision. No compatibility shim was added.

- Browser/API sign-out revokes the local session, then returns an HTTPS provider logout URL
  when discovery advertises one. Its return address is the configured public origin; foreign
  addresses are refused. Providers without a logout endpoint retain local-only sign-out with
  an explicit message. CLI sign-out remains local and ID tokens are not retained.

- Browser SSO can use authorization code with PKCE and a required nonce. Configure the optional
  `Auth.Browser_state_secret` variable reference (at least 32 secret bytes) and the existing public
  URL; state is signed, expires after five minutes and cannot be replayed across server copies.
  Without the setting, browser sign-in explains the device-flow fallback. CLI device login is unchanged.

- A failed browser identity refresh no longer confirms expiry from cached session data.
  The guard retries on its existing minute schedule; server authentication refusals still end
  the session on screen.

- Home loads the daily chart and sparkline renderers on demand, reserving their dimensions
  while they load. Routes without those charts no longer download their rendering library.

- Run requests and reconciliation require a reason under STRICT governance in every environment,
  including DEV. RELAXED projects permit empty reasons. Browser run-action dialogs use the same
  project governance value; production remains STRICT and retains typed confirmation.

- Browser failure classifications, sources and codes appear only under Process details.
  Empty tables and charts show caller-specific next steps. Dense statuses use a compact dot
  and word, retaining failure and warning pills and the pills on detail pages.

- Graph Fit view uses the same readable minimum zoom as automatic fits. Home shows one-to-four-day
  windows as dated run totals and average durations, with zero-run days retained; longer windows
  keep their daily chart and capped bar widths.

- Run and task-run displays show the stored readable label beside the integer throughout the
  CLI, browser and catalog histories. CLI text labels and the browser copy action include shell
  quoting. Existing JSON identity fields and numeric link targets stay unchanged; run-bearing
  API responses include display labels. Log download bytes stay unchanged, with CLI identities
  printed to standard error.

- `--run-id`, API `run_id` fields and run addresses accept either a positive integer or the
  complete stored run label. Labels match exactly, including case; mismatches name the expected
  label only when the run is visible in the selected project. Bare integers remain valid.
  The browser validates the full address through the same operation resolver instead of using
  its numeric suffix alone. Stored labels, numeric result IDs and run-key selection are unchanged.

- The run grid puts the newest run beside task names with larger status squares. Sparse rankings show numbers, shared
  form controls and disclosures keep page controls consistent, nested pages have breadcrumbs,
  skipped task rows name their failed upstream, and catalog gaps include a next step.
  Attempt IDs live under Process details. Catalog duration charts use the recorded start/end times.
  Graph code and catalog pages load when opened. Run now reasons follow project governance.
- Text log timestamps use UTC with `Z`. HTTP startup logs the bound web interface address.
  Completed command requests show SUCCESS or FAILURE through linked append-only audit events;
  the original request event remains immutable.
- `status` and `history` accept an exact `--run-id` without a pipeline name, subject to the same
  project and pipeline permissions. Implicit ended-run selection stays refused; candidates list
  readable labels, statuses and exact selectors, newest first. Terminal tables align columns,
  status durations and SLA budgets use readable units, and pipelines includes last/next run times.
  Piped table columns and JSON shapes are preserved. Text audit lists show the newest 100 entries
  in each section; JSON retains the complete result. Help groups commands, suggests typos and
  lists global options once. `run` shows WARNING and above in the terminal by default, while
  child attempt logs retain INFO detail; `--log-level INFO` restores terminal progress.
- `account add --password-stdin` reads one temporary USER password line from a pipe without
  putting the secret in arguments or audit records. Noninteractive password errors name this remedy.

- Home's time presets match the height of its custom-range and pipeline filters on phones,
  keeping wrapped date controls aligned.
- The pipeline grid uses one adjustable divider. Task names automatically expand to the longest
  name as space allows and narrow only when needed to keep the latest run visible; their own
  boundary is not adjustable. Active-run graphs refresh task statuses, including skipped tasks,
  with the shared status colours while the run remains in progress.
- Home summaries, dashboard windows, time-labelled run grids and session warnings follow the
  account's Time display and timezone settings. Search names task handlers in words, and System
  health shows the schema number with the migration filename available on hover.
- The UI names every status the server records in words, with its own symbol: Timed out is red, Lost and
  an SLA breach are amber, Cancelled, Held and Stopped are slate; a failed run no longer shows its SLA as met,
  and a finished run's untouched tasks show as not started (or skipped) instead of queued. In dense lists
  only failures and warnings keep a coloured pill.
- A failed run opens with its failed tasks and the first one's error. Recover run is the one primary action;
  the run's other controls, its key and its logs are in one Actions menu, each control with what it does and,
  when it is not possible, why. The Catalog has one primary action, Rebuild catalog, and a More menu.
- Tables fit their pane from 640 px wide instead of scrolling sideways; account actions are in each row's
  menu. Every time on screen follows the account's Time display setting, and durations have one format
  (6.4s, 2m 06s). Engine codes are shown as words (Email alert, any upstream succeeds, Unknown), attempt
  internals sit under Process details, and unmeasured counts are left out.
- The run grid's runs sit beside the task names; a large graph opens at a readable zoom and pans; duration
  charts with fewer than five runs are replaced by the numbers. Pages reached from the navigation have no
  back arrow, empty lists say what fills them, catalog tasks are listed in run order, and production is
  marked with a shield in the strip, its badge and every confirmation. On a phone the top bar has search
  and a selected run's details come before the grid.
- The session warning reads the account again before saying a session has ended.
- Home is a dashboard that fits the window instead of one long page of tables: tabs for Overview (headline
  tiles, runs per day, average duration per day, success rate by pipeline and the latest runs), Pipelines,
  Data, Quality, Failures and Latest runs, with 24 h, 7 day and 30 day presets. Charts are drawn in the app
  (no chart library) with a readout on hover or focus. Gaps are counted correctly (matched, undeclared and
  expected checks are not open gaps), the Quality tab of a table lists only real gaps, destructive buttons are
  outlined in red until confirmed, and wrap-text is one setting in Personal settings.
- A table's catalog page has a Data tab: the first 100 rows, read from the warehouse, for developers and
  above (`etl-craft catalog preview --table T`, `GET /api/v1/projects/{project}/table-preview`,
  `etl-craft/table-preview/1`). Only catalog tables are read, and each request is audited.
- The pipeline page has a back arrow, and Details now holds the task definitions; pipeline documentation
  lives only in the catalog. The workspace and the catalog fill the window instead of a centred column, and
  the table Lineage tab is split into a graph (with depth and direction) and Column lineage.
- The UI's Catalog is a data explorer rendered by the app instead of the generated pages in a frame: a
  resizable tree of pipelines, tasks and warehouse tables with search, and pages for a table (Overview with
  its columns, Lineage, History, Quality), a pipeline, a task and the schema and lineage gaps.
  `generate-docs` writes `catalog.json` beside the HTML site for it (`etl-craft/catalog/1`); the site is
  unchanged and still what `publish-docs` publishes.
- The pipeline page gains the rest of the Airflow DAG page: Calendar, Audit log and Code (each task's
  definition) tabs, an Options menu on the grid (duration bars, column labels) and a minimap on large graphs.
  The Pipelines list shows each pipeline's description.
- The UI's pipeline page follows the Airflow DAG page: a facts row (schedule, latest run, next run), and
  tabs for Overview (runs, failures, success rate and median duration over a window, the last ten
  runs), the selected run, Runs (now filterable by state), Tasks, Details and Documentation (the
  pipeline's `DESCRIPTION` and each task's `DOCUMENTATION`). The pipeline views
  (`etl-craft/pipeline/1`, `etl-craft/pipeline-list/1`) gain `description`.
- The pipeline workspace's panes resize (drag the divider, or focus it and use the arrow keys; Home resets;
  the width is remembered in the browser). The Graph view fills its pane and keeps the whole graph in
  view as it is resized, laid out top to bottom in a tall pane or left to right in a wide one, with
  Horizontal and Vertical buttons to choose.
- The UI's Runs page filters by pipeline tag, like the Pipelines page (`?tag=` repeats to require every
  tag), and both always show the tag filter: with no tags declared it says where they come from
  (`PIPELINE_PARAMETERS.TAGS`).
- The UI shows a pipeline and its runs as one workspace: a grid of tasks against recent runs, each run
  topped by its duration bar, beside a panel with the selected run and its tasks, which open in place.
  A run's address is its pipeline's with `?run=ID`; the older run address redirects to it.
- A token is its current row: the Engine DB keeps no `AUD_CFG_API_TOKENS_HISTORY` table, so a token's
  last-use date no longer writes a history version. Create and revoke stay in `AUD_ACTIONS`. A
  development Engine DB that applied the earlier migrations is recreated.
- `etl-craft config plan --bundle latest|ID` and `config apply --bundle latest|ID` read a published
  bundle's `config/`, so a CI runner with only a developer token (project CAN_MANAGE) can apply what it
  published over `--api` (`GET /api/v1/projects/{project}/config/plan` and `POST .../config/apply`).
  Bundles now include the project's `config/` folder (publish again to use an older project with
  `--bundle`), the apply pins its pipelines to that bundle instead of freezing the host's folder
  (`ReparseInput` gains `bundle`), and the API refuses a folder: `config apply` without `--bundle`
  stays on the controller's host.
- `etl-craft login --name NAME --password-stdin` signs in without a terminal, reading one password
  line from a pipe (as `setup --password-stdin` does), so a CI job can bootstrap an ephemeral Engine DB.
  A terminal on stdin, or `--name` without `--password-stdin`, is refused; the password never enters
  arguments or the audit record.
- A pipeline can validate the files an `EVENT_WAIT` with `EVENT_FILE` admitted in the same run: set the
  `FILE_VALIDATION` task's new `SOURCE_EVENT=<wait task code>` (the task must depend on the wait with
  `SUCCESS`; `validate` refuses a name that is not that pipeline's file wait). Each admitted file is
  checked with the task's format, size and script exactly as an upload, and its decision, SHA-256 and
  size are recorded in the new append-only `AUD_EVENT_FILE_DECISIONS` (migration 0086). Files then reach
  later tasks (`task.event_files`, `$$event_files`) only once accepted, and a task refuses to start when
  an accepted file changed since it was read; a retry keeps the first recorded digest. Without
  `SOURCE_EVENT` nothing changes. The agent report action gains `EVENT_FILES` and `EVENT_FILE_RESULT`.
- `etl-craft about` is now a banner: the product mark beside the package, Engine DB schema and server
  versions, the signed-in account and role, live controllers and, with `--project`, the project and its
  environment (PRODUCTION in red). It draws the mark and colour only on a terminal (none with `NO_COLOR` or
  `TERM=dumb`, a narrow terminal, or `ETL_CRAFT_NO_BANNER=1`) and prints plain rows when piped; `--json` is unchanged. Running `etl-craft` with no command on
  a terminal shows the mark and version above the usage (the exit code stays 2).
- The new browser interface is now the only one, served at `/ui` (sign-in at `/ui/signin`). The
  server-rendered pages, their scripts and styles (including htmx) and the `/app` preview address
  are removed, as are the live-update stream (`/ui/projects/{project}/live`) and the pages' HTML
  error and result pages: the sign-in actions answer `{"redirect": ...}` to the browser, and
  every refusal under `/ui` is JSON. `/ui/projects/{project}/console` (POST),
  `/ui/projects/{project}/console/commands` and the catalog frame's
  `/ui/projects/{project}/catalog/files/...` remain as the interface's own routes. A run's page now offers
  the run log and a zip of its logs for download and, for operators, Reconcile; the Pipelines page offers
  Refresh all to developers (found missing by the capability-matrix test, which now reads `ui/src`). The
  interface keeps the old one's keyboard shortcuts dialog (`?`), Copy run key and a live status line ("Live ·
  updated N s ago", or that updates were lost); pages refresh by polling and pause while a dialog is open.
- Signed-in sessions, from the command line and from the browser alike, now end after idle time as well as
  at `Auth.Session_hours`: the new `Auth.Session_idle_minutes` (default 60, range 5 to 10080) sets how long a
  session may go without a request, and `etl-craft login` is needed again once it has (renewal with a refresh
  token follows the same rule). Activity extends it, never past `Session_hours` from sign-in; service and
  agent tokens are not affected. A page's own refreshes carry `X-ETL-Background: 1` and do not count as use.
  The new interface warns ten minutes before the end ("Stay signed in") and, when the server ends the
  session, shows "Your session has ended" with a sign-in that returns to the same page. `GET /api/v1/whoami`
  reports the earlier of the two ends as `session_expires_at`.
- The new browser interface gains System health, Agents (drain, resume, stop), About, personal settings,
  password change, search with recently viewed pages (press `/` or Ctrl+K), Administration (accounts,
  groups, tokens, access, projects, pools, announcements, erasure), project Maintenance (purge, rehash,
  audit-column upgrade, clone, each with a preview) and its own sign-in page at `/app/signin`, with SSO
  where configured. `GET /api/v1/login/methods` now also returns the sign-in `contact` and `notice`, and
  a client that asks only for JSON receives `{"redirect": ...}` from the sign-in actions. Lists in the new
  interface no longer wrap values by default: hover shows the full value and "Wrap text" wraps them.
  A refused request value keeps the case of the values it lists (`'BOTH', 'UPSTREAM'`).
- The etl-craft mark is now a solid tile (layered chevrons under a plane, white on a blue gradient, dark on a
  light blue one in the dark theme) in the new interface, the browser console, sign-in, the offline catalog and
  the favicon. The new interface also now sets the project favicon.
- The new browser interface gains Insights (summary, runs per day, pipelines, rows by task, failures, rules,
  schema checks, latest runs, with CSV), the command console (tab completion, history, your recent requests)
  and the Catalog page (validate, rebuild, refresh lineage, record versions, and the generated catalog in
  place). "Refresh lineage" reports how many tasks were traced and names any task that could not be traced
  with its reason. The console's commands for tab completion are served at
  `/ui/projects/{project}/console/commands`, and a client that asks for JSON gets JSON errors from `/ui` paths.
- The new browser interface gains Uploads (choose a pipeline, upload a file, see its receipt and recent
  files), and on a task's page the offset or watermark reset (recorded against a chosen run) and the data
  lookup of one business key with value edits and unlocks for administrators.
- The new browser interface gains a task's history page (runs with row counts, definition, kept offset,
  CSV), the attempt page (outcome, evidence, log), run items (rerun, cancel, mark), the pipeline run
  matrix and run filters, why a task is in its state, and run and task controls (hold, release, stop,
  abort, restart, mark) that show why an action is unavailable. All writes use one confirmation.
- The new browser interface at `/app` gains Pipelines (tag filter, bulk pause and resume, CSV export),
  a pipeline's page (run durations, runs, task graph with lineage, Run now, Pause and Resume),
  Scheduled runs, and Held and paused (release holds, resume pipelines and tasks). Every write
  goes through one confirmation naming the project and environment.
- A new browser interface (React, built with Node at release time and shipped prebuilt in the
  wheel and sdist; users need no Node) is served at `/app`: Home, a pipeline's runs, and one run
  with its task graph, attempts and logs, plus a run-level "Recover run" action behind a
  confirmation naming the project and environment. The existing pages remain until the
  remaining pages are rebuilt.
- Identity replies include the selected project environment; login and whoami remain available
  while a temporary password requires replacement. The whoami API accepts an optional project.


- Show existing project environment in CLI text/JSON and catalog headers; require typed project
  confirmation for production CLI writes, or --yes for noninteractive execution.
- Prefix alert/SLA subjects with environment and ship designed multipart email templates.
  EMAIL_TEMPLATE/EMAIL_TEMPLATE_TEXT and Orchestration.Email_template select confined,
  sandboxed project templates in bundled email_templates/. Jinja2 is now a core dependency.


- Agents stop and record the real child ending when the parent START report encounters an
  API outage. The failed attempt names the START exchange and remedy instead of renewing
  a permanently CLAIMED reservation. Existing stuck attempts require draining/replacing the
  owning agent, expired-lease reconciliation and explicit retry; no audit rows are backfilled.

Warehouses are optional extras. Core bundles none. `all` is core plus the UI, for a single machine.

### Added

- The controller records the `Orchestration.Allowed_auto_restarts` it runs with on its `AUD_CONTROLLERS` row
  (migration 0090), `etl-craft about` and `GET /api/v1/about` report it for each live controller, and the web
  interface says so on Scheduled runs and Pipelines when schedules or automatic restarts are off, instead of
  showing next-run times that never start.
- A project has its own `ALLOWED_AUTO_RESTARTS` (migration 0091, `project add|set --allowed-auto-restarts`, the
  Projects admin page): what may start its runs by itself, in the values `Orchestration.Allowed_auto_restarts`
  takes. The narrower of the controller's setting and the project's applies, so one Engine DB can run a DEV
  project on schedule and keep a PROD project to person-started runs.
- `account add --no-password` invites a user by email for SSO binding. A name longer than 128 characters is refused
  at registration, an SSO sign-in no longer overwrites a name an account may edit, and a project setting the controller
  cannot read stops that project's automatic starts and is logged once instead of failing the controller tick.
- A pipeline's recent runs (`GET /api/v1/pipelines`, `etl-craft status --json`) carry each run's `start_date` and
  `end_date`, and the Pipelines list draws them as a duration spark line. Durations are written the same way
  everywhere in the web interface, the session warning uses the chosen timezone, a pipeline address `?run=` takes a
  run's readable label as well as its integer, and a Maintenance card's action sits in its own footer.
- `Auth.Names_editable` (default `false`) lets each account edit its own first and last name in Personal settings
  and with `account settings --first-name --last-name`; otherwise the change is refused with the setting named.
  `whoami` reports `names_editable`.
- SSO sign-in reads a pending or slowed device-flow poll from the response body when the issuer answers 401 as well
  as 400, so Dex, which uses 401, no longer fails the sign-in while the person is still approving.
- An SSO ID token without a `nonce` claim is accepted, because the device flow has no nonce parameter and
  issuers such as Dex, Google and Keycloak do not echo one; a `nonce` that is present must still match. The security
  guide warns about the trade-off.
- Accounts have a first and last name (migration 0092, `account add --first-name --last-name`). SSO now asks
  the issuer for `email` and `profile` and refreshes an account's names, and its email when the issuer verified
  it, at each sign-in. `Auth.Oidc_bind_by_email` lets an account created with only an email take its provider
  subject at the first sign-in whose verified email matches it alone; the bind is audited.
- The Accounts page shows each account's email and name.
- `etl-craft whoami` and `GET /api/v1/whoami` report the account's first name, last name and email, and the
  account menu shows the name. Catalog coverage (documented, written, read, with rules, open gaps) is the Catalog
  tab of Home, and the automatic-start banner says "everything" or "nothing" instead of the raw setting.
- The web interface also gains a back arrow on every page, highlighted search matches with kind filters and
  paging, keyboard navigation in the catalog tree, a catalog Insights page (coverage, open gaps, most read tables),
  a status strip with its success count for each pipeline's recent runs, and filter boxes whose text is kept in the
  address.
- The web interface gains: a divider between a pipeline's task list and run matrix that resizes both together
  (the newest run always stays in view), row menus for agent actions, a "Go to" list in the top search,
  breadcrumbs and back buttons on task and attempt pages, a searchable log with a first-error jump, links from
  a table's header facts to the writing run, rule results, gaps and the writing and reading tasks, filters on
  the Accounts, Tokens, Groups, Access and Gaps tables, a table density setting (this browser), a file drop
  zone for uploads and a Capacity tab on Home.
- The web interface uses small corner radii (2 to 6 px), square solid status marks, narrower duration bars and edge-to-edge panes that meet at 1 px dividers instead of floating cards.

- The controller restarts a pipeline when its last run ended in a status `AUTO_RESTART_CONDITION` names,
  as a run with the new trigger kind `RESTART` and the key `restart:<previous run id>` (migration 0089
  widens the trigger-kind check on both Engine DBs; on SQLite it rebuilds the run log). A restart is made
  at least 15 seconds after the previous run ended, only when no run is active, the pipeline and its
  project are active and the pipeline is not paused; a cancelled run never restarts; two controllers
  cannot start two next runs. `Orchestration.Allowed_auto_restarts` suppresses the restarts and the
  schedule ticks its environment does not allow.

- A pipeline setting `AUTO_RESTART_CONDITION` (a `pipelines.csv` column and `CFG_PIPELINES` column;
  migration 0088): `SCHEDULE` (default), `NONE`, or `SUCCESS`, `SKIPPED` and `FAILURE` (or `ALWAYS` for
  all three) joined with `|`, for what may start the pipeline on its own. This release stores, validates,
  exports and keeps it in the pipeline history; refused values name the value and the allowed ones. The
  controller does not restart pipelines yet.
- `Orchestration.Allowed_auto_restarts` replaces `Orchestration.Allow_schedule`: the same values, set per
  environment, for what that environment's controller may start on its own (default everything;
  `NONE` is the old `Allow_schedule: false`). The old key is refused as unknown.

- Every pipeline run and task run has a readable label beside its integer id, set by the Engine DB
  when the run is created and never changed: `<pipeline>-<UTC start>-<run id>` for a run (for example
  `ORDERS-2026-11-07 02:27:37-4`) and `<pipeline>-<task>-<UTC start>-<task run id>` for a task run, to
  which an attempt adds `-<attempt number>`. Migration 0087 adds the `RUN_LABEL` and `TASK_RUN_LABEL`
  columns and labels existing runs. `status` prints `label=`, the run's JSON has `run_label`, and a
  task run's JSON has `task_run_label`; `run` prints `run label: ...` on standard error.

- `reconcile --attest-ended --reason REASON` recovers missing terminal process evidence only
  after expiry/fencing, tagged-query absence and original-agent-instance checks. Process
  attestations are recorded as ATTESTED with the operator, reason and verified checks;
  independently confirmed query endings remain VERIFIED. Attempt JSON and UI show evidence.
- Agent registration retains a pod/host instance identity and pins it to each claim. Kubernetes
  manifests supply the pod UID through the downward API.

- Python task `SECRETS` declares pipe-separated ENVIRONMENT/FILE provider names;
  `task.secret(name)` refuses undeclared/missing names. Fenced TLS claims deliver only
  declared task values, passed to children by pipe and masked before log persistence.
  Provider credentials remain on controller/API hosts.

- Seed data headers may omit declared non-key columns; the warehouse fills them with typed
  NULLs. Missing keys and undeclared headers are refused; empty-cell semantics are unchanged.

- FILE_VALIDATION `REQUIRE_UPLOADS=Y` refuses an upload-free run with a permanent, audited
  failure and upload remedy. Default N preserves empty-run skipping; validation requires
  STEWARDABLE_FLAG=Y when the setting is enabled.

- Managed SQL `$$rule_flags(task, TYPE[, TYPE])` scopes consume active, committed row-rule
  decisions for the exact pipeline run after a direct SUCCESS dependency, with explicit
  types and a 10,000-key hard cap. Keys use dialect-rendered typed literals; attempt logs
  record types and expanded counts.
- `ScriptTask.replace_landing(rows, item_key=None)` streams declared column types into
  bounded staging and atomically replaces only the task's or current fan-out item's batch,
  stamping ownership and run provenance while preserving other items.

- Release gate validates pinned demo evidence against the candidate wheel, complete check
  and scenario inventories, and UTC execution times; empty inventories block release.

- Publish exact-version headless and UI images to GHCR after tagged release validation.
  The deployment guide includes Compose, Kubernetes and systemd layouts.
- `etl-craft agent health` checks the local timestamp of the last successful API renewal
  without credentials or a listening port. Headless controllers serve `/health` and
  internal `/metrics` and return 404 for other paths.
- Standalone UI startup and readiness verify the installed package against the Engine DB
  migration ledger. Run project migrations from the project image before rolling the roles.

- Report post-reject merge duplicates in task and attempt counts, inspection, metrics and audit mirrors.

### Fixed

- Managed Trino SQL distinguishes an unreadable Iceberg catalog from a missing target and
  reports the catalog error with the affected table.
- SQL event waits record failed warehouse probes and expose the error in the run view.
  Three consecutive failures end the wait. Completed probes count as looks.
- Agent task timeouts name the task, the limit and its source, and report warehouse query
  cancellation evidence and the tagged session when applicable.
- Failed and cancelled runs release pending timestamp windows while retaining range evidence.
  A later run starts from the committed offset. Recovery refuses ranges already covered by a
  later commit and names its run and high mark.


- Lineage no longer prints `'' contains unsupported syntax` once for every unmanaged-script
  statement it cannot parse; such a statement is already reported as incomplete lineage.

- Lineage resolves the columns the engine adds to a table it writes (`ROW_ID`, `PIPELINE_RUN_ID`,
  the audit columns of the writing action) when a later SELECT names them, so reading `row_id`,
  `active_flag` or `update_date` from a managed table is no longer reported as a lineage gap.
  A column the project declares in `columns.csv` keeps its declared type. `SELECT *` still expands
  to the business columns only.
- Downloading a run log or the run's zip works for a pipeline outside the default project: both
  failed after the download started (the browser showed "problem loading page"), because the
  project was forgotten once the action returned.
- The browser interface's confirmation messages close themselves after eight seconds; the close
  button still dismisses one sooner.

- A command run against a server (`--api`) rebuilds a result field that is one of a fixed set of
  texts, such as the `operation` of each `config plan` change; it failed with "expected Literal".

- Agent ending reports preserve observed PID/birth and query-ending evidence for every terminal
  outcome. Both agent and local supervisors confirm server-side queries after ordinary exits,
  failures and timeouts; task status alone never creates evidence. Migration 0085 leaves old
  evidence unclassified and never backfills missing acknowledgements. Recover affected old
  attempts through reconcile, with explicit operator attestation when a deleted pod prevents
  verifying its process exit; no manual audit edits or watermark reset is needed. Verified
  terminal local exits remain reconcilable before lease expiry; unknown exits refuse with
  the attestation remedy instead of being treated as query evidence.

- Agent report and log operations resolve their project from the authenticated attempt before
  reading or publishing target contracts, registrations, checks, item state and offsets.
  Rehash considers only the selected project's merge tasks.
  Existing development Engine DBs may contain contracts attributed to the default project:
  inspect affected targets and run `etl-craft --project PROJECT rehash --target TARGET` in
  each intended project before resuming merges. Review the default project's contracts against
  its own warehouse; no migration silently moves or deletes audit records.

- Timestamp-window validation follows CTE lineage to physical source columns instead of
  treating CTE names as warehouse tables; coarse source timestamps remain refused.

- Snowflake publishes the atomic landing MERGE in autocommit mode so a lost task process
  cannot leave its publication transaction open.
- Managed SELECT guards honor warehouse string escaping when checking statement boundaries,
  including keys containing backslashes and semicolons on Snowflake and Databricks.

- Stop the singleton Kubernetes controller before replacing it, avoiding a rollout blocked
  by the active controller guard.

- Compile bytecode in role and project images so read-only agent health probes do not
  recompile imports on every invocation.

- Explicit Python slots may exceed the default memory estimate within CPU, total-slot and
  measured process-base bounds. Dedicated agents reserve their supervisor's base memory;
  startup and doctor show the explicit count and estimate. SIGKILL/OOM task endings record
  the agent, memory limit and slot setting, and fail permanently rather than retrying silently.

- Snowflake stewardship uploads use a set-based mutation check instead of an unsupported
  projected correlated subquery. SCD2 successor selection uses an anti-join that Snowflake
  supports. Lock-only writes keep their existing counts and one MERGE.
- Protection audit identities now use host-side domain-separated HMAC-SHA-256, preventing
  offline matching of erased subjects against warehouse MD5 fingerprints. Protection and erasure
  share `Privacy.Hmac_secret`. Missing or changed secrets are refused. Recreate development
  Engine DBs that applied earlier 0081/0082 migrations.
- Provenance retains erasure history after the last protected target row disappears and
  separates physical ROW_ID maintenance from business-key history. Doctor recognizes surviving
  SCD2 rows when erasure removes only an older identifier.
- Erasure resolves unquoted managed SQL targets using the warehouse identifier rules,
  including Snowflake. PostgreSQL setup preserves array types outside merge compare columns.
- Failed or refused edit, unlock and provenance requests omit private keys and values from
  request audits and mask private input in error messages.
- Registered private values no longer corrupt logging format specifiers; driver error
  parameters and private fingerprint text are suppressed without losing safe error causes.

- Trino target-lock handoff accepts its exact already-finished-query cancellation response,
  while still requiring a separate check that no tagged warehouse statements remain running.

- SCD1 updates/inserts and SCD2 closes/successor inserts now use one target MERGE on supported
  warehouse formats, including DuckDB over Iceberg. This removes the visible close-before-insert
  crash window on Iceberg and Delta; replay preserves unchanged versions and counts. PostgreSQL
  before 15 retains its same-transaction fallback.
- Snowflake lock cancellation omits completed query history while retaining running statements,
  avoiding a slow history scan when releasing a failed task's target lock.

- DuckDB over Iceberg loads lazy column metadata using the catalog's actual schema/table
  spelling, preserving quoted mixed-case tables during native identifier lookup.

- Large business-rule flag clears bind each key batch as one JSON value and use exact
  PostgreSQL active-key index probes even with fresh statistics and generic prepared plans.
  Batches retain the same size and atomic rollback.

### Security

- `opentelemetry-api` 1.45.2 (a FastAPI dependency of the `ui` extra) replaces 1.45.1, whose
  `traceparent` parsing took quadratic time on crafted headers (denial of service).
- The browser interface's page shell no longer puts the request's challenge cookie into the page
  unescaped (a code-scanning reflected-XSS finding): the cookie was already accepted only in its
  exact shape, and is now escaped as well. `oauthlib` 4.0.1 (a Databricks connector dependency) and
  `minimatch` 11.0.1 (a UI build tool) replace versions with published advisories.

- Admins can register, preview, list and lift standing personal-data erasures with `erase`
  (`--project`, `--table`, `--column`, `--value`, `--reason`, `--dry-run`, `--list`, `--lift`)
  and `/api/v1/projects/{project}/erasure`. The admin page previews coverage before confirmation.
  The `ERASURE` handler reapplies active entries using pinned column lineage, including renames,
  history and rejects; expressions and unmanaged targets are reported without deletion.
- Migration 0081 adds guarded `AUD_ERASURE_SUBJECTS` in SQLite and PostgreSQL. The only update
  is one lift; raw identifiers stay in that private register and bound warehouse parameters.
  Configure the shared privacy secret with a Secrets variable name. Rotation is refused. Restore
  the original secret for existing audit identities. Shared operation-scoped value masking
  protects logs, errors and result documents; this is the common core for later S7.C secret registration.

- Pending Engine migrations now refuse normal login and UI startup with applied/required
  migration identities. Only local `migrate` may verify an admin password against the original
  account columns for that upgrade; it issues no session and audits refused proofs.
- Browser sessions use host-only HTTP-only Secure SameSite cookies, CSRF checks, CSP, fixed
  Auth.Session_hours expiry and cross-tab sign-out. Local account lockout, admin unlock,
  mandatory replacement of temporary passwords, and last-admin protection share the CLI/API policy.

- Agent tokens are pool-bound; tasks receive only attempt-scoped credentials and an explicit
  environment allowlist. Service/agent tokens default to 365 days and list hourly last use.
- SSO refreshes retain the original Session_hours limit. Sign-in verification runs outside the
  account write lock. OIDC adds 120-second leeway and a ten-minute per-issuer discovery cache.
- Ngrok catalog publishing requires Allowed_ips. Each publisher refuses another project's
  generated catalog; browser sign-in moves to S7.A.7.
- Project migrations stay in their project. The Engine DB refuses a row of another project
  and any write to admin, audit or migration-ledger tables; each statement is read with sqlglot
  first, so DDL reaches only the project's own team tables and temporary tables. The first
  migration that changes a team table claims it in the new `AUD_TEAM_TABLES`; other projects
  may read it but not change it. `doctor` lists unowned team tables and fails on pending
  statements that would leave the project. Each file sees its project in the temporary view
  `ETL_CRAFT_PROJECT`.

  Upgrade: `DO` blocks, functions, triggers, `SET`/`PRAGMA` and `ALTER TABLE` on etl-craft's
  tables are now refused in new project migration files; applied files are untouched. Move
  extra columns on package tables into a team table keyed by code or id. Inserts into
  `CFG_PIPELINES` and `CFG_TABLES` must give `PROJECT_ID` (the old default was project 1), and
  lookups by code should filter on `ETL_CRAFT_PROJECT`, as the updated examples do.

### Changed

- Project-scoped Engine DB operations without a selected project raise
  `ProjectNotSelectedError` (exit 32) instead of implicitly using project 1. Commands keep
  their existing refusal (exit 2) when neither `--project` nor `Orchestration.Project` names one.
- `setup` requires `--project` or `Orchestration.Project` when the project has migration
  files (exit 32); it no longer applies them to the default project.
- `doctor` without a project checks erasure coverage, privacy history, refresh baselines and
  holiday lists for every active project, naming the project in each finding.
- `controller`, `ui` and `login` check only the package's Engine DB migrations before starting;
  project migrations are checked by `doctor --project` and applied by `migrate`.
- A pipeline's `AUTO_RESTART_CONDITION` is shown in words wherever its schedule is: the pipeline views
  (`restart_note`, with `auto_restart_condition`), the Pipelines list and a pipeline's page, and the catalog
  ("Restarts after a success or a skipped run"; "Not started automatically" for `NONE`).
- The run page is compact: one header with the run's string identifier (and a button to copy it), its facts on
  one line, and its key and logs in a single menu. A task's details (state, controls, why it waits, each
  attempt with its evidence and log) open in place under its row in the task list, not in a card below it.

- The project's Runs page and a pipeline's Runs tab share one layout: a strip of the latest runs' durations,
  a toolbar of filters, then the table. Each run shows its string identifier beside its number. A run opened
  from the project's list leads to its pipeline's runs with that run highlighted.

- The browser interface's navigation is regrouped: Overview (Home, Pipelines, Catalog), Operations (Runs,
  Scheduled runs, Held and paused, Uploads, Console, Maintenance; the section formerly called Project) and
  Platform (Projects, System health, Agents, Administration). Projects, the list of projects as cards, is a
  Platform page. Insights is no longer a page of its own: its panels are the project's Home, and the old
  address opens Home with its filters.

- Long tables in the browser interface scroll inside a bounded box with their header kept in view,
  and the runs list loads older runs as its end is scrolled into view instead of offering a
  "Load older runs" button.
- The browser interface stays in the project: Home and the logo open the project in use (the one
  in the address, else the last one opened, else the account's default project, else the only
  project), and System health, Agents and Administration keep it in the project menu and sidebar.
  The project list shows only when several projects are active and none is chosen. A disabled
  project is not offered, and opening its address says it is not available.

- Upload-bound APPEND_TABLE and OVERWRITE_TABLE allow unprotected staging targets without
  CREATED_BY/UPDATED_BY. Declared actors still receive per-upload account stamps; protected
  and SCD targets retain full audit requirements. Every upload-bound managed write requires
  UPLOAD_ID in both SELECT and target.
- Python landing replacement retains declared UPLOAD_ID and optional LOCKED without creating
  or stamping actor columns.
- Ingestion fan-out items may return own-key PARTITIONS offsets, retained provisionally with
  item success across retries. The task checkpoint commits only with successful attempt ending.
  Wrong keys/types, backwards positions and script overrides fail permanently.

- Keep the package Quick Start and installed-wheel tests on a small demo; the full
  Support Insights project now starts in its own public repository. The installed
  artifact and warehouse matrix is unchanged.
- Remove the obsolete 0.4 soak runner and instructions. S7.I supplies the replacement
  endurance runner for the S8 deployment.

- Stewardship uploads accept optional BOOLEAN `LOCKED`: FALSE releases the key's row and value
  locks while writing values; TRUE, NULL or absent locks as before. `UploadReader.rows(schema=...)`
  validates boolean file columns. Protection events retain server-verified `UPLOAD_ID`, and
  provenance reports upload attribution and derived unlock reasons. Managed merges reserve
  `LOCKED`: validate/refresh refuse a target business column with that name or a nonboolean
  staged control, naming the rename or CAST remedy.

- Stewardable merge targets with a business type lacking a canonical scalar hash are refused
  by validate, refresh and first protection activation, with the target/column/type and scalar
  cast remedy. Ordinary nested-column merges remain supported with an inactive NULL row
  fingerprint. Recovery adds one Engine DB lookup and no warehouse reads when no intent is
  pending; ordinary merges keep their warehouse statement budgets.

- SCD protection now keeps per-cell locks and writers in `ETL_PROTECTION`,
  `ETL_ROW_FINGERPRINT` and `ETL_PROTECTION_REQUEST_ID` on the target, with one target MERGE
  per mutation across supported warehouse formats and the transactional PostgreSQL-before-15
  fallback.
  Migration 0082 adds guarded hash-only `AUD_PROTECTION_EVENTS`; recovery resolves pending
  mutations before writes, at controller startup and on provenance reads. Doctor reports
  externally deleted locked keys. Old side-table targets require backup, recreation and
  re-application of locks. The internal agent-report protocol adds bounded, fenced
  `PROTECTION_READ` and `PROTECTION_EVENT`; no setting, CLI flag or route is added.
  Merge-shaped seeds initialize their row fingerprints before stewardship handover.
  `UPLOAD_ID` remains file provenance, retained rather than editable in human-value operations;
  adding that nullable provenance column does not invalidate a protected business contract.
  Unresolved intents pin creator history until recovery; finalized event identifiers survive
  ordinary attempt-history expiry without blocking configured retention.

- Stewardship uploads now commit their file and queue receipt atomically and recover orphan
  files after crashes. Immutable `AUD_UPLOADS.STORED_NAME` appears beside the original name
  in `uploads` text/JSON, the API and the Uploads page. Pending files use
  `uploads/<PIPELINE_CODE>/`; ended runs move theirs to `processed_uploads/<PIPELINE_CODE>/`
  and discard ended attempts' private input caches.
- `Uploads.Archive_to` supports `file://` and explicit S5.F S3 Store/Profile destinations.
  Existing `Retention.Run_history_days` archives ended files after verifying size and SHA-256;
  reruns restore verified bytes through the shared local/agent reader. Archive location and
  decision time remain in guarded `AUD_UPLOADS`; migration 0079 is corrected before release.

- S7.A slice 1 adds the Jinja browser shell at `/ui`, profile, settings, About and authenticated
  project catalog, with shaded light/dark themes and a shared data-flow mark. `publish-docs`
  remains the interim one-project server.
- New reads: `project-health --json`, `about --json`, and `catalog page --path PATH
  [--output PATH]`, also exposed through the API. Health counts respect pipeline grants and use
  a rolling last 24 h window for failures and SLA misses. Catalog reads stream existing output
  only to whole-project viewers and refuse encoded paths, traversal and symlinks.
- `account unlock`, `account change-password` and `account settings` share their actions with
  the browser. Auth.Lockout_after defaults to 5 (0 disables); Auth.Admin_contact and optional
  Auth.Signin_notice configure the sign-in page. Migration 0075 adds CFG_ACCOUNTS.FAILED_SIGNINS,
  LOCKED_DATE, MUST_CHANGE_PASSWORD and validated UI_SETTINGS on both Engine DBs; run migrate.

- `etl-craft rename --project P --pipeline OLD [--task OLD] --to NEW` and its API action retain
  execution identity, offsets, consumed events and direct grants. Project CAN_MANAGE is required;
  STRICT projects require a reason. Active runs and pending timestamp windows refuse renames;
  reference updates and passing refreshes commit together. Stale config inserts using renamed-away
  codes are refused using typed history. Matching retire/insert task plans name the rename command.
- Recorded attempt logs remain readable and retainable after renames without moving files or
  rewriting LOG_PATH. Paths are checked by project/run/attempt shape and resolved containment.
  Metric series and catalog page paths use the new codes; rebuild docs and update team SQL,
  team-owned tables, repository CSV files and monitoring references.
- Engine DB migration 0072 defers the direct pipeline-grant code foreign key until transaction
  commit, retaining grant identities and typed history during pipeline renames. Partial rename-history
  indexes support stale-code checks and retention without scanning ordinary metadata history.

- **Breaking / upgrade:** managed task writes stamp `UPDATE_DATE` with the attempt's recorded
  Engine DB start, shared by every row it writes. Existing rows keep their stamps. Managed
  writes into `UPDATE_DATE` columns coarser than microseconds now fail before writing: apply
  a project migration to widen to `TIMESTAMP(6)` or the warehouse equivalent. etl-craft never
  widens existing columns automatically. Agents receive the recorded start through START
  and must run the controller's package version.
- SQL TIMESTAMP watermarks can use `$$watermark_max` for frozen half-open windows, optionally
  fenced by `WATERMARK_SOURCE_PIPELINES`. Empty windows advance to the admitted high; retries
  retain the exact bounds. The existing offset tracker gains nullable pending run/high fields;
  scalar and partition offsets keep their values. All resets share ownership, attribution and
  audit checks; cancellation releases a pending window only after writers are confirmed ended.

- **Breaking:** Python tasks require `SCRIPT_KIND=INGESTION` or `UTILITY`. Utility scripts
  receive no offset and may omit row counts; unmeasured counts remain NULL. Upgrade assigns
  `INGESTION` to existing tasks and preserves scalar and partitioned offsets. Existing pinned
  runs retain ingestion semantics; new configuration must declare the kind explicitly.
- **Breaking:** `SQL_SCRIPT` and utility Python default to `RETRY_ON=NONE`. Repeating side
  effects after disconnects is unsafe; an explicit task parameter overrides the default.
  Ingestion and managed SQL keep their existing default. `explain` shows the policy and source.

- Pull-request CI separates complete-suite execution from Python/platform compatibility checks,
  verifies ownership against the unfiltered test collection, and retains the full release matrix.

- Standing task pauses optionally supply SUCCESS, FAILED or SKIPPED without running the task.
  Explicit replacement and optional offset-aware expiry preserve version history. Earlier
  admissions never inherit a later outcome; task resume releases holds without creating runs.
- **Breaking / upgrade:** scheduled pipeline resume now requires `--then run-now|catch-up|wait`
  in scripts and API calls. Interactive CLI users are prompted. Unscheduled pipelines and task
  resumes refuse `--then`. Update scheduled resume automation before upgrading.
- Pipeline refresh records validation findings and immutable metadata/bundles. New runs use the
  last passing version; pipelines with no passing version cannot start. Config apply refreshes
  committed changes, and PostgreSQL direct edits trigger controller refreshes. Unchanged refreshes
  report their preceding result; changed refreshes name tables, tasks and files.
- `BLOCK_ON_REPARSE_ERROR` in pipelines.csv defaults to N; Y blocks new runs after a failed refresh.
  SQLite defaults unset Artifacts.Store to `.etl-craft/artifacts` in the project directory.
- DuckDB is explicitly bounded to `>=1.5.5,<2`; duckdb-engine's cap does not bound DuckDB itself.
  No new library ships. Local tests support parallel workers and affected-test selection.

- Projects now have admin-managed environment type/name and STRICT/RELAXED governance. Existing
  projects upgrade as CUSTOM/STRICT; PROD requires STRICT. RELAXED permits empty intervention
  reasons and PostgreSQL direct config changes with SQL attribution and typed history. SQLite
  direct edits remain unsupported. Startup/doctor check missing guards; setup restores them.
- Admin project reads and doctor note shared warehouse connections without blocking them.

- Unattended setup requires explicit first-admin input through --admin-name and --password-stdin;
  interactive setup retries invalid password lengths up to three times.
- Catalog success rates count first endings, list repaired runs separately and hide stale errors
  beside successful statuses. Core/extra dependencies have upper compatibility bounds.

### Upgrade notes

- Scheduled resume automation must pass `--then run-now|catch-up|wait`. Task resume creates
  no runs and refuses this flag.
- Managed SQL task SELECTs must now parse with sqlglot in the project's warehouse dialect.
  Validate and refresh fail with the file, line, column, dialect and parser message. Fix the
  SQL or move unsupported vendor syntax to SQL_SCRIPT. Upgrade refresh lists failures and
  completes; last-good admitted execution is unchanged.

- PostgreSQL deployments without Artifacts.Store must configure a durable shared store before
  setup. Migration 0067 seeds refresh baselines from successful runs with snapshots and bundles;
  setup/controller refresh remaining pipelines automatically. Doctor lists failures without a
  baseline. SQLite backups must include `.etl-craft/artifacts` beside the database file.

- Migration 0065 binds existing agent tokens to their last recorded registration's pool and
  revokes agent tokens that never registered. Issue replacements with --role agent --pool P.
  AUD_AGENTS keeps the latest registration per token; earlier pool names remain in registration
  request audit history. Review those prior registrations when rotating tokens used across pools.
  Existing service/agent expiry dates are unchanged; token list shows never for unset expiry.
  Regenerate catalogs before publishing so their project identity is recorded in the site marker.


- Breaking: project grants now gate CLI/API metadata access. Missing and hidden projects or
  pipelines share a not-found response. Open pipelines inherit project permission; restricted
  pipelines retain their matching-grant rules. Project CAN_MANAGE covers restricted pipelines,
  delegates within the project and authorizes deploys. Migration 0064 preserves existing access
  with viewer/operator project grants; newly added projects start without grants.
- Breaking: project-owned commands require `--project` or `Orchestration.Project`; conflicting
  selections fail, and no implicit `default` remains. Config plan/apply accept `--project-dir`.
- Config plan/apply report grants that start or stop matching pipeline tag edits, plus
  open/restricted switches, in text and JSON; ungranted tag edits report no access change.
- New local logs use `Log_dir/project-<id>/<PIPELINE>/run-<id>/...`; recorded legacy paths stay
  readable. Revoked project access prevents later local and agent task starts. Public metrics
  aggregate across projects instead of exposing project labels.

- Breaking: config files are optional change helpers. Missing rows or files no longer retire
  metadata; submit `ACTIVE_FLAG=N` explicitly. Updates preserve omitted header fields, while
  inserts use defaults. Unknown config CSV filenames are refused with a suggested known name.
  References can use active metadata already in the Engine DB; export still writes full state.


### Changed

- Project and pool administration now uses admin-only `project add|set|list|disable` and
  `pool add|set|list|disable`, with a required reason. Configuration plan/apply/export no
  longer reads or writes the three admin CSV files. Create the project before config apply.
- Pipeline permission commands/API support group, account and deployment-role principals with
  `CAN_VIEW`, `CAN_RUN` and `CAN_MANAGE`. The upgrade converts existing viewer/operator grants
  and history to CAN_VIEW/CAN_RUN. CAN_MANAGE holders may delegate on their pipeline or tag;
  bulk access files remain admin-only, transactional and available with a dry-run diff.

- Document coordinated Engine DB/store backups, PostgreSQL restore and the drain/stop/migrate/
  restart upgrade procedure; rolling upgrades remain unsupported. Registration, claim and renewal
  retain their existing agent/API version refusal.
- Add `etl_craft_controller_tick_duration_seconds` to the existing metrics registry, excluding
  idle waits. Manual `benchmarks/` tooling generates ordinary projects and evaluates release
  load budgets; the 24-hour reference validation is deferred until after the S8 demo passes.

- Add unsigned Prometheus 0.0.4 `GET /metrics` to both controller listeners, with current
  run/attempt/queue/gate and per-agent pressure gauges, committed process event counters,
  and admission, dispatch and catalog-labelled Engine DB statement histograms. Followers
  omit cluster gauges. Scrapes share the bounded probe allowance without audit writes;
  migration 0062 adds current-state indexes. See the metrics guide and starter alert rules.
- The Support Insights demo end alert waits for its parallel business-rule check before
  classifying the outcome, including when the ANY summary finishes first.

- Cloning runs on the controller's own schedule (`Cloning.Every_minutes`, default 15),
  outside pipeline finalization. Concurrent requests coalesce; `Cloning.Lock_wait_seconds`
  (default 60) bounds lock waits and records skipped cycles. Manual `clone` stays available.
- Audit mirrors copy changed keys incrementally after one full baseline following upgrade.
  Mutable audit rows gain `UPDATED_AT`, and transactional clone checkpoints/pending keys keep
  late commits and crash retries safe. Actual retention purges propagate exact deletions;
  retained active history stays mirrored. Config mirrors still refresh in full, and managed
  Engine DB cloning remains refused. Run `migrate` before starting the upgraded controller.

- `migrate --project-config PATH` is repeatable for other projects sharing the selected Engine
  DB (`MigrateInput.project_configs` in the shared operation). Rule conversion requires each
  project's own Warehouse dialect before any pending upgrade writes; missing, duplicate,
  unreadable or foreign-Engine configs fail with a remedy. Config paths are on the executing
  host; migration retains its existing host-only placement.

- Business rules now use complete read-only SELECTs returning their configured key column.
  `$$rows_in_scope` supplies the current run's active rows; returned keys are intersected with
  that scope, duplicate keys are deduplicated and NULL keys fail with a diagnostic. The upgrade
  converts stored correlated fragments with an EXISTS wrapper and retains recorded results;
  export configuration again after upgrading. `validate` shows the conversion for old fragments
  and warns without the scope token. Wildcard output is verified with a zero-row warehouse
  probe, including during config apply. Rule values/logs report returned, flagged, cleared and
  dropped counts.
- Normal business-rule checks use one query per rule. Corrected out-of-run and deleted-row
  flags await an explicit `run --force` check. Same-rule checks serialize through the existing
  lock service; an active-flag unique index retains inactive history and refuses legacy
  duplicates before upgrading. Teams continue to own BR pipelines and schedules.

- Store complete agent attempt logs outside the Engine DB through `Logs.Store` (`file://`
  or profiled `s3://`) and `Logs.Profile`. Local attempts retain their existing `Log_dir` files.
  `Logs.Tail_bytes` defaults to 8192 output bytes plus reported values; legacy `TASK_LOG` text
  is preserved unchanged. The existing log API serves bounded byte-offset streams from live
  chunks or acknowledged files, distinguishes pending, retained removal and inaccessible logs,
  and never substitutes chunks for a missing acknowledged file. Upload failures are audited
  separately from committed attempt outcomes and retried from durable chunks by the controller.
  Retention removes full files and chunk rows together. Migration 0059 permits only a terminal
  attempt's one-time `LOG_PATH` acknowledgment, keeping its outcome immutable.

- Add nullable per-target `REJECT_RETENTION_DAYS`, `SNAPSHOT_RETENTION_DAYS` and
  `ORPHAN_RETENTION_DAYS` to `tables.csv` and the Engine contract (migration 0058).
  Purge expires project-owned rejects by ingestion time under target/ledger locks; Trino
  Iceberg supports snapshot/orphan maintenance with provider safety floors retained. Dry runs
  report plans, unsupported policies fail before cleanup, and admitted counts are distinguished
  from acknowledged warehouse commits. Setup/doctor show applicable recommendations and gaps.
  Current metadata, active business-rule findings, immutable archives and business rows remain.

- Add `purge --archive-to <schema>` through the existing administrator operation and API.
  Durable snapshots, full-value verification and source revalidation make interrupted archives
  restartable without duplicate content or premature deletion. Archives evolve added columns
  and retain schema versions and Engine DB identities; incompatible destinations fail with
  `ArchiveError` (exit 30). Migration 0057 adds deployment identity and pending archive state.

- Add administrator-only, project-scoped `purge` and its API with a read-only `--dry-run`
  snapshot, explicit `Retention` lifetimes and optional daily controller maintenance. Batches
  preserve live work and retained references; attempt logs expire with durable removal evidence
  and restartable canonical-file cleanup. Existing configuration keeps history forever. Setup
  shows recommended periods without editing team-owned YAML; doctor reports unset PostgreSQL
  retention. Engine DB migration 0056 adds cleanup state, removal evidence and retention indexes.
  Warehouse auxiliary-data retention remains a later S6.A slice.

- Queue execution now treats handles belonging to another provider as unknown and refuses to
  cancel their attempts. Shared local/queue contract tests cover submission, ownership loss,
  retries, fencing, cancellation and admission limits; the demo includes ten project namespaces
  sharing one Engine DB. Managed-cloud acceptance allows WAN setup deadlines while local
  command limits remain unchanged.

- PostgreSQL processes reserve deployment-wide Engine DB capacity before startup and fail above
  80% of `max_connections`. `Orchestration.Db_pool_size` defaults to 10 with no overflow;
  API-only agents contribute zero connections and local task children use `NullPool`. Doctor
  reports registered pools, dedicated sessions and local task allowances. Migration 0055 adds
  actor-stamped process reservation history; ownership and notification sessions share the
  process engine and may use the existing direct `Listen_jdbc_url` address. Synchronous HTTP
  tasks share the UI process's reserved child allowance. Engine DB sessions use a process
  `application_name` tag so orphaned children retain their connection reservation. Fresh setup
  checks the proposed budget before creating the reservation table.

### Added

- `etl-craft seed apply [--project P]` and `POST /api/v1/projects/{project}/seeds` apply
  declared, typed reference files from the pinned bundle, using managed replacement and target
  locking without pipeline runs. Successful accepted-upload runs permanently hand their pinned
  targets to stewardship; seed apply reports `LOCKED` without changing them. Migration 0080
  adds append-only, actor-stamped `AUD_SEED_LOADS`, including checked, masked failure messages.
  The Support Insights demo supplies five reference seeds and optional stewardship examples.

- The browser catalog page has **Validate metadata**, **Rebuild catalog**, **Refresh lineage**
  and (admins) **Record catalog versions**, and before the first build it says so instead of
  failing. The Pipelines list has **Refresh all** for developers. A task page shows the task's
  definition, and an SCD merge task's page has a **Data** panel: look up a business key's value
  provenance and locks, and (admins) edit values or unlock them. `etl-craft task
  --pipeline-code P --task-code T` and `GET /api/v1/projects/{project}/task` read a task's
  handler, parameters and merge columns. Every action people can request now has a browser
  place or is listed with the reason it stays in the CLI.

- **Held and paused** page: holds still in force on queued and running runs (with Release),
  paused pipelines, and paused tasks with their standing outcome and end (with Resume task).
  `etl-craft holds` and `GET /api/v1/projects/{project}/holds` list the holds. A pipeline's Runs
  and Matrix tabs filter runs by pool, agent id and failure class; `etl-craft history --all`
  takes `--pool`, `--agent` and `--failure-class`, and the API `pool`, `agent` and
  `failure_class`. A failure class matches failed, timed-out or lost attempts only.

- Browser task page (from a pipeline's Tasks tab or search): the task's last runs with rows in,
  inserted, updated, deleted and rejected, duration and rows per second, and its stored offset
  or watermark with a Reset for operators (the same request as `mark --offset|--watermark`).
  `etl-craft offset --pipeline-code P --task-code T` and `GET /api/v1/projects/{project}/offset`
  read the stored position. The **Uploads** page lists the pipelines you may upload to, uploads
  one file and shows each file's state, run and reason. The sidebar groups its links under
  Platform, the selected project and You.

- Stewardship upload service, `etl-craft upload` and `etl-craft uploads`, multipart upload,
  history and eligible-pipeline API reads, durable batching and per-file `AUD_UPLOADS` feedback.
- Pipeline `STEWARDABLE_FLAG` (default N) lists a pipeline for uploads; it otherwise runs like
  any pipeline. `CAN_UPLOAD` permission. The `FILE_VALIDATION` handler runs the team's script on
  each file with streaming pipe-delimited CSV/TXT and XLSX readers; it reports accepted files as
  its target count, so `HAS_DATA` dependents skip a run with no files. `validate` refuses a
  `SUCCESS` dependency on it and an upload pipeline without exactly one.
- `Uploads.Max_file_mb` (`uploads.max_file_mb`, default 50) and the optional `excel` extra
  (`openpyxl>=3.1.5,<4`). Upload bytes and workbook expansion are bounded before scripts run.
- Per-row upload attribution through managed SQL actions, and later-upload-wins merge ordering.
- Attempt-token-only `GET /api/v1/agent/uploads/{upload_id}/content` for API-only agents,
  with live-lease/run admission and SHA-256 verification shared with local execution.

- Operations pages: **System health** (live controllers and their last heartbeat, a
  controller-version mismatch warning, the Engine DB schema version, agents and pool capacity
  where the deployment uses them, and each project's last 24 hours), **Agents** (with Drain,
  Resume and Stop for operators), a project's **Scheduled runs** (what runs next, in order, and
  scheduled pipelines that are paused or have no next run, with the reason) and an admin
  **Maintenance** page that previews purge, rehash and target upgrades before running them, and
  clones Engine DB tables. `about --json` and `GET /api/v1/about` give each live controller's
  `heartbeat_at`.
- **Administration** page for admins (`/ui/admin`): tabs for accounts, groups, tokens, pipeline
  access, projects, pools and announcements list the existing admin reads and post the same API
  requests as the CLI. Accounts show locked state, failed sign-ins and last sign-in, with
  Unlock; a new token's value is shown once. `account list` (and its JSON and API output) gains
  `failed_signins`, `locked_at` and `last_signin_at`.
- Announcements: `etl-craft announce add --message TEXT [--level INFO|WARNING|CRITICAL]
  [--starts-at T] [--ends-at T] --reason R`, `announce list [--all]` and `announce end
  --announcement-id N --reason R` (admin to post or end, anyone signed in to read) show a banner
  on every browser page inside its window. Migration 0078 adds the audit table
  `AUD_ANNOUNCEMENTS`; run `etl-craft migrate`.

- Browser pages read more easily: each scope's actions sit in one bar, with the reasons
  unavailable ones are disabled folded into one line; page actions sit on the title row; the main
  action is highlighted and Stop, Abort and Mark as are marked as destructive; dates, statuses
  and schedules no longer wrap inside table cells; long run keys are shortened with the full key on
  hover. Run states use one palette in the pages and the catalog: green succeeded, red
  failed, blue running, grey queued or waiting (outlined), slate skipped, cancelled or paused;
  amber is kept for retries and warnings. Recent-run squares carry their status symbol, so no
  state is told by colour alone.

- Browser run and task actions: a task's panel offers Rerun task, Rerun from here, Run task
  only, Mark as, Pause task (with a standing outcome and end time) and Resume task; fan-out tasks
  have an Items page with per-item Rerun, Cancel and Mark as and Rerun failed items; active runs
  have Reconcile and pipelines have Refresh. Each confirms its scope and effect and posts the
  CLI's API request.

- The browser **Console** runs `etl-craft` command lines as the signed-in person with the CLI's
  own parser and output, listing the commands their role and grants allow, with Tab completion,
  recall and help; host, config-file, sign-in, server-file and password commands are refused
  with the reason. `etl-craft audit --mine` (and `mine=true` on the API) lists only the
  caller's own requests.

- Schema checks: `project add|set --schema-check-schedule CRON|none` has the controller compare
  the project's declared tables with the warehouse on a schedule, and
  `--schema-check-on-demand Y|N` allows or refuses `generate-docs --with-warehouse` and the
  Insights page's **Check now**. Insights shows the newest stored check and its time, the
  schedule, and whether on-demand checks are allowed. Migration 0077 adds
  `CFG_PROJECTS.SCHEMA_CHECK_SCHEDULE` and `SCHEMA_CHECK_ON_DEMAND` (default `Y`); run
  `etl-craft migrate`.

- Pipeline Insights: `etl-craft insights [--from DAY] [--to DAY] [--pipeline-code CODE] [--tag
  TAG]`, `GET /api/v1/projects/{project}/insights`, the **Insights** page and a catalog
  **Insights** tab share one calculation over a bounded window of UTC days: runs and success
  rate, duration and SLA, retries and failures, wait versus execution time and throughput, rows
  by task, data quality rules with observed values, schema and lineage check states, and the
  latest runs. Unreported counts are "not measured", never 0.

- Run zips: `etl-craft logs --pipeline-code CODE [--run-id | --run-key] --zip PATH`,
  `GET /api/v1/projects/{project}/run-zip` and the run page's **Download run zip** stream one zip
  with the run log, each attempt's log by task, the status, history and explain documents, and a
  manifest that lists every file's size or why an attempt log could not be read.

- The pipeline run log: `etl-craft logs --pipeline-code CODE [--run-id ID | --run-key KEY]`,
  `GET /api/v1/projects/{project}/run-log` and the run page's **Run log** view print one line per
  audited event of a run (start, each attempt's queue, retry due time, admission, start, end or
  loss, waits and gate decisions, controls, interventions, SLA and the end with task counts), in
  time order with a stable message code. It is rendered from the audit tables.
  `logs --attempt-id` is unchanged; giving neither or both selectors is refused.
- Migration 0076 adds `AUD_PIPELINES_RUN_LOG.SLA_BREACHED_AT`, set when a running run is
  marked BREACHED or ends past its SLA; earlier runs keep NULL. Run `etl-craft migrate`.

- Browser attempt pages: an attempt's status, owner, host, exit code, times, rows and error,
  with its log tail followed live while the attempt runs and a download of the whole log, read
  through the existing attempt log route.

- `etl-craft search TEXT [--limit N]` and `GET /api/v1/projects/{project}/search?q=…` find
  visible pipelines and tasks by any part of their code or name, runs by exact run id or run
  key, and (with whole-project view) tables. The browser adds a search box (`/` or Ctrl+K), a
  results page, and recently viewed pipelines and runs kept in that browser. Monitor pages update
  live through server-sent events: content refreshes when the shown reads change, a notice
  offers the refresh while a dialog is open, and a lost connection says it is reconnecting.

- `pipelines` and `pipeline` JSON (CLI and API) add `next_run` (the controller's next running
  tick, business calendars applied), `schedule_problem` (why a scheduled, unpaused pipeline has
  none) and `recent_runs` (the five newest runs with status and SLA result). Browser pages add a
  run matrix, an attempt timeline, run now, bulk pause and resume, and CSV export of lists.

- Browser Workflow Monitor pages: a pipeline list with a tag navigator, a pipeline page with
  run-duration bars, paged runs, tasks and details, and a run page with a status graph, a task
  panel and capability-driven controls (hold, release, stop, abort, recover, restart, run paused,
  pause and resume) that confirm the exact scope before posting the same `/api/v1` control as
  the CLI.

- Business calendars: `calendars.csv` (`CALENDAR_CODE`, `CALENDAR_NAME`, `WEEKEND_DAYS`) and
  `calendar_holidays.csv` hold a project's calendars; `pipelines.csv` gains `CALENDAR_CODE` and
  `NON_BUSINESS_DAY` (`SKIP`, the default, or `NEXT_BUSINESS_DAY`). A tick on a closed day is
  recorded `SKIPPED` naming the calendar and date, or moves to the next business day.
  `RUN_SCHEDULE` accepts `3BD` and `LBD` (Nth and last business day of the month) in its
  day-of-month field. Catch-up, resume and `--backfill` follow the calendar. `validate` fails an
  unknown or inactive calendar, a schedule with no run in the next year and a holiday list ending
  within 30 days; `doctor` warns at 60 days. Engine DB migration 0074 adds `CFG_CALENDARS`,
  `CFG_CALENDAR_HOLIDAYS`, their histories and the two pipeline columns; existing pipelines get
  no calendar, so their schedules are unchanged.

- `ALLOW_EMPTY` task parameter for `CREATE_TABLE` and `OVERWRITE_TABLE`. With `false`, a SELECT
  that returns no rows fails the task before the target changes, naming the task, the target
  and the remedy. Absent or `true` keeps today's behaviour: the target is replaced with no rows.

- Table-level business rules: optional `BUSINESS_RULE_LEVEL=TABLE` records one exact `Y`/`N`
  result and optional `OBSERVED`/`DETAIL` text per run, without per-row flags. `REJECT` fails
  the task; `REPORT` continues. Status, explain, run/history reads and catalog table pages
  show the evidence. Text fields are limited to 4,096 characters and are never truncated.
  Upgrade keeps existing rules as `ROW` and preserves their earlier run-log values. Partial
  config files keep an omitted stored level; new rules default to `ROW`.

- Managed Snowflake Postgres and Databricks Lakebase Engine DB profiles mint a fresh database
  token per connection through existing OAuth and PostgreSQL pooling. Set `Managed_provider`
  and the provider's `Account`/`Instance` or `Workspace_url`/`Endpoint` fields. Managed profiles
  require TLS and refuse enabled cloning. Ordinary PostgreSQL/SQLite profiles remain unchanged;
  no core dependency is added. OAuth credential requests refuse redirects.

- Projects share one Engine DB while retaining separate pipeline codes, warehouses,
  target contracts, lineage history, grants, migration ledgers and docs publications.
  Select `--project CODE` or `Orchestration.Project` (default `default`); project API
  routes use `/api/v1/projects/{project}/...`. `projects.csv` holds one selected project;
  dependency files may name `DEPENDS_ON_PROJECT_CODE`. Project limits and default pools
  apply across its pipelines; `pause --project CODE --reason TEXT` pauses them all.
  Bundle connections require admin approval on first publication or any definition change;
  developers can republish the exact approved connection definitions. Apply migration
  `0054_engine_projects.sql`; existing metadata belongs to `default`.
  Directory selection for `bundle publish` and `agent` is now `--project-dir`.


- Pinned project bundles: `etl-craft bundle publish` works locally and through `--api`,
  backed by `Artifacts.Store` and named `Object_stores` profiles. Runs retain their bundle,
  metadata version and admitted execution snapshot across edits, retries and restarts.
  Agents download verified files through the API; `doctor --agent` checks static imports.
  Warehouse, Email and Cloning definitions are pinned after admin approval; Engine DB,
  authentication and artifact-store credentials remain host-local. Bundle parsing errors
  withhold resolved host values.
  Apply `0053_project_bundles.sql`; start a new run instead of reopening a completed
  pre-bundle run.

- Python `task.fan_out` runs bounded work items inside one task, retaining committed successes
  across retries, timeouts and lost attempts. `etl-craft items list|mark|cancel` and the
  matching API expose and control them with actor/reason audit; `run --rerun` selects
  `--item-key` or `--all-failed` for item reruns. Running-item cancellation
  remains pending until its function returns. Apply `0052_task_items.sql` before using it.

- Named execution pools (`pools.csv`, task `POOL`), pipeline `MAX_PARALLEL_TASKS` / `PRIORITY`,
  `Warehouse.Max_warehouse_queries`, and atomic `CPU_REQUEST` / `MEMORY_REQUEST_MB`
  reservations on individual agents, with the same measured rule locally. Agents accept
  `--cpu`, `--memory-mb` and `--declared-capacity`; status, doctor and agents show advertised,
  reserved and free resources. Apply `0051_resource_placement.sql`.

- Scoped stop and abort cancel SQL, Python and event-probe queries by their existing warehouse
  holder tags, with process and query acknowledgements kept separate. Agents wake through
  notifications; unconfirmed cancellations remain pending with their reason. Databricks gains
  tagged query cancellation through Query History and Statement Execution APIs; the optional
  Databricks extra requires SQL connector 4.5.0 or newer for session query tags.

- `Offset.partitions({...})` returns a `PARTITIONS` offset for streams: partition keys mapped to
  the next position to read, stored as sorted JSON. An attempt fails, storing nothing, when a
  partition moves backwards or a stored partition is missing; new partitions are logged.
  `etl-craft mark --task-code T --offset VALUE --reason ...` resets a Python task's offset (a
  JSON object sets, adds or, with `null`, removes partitions) and is audited. New guide:
  "Reading from streams". Apply `0050_partition_offsets.sql` before using the type.
- Keyed warehouse event waits consume each `EVENT_KEY_COLUMN` once per task in
  `AUD_EVENT_KEYS`, atomically with success. Downstream SQL uses `$$event_keys`; Python
  receives `task.event_keys` and `task.event_rows`, including on retry and recovery.
  `EVENT_MAX_ROWS` bounds SQL probes (default 10000); invalid keys and unconditional
  aggregates fail validation. Apply `0049_event_keys.sql` before using keyed waits.

- PostgreSQL queue execution for `Deployment.Profile: CONTROLLER_AGENTS`, with API-only
  agents, 30-second claims, measured capacity, leases, fenced reports and shared log chunks.
  `etl-craft agent` runs from its own `--project` copy; `agents` lists capacity and
  `agent drain|resume|stop --agent-id` records durable controls. Agent tokens cannot invoke
  people's actions. Apply `0048_agent_queue.sql` before starting the roles.
- Optional PostgreSQL `Engine.<profile>.Listen_jdbc_url` reuses profile authentication for
  direct or session-pooled notifications. UI/controller startup and doctor verify delivery.

- `HANDLER=SQL_SCRIPT` executes `SCRIPT_FILE` under `sql_scripts/` in order, with bound run
  context and `INPUT_PARAMS`. Each statement is audited in the attempt log. Native autocommit
  preserves earlier statements on failure; files may use explicit transactions where supported.
  These tasks bypass managed hashes, target locks and ROW_ID; `validate` warns about managed
  target overlap, and lineage/catalog label their inferred effects unmanaged. Apply migration
  `0047_sql_script.sql` before using the handler. Prefer `RETRY_ON=NONE` for scripts.

### Fixed

- Attempt logs suppress INFO request URLs from both generations of httpx/httpcore and the
  other supported HTTP libraries, including scripts that configure INFO logging.

- Waiting agent claims recheck token revocation, expiry and account activity before admitting
  queued work, including credentials changed while the long poll waits.
- Warehouse session labels distinguish deployments that reuse attempt numbers. Where warehouse
  fencing is supported, failed work confirms its statements stopped before unlocking, retaining
  the lock when confirmation fails.
  Agents check their own warehouse's fencing capability before registration, and claims clear
  obsolete queue-wait reasons.

- Upgrading a SQLite Engine DB from 0.3.0 keeps each attempt's RETRYABLE value.
- SQLite upgrades retain each pipeline run's configuration fingerprint. Development Engine DBs
  that applied the earlier unreleased 0035 or 0044 migration must be recreated; `migrate`
  refuses changed applied files. No released installation has applied those migrations.
- Audit arguments mask secret-named keys inside nested lists and mappings, and credentials in
  connection URLs. Text and JSON logging use the same masking for messages, arguments,
  context, extra fields and exceptions; audit CLI JSON and API responses retain that redaction.

### Changed

- Move `Orchestration.Max_parallel_tasks` to `MAX_PARALLEL_TASKS` in `config/pipelines.csv`
  for each pipeline that needs its value, then remove the YAML key. Config loading, validate,
  doctor and upgrade refuse the old key with its file, value and remedy. Migrations cannot
  recover this YAML-only value; upgraded pipelines start at the existing default of 8.

- Versioned documentation renders each version once in strict mode, retaining its content
  checks while avoiding duplicate rendering during publication.

- Fewer warehouse and Engine DB round trips. Tasks reuse their warehouse engine across
  steps, including repeated `task.warehouse()` calls, keeping single-writer reservations and
  attempt tags. Managed SQL actions read each table's shape once until their own DDL, fold
  row and key counts into one statement, merge with one `MERGE` where the warehouse has it,
  compute `HASH_KEY` while staging, and drop no temporary tables. Target and single-writer
  locks are taken and released together. On Snowflake an action's relation checks are one
  metadata scan. A running pipeline re-reads its run from the Engine DB at most once a second,
  instead of on every scheduler tick, while acting at once on an attempt that ends. A new
  Snowflake or Databricks target is published by renaming its candidate. No lease, ownership
  or fencing check is cached. Cloud acceptance uses parallel pytest workers; release evidence
  is collected and written once by the controller, preserving serial test IDs and outcomes.
  UTC session settings travel with login; Snowflake reads its default schema from the
  authenticated session. Databricks immutable SQL stages use session tables where supported,
  retaining persistent stages for mutable work and explicit capability refusals. Development
  API tests use the supported `httpx2` TestClient dependency.

- Target, event and single-writer warehouse ownership use shared durable resource locks.
  Agents stop their children before lease expiry when renewal fails. A lock left by an ended
  or expired holder passes only after the next holder stops that holder's tagged warehouse
  statements and confirms none still run; otherwise the lock stays with it and the new writer
  fails, naming the target and holder. `CONTROLLER_AGENTS` refuses Databricks warehouses, which
  cannot yet stop another session's statements; use local execution there.
- Removed `ScriptTask.engine_db`; scripts use `task.warehouse()` locally and on agents.

- Script naming is consistent: `python_scripts/` replaces `ingestion_scripts/`,
  `sql_scripts/` replaces `sql_files/`, Python tasks use `SCRIPT_FILE` in place of `SCRIPT_NAME`,
  and `Orchestration.Local_python_slots` replaces `Local_ingestion_slots`.
  One parameter names every file a task runs: `SCRIPT_FILE` replaces `SOURCE_SQL_FILE` for SQL
  actions, as for `PYTHON` and `SQL_SCRIPT` tasks, and an inline SELECT is `SELECT_QUERY` in
  place of `SOURCE_SQL`. `SCRIPT_FILE` is a path from the project directory, like every other
  path: `python_scripts/load.py` or `sql_scripts/orders.sql`. A value without its folder is
  refused, naming the path to write.
  Migration `0047_sql_script.sql` renames existing parameter rows and adds the folder to
  existing file values. Move project folders and update configuration files before running;
  old names have no aliases.

- Engine DB scheduling, run inspection and catalog reads use selective history indexes and
  bounded PostgreSQL lookups. Migration `0046_query_indexes.sql` adds the indexes on both
  Engine DBs without changing results or commands.

- Split HTTP from supervision with `etl-craft ui` on PostgreSQL and
  `etl-craft controller --no-ui` serving only unsigned `GET /health` with the standard library.
  All-in-one remains the default with HTTP dependencies installed; SQLite supports that layout.
  API copies share durable sessions, refresh tokens and run state without sticky sessions.
  Both roles refuse missing, unknown or changed Engine DB migrations for their package.
  UI readiness recovers from Engine DB outages, SIGTERM rejects new requests and drains
  existing ones within `Shutdown_grace_seconds`, and explicit `Docs_site.Trusted_proxies`
  controls forwarded addresses/schemes recorded under audit arguments' `_http` metadata.
  Unsigned readiness responses report safe causes without exposing database exception details.
- `etl-craft[ui]` replaces `[server]`, and `[all]` includes UI and every warehouse extra.
  The remote CLI uses `--api` / `ETL_CRAFT_API`; `ApiClient` replaces `ControllerClient`.
  Old names have no compatibility aliases. Apply Engine DB migrations before starting roles.

- Consistent names, with no aliases: the old spellings are refused by name.
  - Flags are kebab-case: `--pipeline-code` and `--task-code`. `list` is `pipelines`.
  - The remote address is `--api` / `ETL_CRAFT_API`.
  - Every `craft-connector.yml` key is `Capitalized_snake`: `Jdbc_url`, `User`, `Secret`,
    `Schema`, `Auth_mode`, `Key_file`, `Host`, `Port`, `From_address`, `Tls_mode`,
    `Transport`, `Catalog`, `Token`, `Account` and the rest of each connection and email
    block. A lowercase key is refused with its correct spelling.
  - Every closed value is upper case and matched exactly: `Auth_mode` (`NONE`, `PASSWORD`,
    `TOKEN`, `KEY_FILE`, `OAUTH`, `SSO`, `STS`), `Tls_mode`, `Transport`, `Table_format`,
    `Cloning.Scope`, `Dependency_gates`, `Secrets.Source_type` (`ENVIRONMENT`, `FILE`) and
    `Deployment.Profile` (`LAPTOP`, `CONTROLLER`, `CONTROLLER_AGENTS`). So are a variable's
    value that sets one, and the task parameter `TABLE_FORMAT`.
  - Help lines are one sentence with a capital and a full stop.
  - Python modules: `api.server` is `api.serve`, `cli.remote` is `cli.client`
    (`ControllerClient`), `execution.supervisor` is `execution.processes`,
    `execution.failures` is `execution.classify`, `dialects.failures` is
    `dialects.failure_evidence`, `engine.repository.interventions` is
    `engine.repository.intervention_rows`, and the `services.catalog_*` modules are the
    `services.catalog` package. `docs/deploying/server.md` is `controller.md`.

- One action table (`etl_craft.services.operations.actions`) holds every action's role,
  audit, placement and HTTP route; `invoke(ctx, ActionName, request)` is the only way an
  interface reaches an operation. Operations take one request dataclass each and no longer
  check roles themselves. `docs/reference/actions.md` is generated from the table.
- The HTTP API generates routes from the action table. Project actions use
  `/api/v1/projects/{project}/` with run selection in the query or body. Deployment actions
  use `/api/v1/`. See the actions reference for methods and scopes. Malformed or unknown
  request fields return 400 naming the field.
- Every action that can run anywhere works with `--api`, including `token`, `account`,
  `graph`, `steps`, `audit`, `lineage`, `validate`, `clone`, `rehash`, `upgrade-targets`,
  `generate-docs` and `docs-version`. Host-only actions (`config`, `migrate`, `init-db`,
  `setup`, `doctor`, `controller`, `publish-docs`) are refused there with where to run them.
- `status --capabilities` is now `capabilities`, and `status --request-id N` is now
  `control-request --control-id N`.
- Messages from services name request fields (`` `task_code` ``); the CLI shows them as flags.
- A run `reason` is accepted on any run request and recorded with it.
- `lineage` without `--refresh` and `setup --print-grants` are reads and no longer write an
  `AUD_ACTIONS` row; `lineage --refresh` is its own audited `lineage refresh` action. Pause
  and resume are recorded as `control` with their action.
- `etl-craft account` changes and `token revoke` answer with the account or token list.
- A `mark` status other than `SUCCESS`, `FAILED` or `SKIPPED` is refused when the request is
  read, naming `status`; over HTTP that is a 400.
- `doctor` names file checks by their `craft-connector.yml` key (`Engine DB Key_file`,
  `Email Ca_file`, `Email Sendmail_path`) and shows `Tls_mode=` and `Ca_file=` in the
  email TLS check.

- `Orchestration.Allow_schedule` now controls the controller: `false` in an environment's
  profile stops that environment's controller from creating scheduled runs, without affecting
  other environments. Manual runs and catalog builds continue. It was previously read only by
  the Airflow export.

- The controller rebuilds the catalog on `Docs_site.Schedule` in the project timezone,
  without blocking task supervision. Only one scheduled build runs at a time; missed ticks
  are skipped. Manual and scheduled builds record one immutable `REQUESTED` row and one
  `SUCCESS`/`FAILURE` completion row, sharing timestamp and arguments, with the completion's
  exit code. Failed builds are logged and tried again at the next tick.

- The scheduling process is the controller: start it with `etl-craft controller`.
  `etl_craft.controller` replaces `etl_craft.overseer`; migration `0042` renames
  `AUD_OVERSEERS.OVERSEER_ID` to `AUD_CONTROLLERS.CONTROLLER_ID` without losing process history.
  Deployment profiles are `laptop`, `controller` and `controller-agents`; the old `server`
  command and `server`/`server-workers` profile values have no aliases. Update launch commands
  and configuration files, stop the old process, then migrate before starting the controller.
  Task execution uses agent terminology; the cluster agent itself remains S5.C.

### Removed

- Remote mode: `Orchestration.Mode`, `Orchestration.Name`, the `etl-craft run --finalize-only`
  flag and the orchestrated finalization it reached. The controller always schedules;
  `--init-only` creates a run it picks up, and another scheduler starts work with
  `etl-craft run --api` or `POST /api/v1/projects/{project}/runs`. The DAG-only settings
  `Global_dag`, `Tags`, `Retry_delay_minutes`, `Depends_on_past`, `Email_on_failure` and
  `Orchestration.Catchup` are removed; `Orchestration.Retries` and
  `Email_recipients` stay because runs and alerts read them. Each removed setting fails as an
  unknown key naming where it was found. `RemoteUnsupportedError` is gone; exit code `18`
  stays reserved so recorded outcomes still read back.
  With `Mode` gone, the `Orchestration` section is optional: every setting in it has a default.
- `PIPELINE_PARAMETERS` keys `CATCHUP`, `DEPENDS_ON_PAST`, `EMAIL_ON_FAILURE`, `RETRIES` and
  `RETRY_DELAY_MINUTES`; `TAGS` and `EMAIL_RECIPIENTS` stay. Migration `0043` removes the five
  keys from stored pipelines as etl-craft, leaving history rows unchanged. Any unknown key now fails `validate` and
  `config apply`, naming the pipeline, the key and the allowed keys, instead of warning.
  Remote-era audit rows (`orchestrator:` run keys, `ORCHESTRATOR` kinds) still read back.

- Airflow DAG export: `etl-craft generate-yml` (including `--pipeline_code`, `--global`,
  `--docs`, `--airflow-version` and `--output` on that command), the `etl-craft-airflow`
  integration package, `services.generate_yml`, `documents.dag_yaml`, the packaged DAG YAML
  schema and `Auth.Airflow_connection_id`. Removed inputs use the ordinary unknown-input
  errors; there are no compatibility aliases. The unused `jsonschema` runtime dependency
  and its development stubs are removed, together with export-only tests and CI jobs.

### Added

- Pipeline permission groups: admin-only `group add|disable|add-member|remove-member|list`
  and matching API actions, plus `grants.csv` for direct/tag viewer/operator grants. Restricted
  pipelines use current group grants, lists omit inaccessible pipelines, and a grant can elevate
  a deployment viewer to pipeline operator. Grant changes require admin and config apply is atomic.
- Optional flat `Auth.Oidc_groups_claim` maps SSO names to durable group IDs. Sessions retain
  claims through refresh within its lifetime; admitted runs retain them for children and
  grandchildren. Each child admission/start rechecks the active account, groups and current grants.
  Provider membership removal is reflected at the next SSO sign-in. Engine migration 0045 adds
  groups, memberships, grants, typed histories and JSON-text token/run claim columns on both DBs.
  Static generated catalogs remain whole-project and now state that grants cannot filter them.

- `RUN_PIPELINE` tasks start child pipelines in `WAIT` or `DETACH` mode. DETACH succeeds at
  durable QUEUED admission; WAIT hands off to the controller without retaining an agent slot,
  then mirrors child status and failure details without aggregating row counts. Timeouts and parent
  interventions are durable. Children inherit the parent's logical date and initiating actor.
  Automatic retries reuse the child; explicit reruns advance a trigger generation. Validation
  rejects invalid targets and trigger/dependency cycles. Status, explanations, run-detail JSON
  and catalog pages expose parent/child links. Both Engine DBs migrate existing audit history.

- Pipeline tags: at most 20 unique labels of 1–64 lowercase ASCII letters, digits, `-`, `_`
  or `:`. Invalid metadata fails `validate` and is refused by `config apply`, without normalization.
- Repeatable `--tag`/`?tag=` AND filters on the existing pipeline list, status, history, audit,
  validation and catalog-gap reads. Pipeline text/JSON includes `tags`; cross-pipeline status
  lists non-terminal runs and history retains bounded pagination. Unknown tags match nothing.
- `pause` and `resume` accept tag selections with `--yes`, resolve codes before mutation and
  return one outcome per pipeline through the existing bulk-control action. Audits store codes.
  Catalog pipeline pages and the DAGs overview show linked tag chips and a shareable URL filter.

- Failure-aware automatic retries: `Orchestration.Retry_on` and task `RETRY_ON` select
  `NONE`, `TRANSIENT` (default), `TRANSIENT_AND_UNKNOWN` or `ANY`. Permanent warehouse errors
  stop after one attempt by default. Scripts can declare `TransientError` or `PermanentError`
  from `etl_craft.scripting` (exit codes 28/29). Migration `0041` records each attempt's failure
  class, original exception, SQLSTATE/driver code and effective retry policy on both Engine DBs;
  explain, status JSON, the API and catalog run detail expose the evidence. Existing attempts
  remain `UNKNOWN` with no reconstructed policy.

- Team-owned extra `CFG_` tables accept ordinary SQL writes without package base fields,
  actor guards or history capture. They stay outside config CSVs, catalog documentation and
  warehouse cloning. Package-owned config tables use a fixed schema-side ownership list and
  retain their protections. Migration `0040` releases generated team triggers on both Engine DBs,
  preserves team triggers and retains old history read-only. Reserved `AUD_` names and future
  package-table collisions fail with a rename remedy before the conflicting migration writes.

- Deployment profiles: an optional `Deployment` section with `Profile: laptop | server |
  server-workers`. Without it nothing changes. With it, `run` and `server` measure the CPU and
  memory the process may use (CPU affinity, cgroup v2 or v1 quotas and memory limits including
  ancestors, else host totals) and size task slots, HTTP server threads and the Engine DB pool
  from them; written `Max_parallel_tasks` and `Local_*_slots` values become ceilings. `laptop`
  keeps the server on loopback; `server-workers` needs a PostgreSQL Engine DB and refuses to
  execute until workers exist. `doctor` and `setup` report every measurement, the recommended
  or selected profile, each derived size with its binding constraint, fallbacks, and the
  PostgreSQL connection budget. etl-craft never writes `craft-connector.yml`.
- Exact-run recovery and restart preparation through `run --recover` / `--restart`, with reasons,
  idempotency keys and durable `execution_run_id` inspection. Recovery preserves SUCCESS/SKIPPED
  and committed checkpoints; restart creates a new context retaining current offsets/watermarks
  and source history. Neither releases human locks or guesses process/query completion.
- `run --allow-paused` grants one exact run permission while its definition remains paused;
  `capabilities` shares scoped action availability and remedies with the HTTP API.
  `run --controls-file` and `POST /api/v1/projects/{project}/controls/bulk` apply an explicit bounded selection with
  independent durable outcomes. Migration `0039` extends control actions in both Engine DBs.

- Scoped run/task controls: `hold`/`release` block and unblock dispatch, `stop` drains running
  work and `abort` stops its task processes, each on the selected run or one `--task-code`. Controls
  return durable `etl-craft/control/1` requests, optional `--request-key` idempotency, and
  `control-request --control-id` inspection locally or through `--api`. Shared HTTP routes expose
  the same operator controls and viewer inspection. Migration `0038` adds control requests
  and append-only process/query acknowledgements on SQLite and PostgreSQL.
- Stop and abort report acceptance separately from physical completion, preserving successful
  evidence. The run becomes `CANCELLED` only after affected process and query endings are observed.
  Server-side warehouse aborts without a cancellation acknowledgement adapter
  refuse explicitly; graceful stop remains available for supported handlers. Server-side Python
  scripts need a query adapter for scoped stop; definition pause remains available. Lost leases never imply query termination.

- `run --task-code TASK --standalone` starts an independent manual selection;
  `--with-downstream` includes its continuation from metadata edges. Explicit run identities
  resume the same selection; manual results never satisfy or consume pipeline dependencies.
  Email-only selections may overlap whole-pipeline execution. SQL selections retain exclusive
  admission and target locks; shared offsets, watermarks, business-rule flags and event
  checkpoints are refused with a remedy. The task-run HTTP route uses the same operation.
  Migration `0037` adds `AUD_PIPELINES_RUN_LOG.TASK_SELECTION` and `EXCLUSIVE_RUN` on both
  Engine DBs. Run JSON adds `selected_task_ids`, `ignore_dependencies` and `exclusive_run`.


- CLI API calls preserve the same text and JSON output and exit codes as local calls.
  Plain HTTP is refused except to `localhost`. Password and SSO device login store an
  access token and a refresh token, and logout revokes the session. Engine DB and warehouse
  credentials stay on the server.
- `etl-craft logs --attempt-id N [--offset BYTES]` prints an attempt's log, locally or from a
  server. The HTTP sign-in routes are under `/api/v1/login/`, and `GET /api/v1/whoami` reads
  the caller's identity.
- Engine DB migration `0036` adds `CFG_API_TOKENS.TOKEN_KIND` (`SERVICE`, `ACCESS`, `REFRESH`)
  and `REFRESH_TOKEN_ID`; existing user sessions become access tokens. Token JSON includes
  `token_kind`.
- Exit status 27 (`SERVER`, `ServerError`): a server could not be reached or answered with
  something other than etl-craft JSON.

- One service-operation role policy shared by local CLI, HTTP/UI routes and Python callers.
  Reads require viewer, run controls operator, metadata changes/project migrations developer,
  and administration admin. Administrative maintenance includes clone, rehash, server startup
  and documentation publishing/version writes; documentation generation and lineage refresh
  require developer. Read-only checks and exports remain viewer operations.
- Permission refusals name the account and required role, return CLI exit 26
  (`PermissionDeniedError`) or HTTP 403, and append `REFUSED` to `AUD_ACTIONS` before the
  action can run. Python operation callers must supply the authenticated account's role in
  `OperationContext`; missing roles are refused. Packaged Engine DB migrations require admin
  even when a developer invokes project migrations.

- Local account login with passwords or registered OIDC device-flow subjects, private expiring
  sessions, `logout`, `whoami`, admin-only account commands and interactive first-admin/recovery
  setup. `Auth.Session_hours` defaults to 12; OIDC uses `Auth.Oidc_issuer` and `Auth.Oidc_client_id`.
- Remote Airflow DAG credentials come from the connection named by `Auth.Airflow_connection_id`;
  remote `run --reason` records requester context without creating an intervention.

- Deployment accounts in `CFG_ACCOUNTS`; API tokens inherit their account's current role and
  stop authenticating immediately when it is inactive. Roles now include `developer`, between
  `operator` and `admin`. Account history and warehouse mirrors exclude password hashes.
- Engine DB migration `0034` preserves existing token values and creates one service account
  per legacy token. Invalid actor names or duplicate token names, including revoked credentials,
  stop the upgrade before any pending migration writes; resolve them through a project migration on the old
  version first. `token create --name` creates or reuses that account and refuses a role that
  disagrees with it. Account administration and login use the commands described above.

- A task process starts only when its log folder under `Orchestration.Log_dir` can be created
  and written, with at least 64 MiB free. Otherwise the attempt is recorded `FAILED` with a
  `ConfigurationError` naming the folder, what was found and the remedy, before the task does
  any work.
- `etl-craft server` binds `Orchestration.Api_address` before it takes leadership or
  supervises anything. An address already in use refuses the server with exit code 10, naming
  the address and the remedy.

- A PostgreSQL Engine DB restart or managed failover no longer stops etl-craft. A process that
  has reached the Engine DB waits up to `Orchestration.Engine_db_outage_seconds` (default 120;
  0 fails at once) for it to answer again:
  - refused connections are retried;
  - a run's scheduler step, a lease heartbeat and the server loop repeat a dropped statement;
  - the server takes its leadership lock again before supervising, and stops if another server
    took it.

  A database never reached still fails at once. Past the budget, the error names the outage's
  length and the setting.

- Catalog generation bulk-loads task parameters, lineage caches and shown-run interventions,
  bounds history/consumption to the displayed runs, and separates scheduled, backfill, repair
  and other logical-run KPIs. Migration `0032` adds indexed recent-history reads on both Engine
  DBs without changing config files. Unchanged asset/run pages reuse verified HTML using the
  generated `.etl-craft-manifest.json`; aggregate pages remain fresh. Reused pages retain their
  generation timestamp. Missing manifests trigger a full build; invalid manifests or altered
  cached HTML fail with a remedy to remove only the manifest and regenerate.

- Catalog publication supports organization-managed URLs with optional path prefixes using
  `Docs_site.External_url` and explicit `Trusted_proxies`, without ngrok. Forwarded visitor
  addresses are accepted only from trusted peers; public URL changes still require explicit
  acceptance. Proxy and systemd examples cover persistent hosting and external authentication.
  Generation and serving coordinate through stable sibling `.build.lock`/`.publish.lock` files
  so requests cannot observe the directory exchange. Regenerate old sites before serving them
  from read-only storage, and grant the server read access to the publication sidecar. Existing
  local/ngrok selection is unchanged when `External_url` is absent. No Engine DB migration is needed.

- Generated project catalogs include a schema/lineage gaps page, coloured warning rows,
  action-specific engine-column contracts, graph reasons and affected-task links. Storage type
  normalization avoids false Iceberg engine-column warnings; failed SQL inference leaves unknown
  output coverage unavailable. Action parsing uses execution's normalization rules. Offline,
  unavailable and stale comparisons remain explicit; inferred names do not invent type contracts.
  Missing tables/views distinguish pending first deployment from missing referenced objects.
  `gaps.json` and authenticated `GET /api/v1/projects/{project}/catalog/gaps?compare=true` share a dated input-versioned
  report. API comparisons read metadata only and never publish lineage history. No config,
  migration, dependency or warehouse business-data change is required.

- Table lineage history records a new version only when combined writer edges change.
  Catalog table pages show current and historical versions with added/removed column sources.
  `lineage --as-of TIME` reads stored graphs; `lineage --table schema.table --version NUMBER`
  selects a table's version and the graph at its opening time. Historical reads never parse
  current SQL. Migration `0031` is plain SQL in both Engine DBs: it resets the derived task
  cache to separate endpoint components and starts history at the first post-upgrade computation.
  Failed writers close their table's current history without opening a replacement; CLI/catalog
  output names the task and reason. Publication accepts only this collection's confirmed cache
  keys. Lineage recording waits at most 30 seconds for its named Engine DB lock and reports the
  recorder/remedy on timeout. The Python operation takes a frozen `LineageQuery`, validated once.
  No older lineage can be recovered from the discarded cache. No config files or parameters change.


- Task targets now reference the existing scoped `CFG_TABLES` contract through
  `CFG_TASKS.TARGET_TABLE_ID`; config files use separate target components in `tasks.csv`.
  `TARGET_OBJECT` is derived for handlers and scripts and is refused as a writable parameter.
  Migration `0030` preserves task IDs/stamps, disabled target intent, parameter history and
  historical exports. Writer conflicts compare table references across pipelines. Export after
  upgrading and apply target edits to the task file; keep applied project SQL unchanged.

- Source definitions now use scoped `CFG_TABLES` and `CFG_COLUMNS` contracts, separate
  catalog/schema/table components, stable column identities and parent foreign keys. Config
  export/apply uses `tables.csv` and `columns.csv`; the old source file is explicitly refused.
  Migration `0028` preserves IDs, audit stamps, legacy history and historical exports, and
  refuses ambiguous rows or custom source schema objects before changing any pending schema.
  Existing deployed structure remains queried from the warehouse rather than copied wholesale.
  Optional declared object kind and nullability are seeded and checked against deployed
  structure, with differences included in generated documentation.

- Pipeline, task, parameter, dependency and rule identities now remain unique when retired.
  Engine migration `0027_config_identities.sql` refuses ambiguous legacy keys before changing
  constraints and preserves existing row IDs, timestamps and typed history. Reactivate an
  existing row to use its identity again; the configuration examples demonstrate this, with
  the original retire-and-reuse SQL retained unchanged for already-applied projects.

- Deployment-wide `validate` and config plan/apply validation now warn about legacy metadata
  that cannot convert unambiguously to normalized contracts: duplicate active/inactive keys,
  resolved source-column/ordinal collisions and invalid task/rule object references. Findings
  name row IDs, active flags and the repair needed. The check is read-only and respects
  warehouse identifier case rules and quoted dots; pipeline-scoped validation stays scoped.

- Every core and project `CFG_` table now requires one primary key, mandatory creation/update
  actors and UTC timestamps, and an active flag accepting only `Y`/`N`. Engine migrations
  `0025`/`0026` preserve IDs, creation records, credential hashes and existing history while
  filling missing audit fields. Token storage uses `CREATE_DATE`, records safe typed lifecycle
  history without credential hashes, and refuses inactive tokens immediately. Public token JSON
  keeps `created_at`. Existing custom config tables must meet the base contract before upgrading.

- SCD1 targets now carry `ACTIVE_FLAG` alongside creation/update actors and dates and
  `DELETE_FLAG`. `upgrade-targets` derives legacy SCD1 active state from known deletion flags
  under the target lock, with a dry run and repeatable backfill that preserves historical stamps.
  It also deactivates legacy active/deleted SCD2 versions without rewriting their stamps.
  Soft deletes deactivate current live rows and leave closed SCD2 history unchanged. Revival
  restores SCD1 in place or inserts a new SCD2 version. Mixed SCD1/SCD2 target contracts are refused.

- Source definitions in `CFG_SOURCE_COLUMNS` / `source_columns.csv` let lineage expand stars
  and resolve bare join columns without a warehouse connection. Upstream SQL targets supply
  their traced output schemas, and schema edits invalidate cached lineage. Config export seeds
  existing external and script-landed tables; historical exports remain offline. Validation
  reports source schema drift. Catalogs built with `--with-warehouse` preserve declared types,
  show deployed types and report column gaps or unavailable comparisons. Migration `0024_source_columns.sql` adds the actor-audited table.

- Local `EVENT_WAIT` tasks wait durably for settled, unconsumed files or a read-only warehouse
  query returning a row, without worker slots. Timeouts fail or skip, and evidence and file
  consumption commit with success. Downstream SQL reads `$$event_files`; Python scripts receive
  `task.event_files` and can use the token in `INPUT_PARAMS`. Single-task runs return `WAITING`;
  indefinite deadlines and native file
  notifications support long waits with configurable fallback scans and SQL probe intervals.
  Engine DB migration `0023_event_waits.sql` adds immutable evidence/consumption and separates
  event and dependency waits.

- SQL tasks can read source changes with `WATERMARK_COLUMN`, `WATERMARK_TYPE`,
  `WATERMARK_START` and `$$watermark`. The staged high-water mark commits with a successful
  attempt; failures, empty batches and backfills keep the stored value. Each run and attempt
  records `WATERMARK_FROM` and `WATERMARK_TO`, shown by explain and the catalog.
  `mark --watermark VALUE --reason ...` resets a SQL task's position under an exact run identity,
  with actor and before/after values recorded; the HTTP mark endpoint accepts the same reset.
  Upgrade the Engine DB with migration `0022_watermarks`.

- `SQL_ACTION=CREATE_VIEW` creates or replaces the target as a view over the task's SELECT, and
  refuses when a table has that name. Replacing a view keeps the grants on it. `SECURE_VIEW =
  true` makes it a secure view: `SECURE` on Snowflake, `security_barrier` on PostgreSQL; other
  warehouses fail the task. A view takes no `TABLE_FORMAT` or storage parameter, and DuckDB over
  an Iceberg catalog, which cannot create views there, fails the task with the remedy.
  `validate` reports both refusals before a run. A view is replaced only when the statement that
  makes it changes, so an unchanged view keeps its locks, grants and policies. Upgrade the Engine
  DB with migration `0019_target_view_statement`.
- `REJECT_LIMIT` on `APPEND_TABLE`, `OVERWRITE_TABLE` and the merges sets aside the rows the
  target cannot take rather than failing the task: a NULL merge key, a NULL in a `NOT NULL`
  column, a value that does not cast to its column's declared type or is longer than its
  declared length, or a merge key returned more than once without `MERGE_DEDUPE_ORDER`. They go
  to `<target>__rejects` with their values as text, the run's audit columns, `REJECT_REASON` and
  `REJECT_COLUMN`, and the other rows load cast to the target's types. The limit is a row count
  or a percentage of the SELECT's rows; over it, the target is not written and the task fails
  naming the most common reasons, with the rows still set aside unless
  `SKIP_REJECTS_OVER_LIMIT = true`. `REJECT_COUNT` is recorded with each task run and attempt
  and shown by `status`, `explain`, `history` and the catalog. On PostgreSQL it needs version
  16 or later. Upgrade the Engine DB with migration `0020_reject_count`.
- Configuration history: each `CFG_` table has a history table, `AUD_<table>_HISTORY`, holding
  every version of its rows with every column typed as in the table, `VALID_FROM` and `VALID_TO`
  (9999-12-31 while current), `CURRENT_FLAG`, and who changed it under which migration or
  `config@<revision>`. A version never changes except to be closed by the next one.
  `etl-craft config export --as-of <pipeline_run_id or ISO time>` writes the config files as the
  rows stood then. Upgrade the Engine DB with migration `0021_config_history`, which moves the
  existing change records into the history tables.
- Configuration files: a project keeps its pipelines as CSV files in `config/`, one per `CFG_`
  table, each row with an `ACTIVE_FLAG`. `etl-craft config apply` merges them into the Engine DB
  by key in one transaction: it inserts new rows, updates changed rows in place (keeping their
  ids and history), retires rows flagged `N` or no longer in the files, and reactivates retired
  rows flagged `Y` again. `validate` checks the result in the same transaction, and a
  configuration it fails is not applied. `config plan` shows the changes and the findings
  without making them, and `config export` writes the Engine DB's rows as files. Every change
  is audited with its actor and `config@<revision>`. A file problem exits with the new status 25
  (`METADATA_FILE`), naming the file, line, column, value and what was expected.

- Guides to configuration files and to configuration migrations, with a complete example
  `config/` folder and an example migration for each kind of change, both tested on SQLite and
  PostgreSQL.

- Task processes run through a pool: whole-pipeline runs and the server admit each attempt and
  submit it to the local pool, which runs it on this host; `run --task-code` runs its one attempt
  in the foreground the same way. New
  `Orchestration.Local_ingestion_slots` and `Local_warehouse_slots` cap how many Python ingestion
  tasks and how many SQL, business-rule and alert tasks run at once, within
  `Max_parallel_tasks`; unset, either kind may use every slot, as before.

### Changed

- Scoped `abort` stops task processes and `stop` lets running attempts finish. Both end
  the run `CANCELLED`. Their shared API is `POST /api/v1/projects/{project}/controls`.
  Definition controls are `pause` and `resume`. Scoped holds use `hold` and `release`.
- `GET /api/v1/projects/{project}/history` returns the same `etl-craft/history/1` document
  as `etl-craft history`. Run and task history list the newest run ID first.
- Every action has one implementation in `services.operations`, which the CLI, the HTTP API
  and later the UI call. Python callers use `operations.maintenance` (`initialize`, `migrate`,
  `clone_tables`, `rehash_target`, `upgrade_audit_columns`, `setup_engine`, `grants`) and
  `operations.documents` (`generate_docs`, `documentation_versions`, `dag_yaml`) instead of
  the service modules. `sessions.sign_in` returns a `Session` (`access_token`, and a refresh
  token for server sign-in); `services.oidc.device_subject` is replaced by `start_device` and
  `poll_device`, which `sessions.start_sso` and `sessions.poll_sso` call; `api_reads.get_runs`
  is removed. Sign-out records the token's own account whatever starts it.

- Warehouse `CREATED_BY` and `UPDATED_BY` columns written by ETL now hold the run's writer,
  `etl-craft`, instead of the warehouse login. Engine DB migration `0035` adds the writer to
  every run and accepts the account kinds `USER`, `SERVICE` and `SYSTEM`; historical names and
  kinds are kept unchanged.
- Nothing is recorded under an actor nobody set: `current_actor()` raises `ConfigurationError`
  outside `acting_as`. Finalization, reconciliation, gate skips, retries and local task processes
  act as the system account `etl-craft`. `etl-craft server` needs a SERVICE account's token, and
  its schedules act as that account. Token metadata includes the account's `account_kind`.
- `ActorKind` holds only `USER`, `SERVICE` and `SYSTEM`. Python callers replace `HUMAN` with
  `USER`, and `SCHEDULE`, `ORCHESTRATOR` and `WORKER` with `SERVICE`.

- Commands require a proven account through `ETL_CRAFT_TOKEN` or a stored session.
  `ETL_CRAFT_ACTOR` and `ETL_CRAFT_ACTOR_KIND` no longer select an identity. Run `setup` locally
  to provision an admin, then `login`; supply service tokens explicitly in automation.
  Python callers replace `core.actor.resolve_actor` with an explicitly scoped `Actor`.
- `doctor` fails without an active admin. Disabling accounts or resetting passwords revokes
  existing credentials; token creation is reserved for SERVICE accounts.

- An SLA breach whose Engine DB write fails is written again every 15 seconds until it lands or
  the run ends. The breach is then recorded and its lapse alert sent once, instead of both being
  lost.
- A warehouse whose dialect cannot be resolved raises `ConfigurationError` when the engine checks
  whether it admits a single writer. It is no longer treated as admitting many writers, which
  could skip the DuckDB writer lock.

- `AUD_TARGET_HASH_VERSION`, `AUD_TARGET_VIEW_STATEMENT` and `AUD_BUSINESS_RULES_RESULTS` store
  the target as `TARGET_CATALOG_NAME`, `TARGET_SCHEMA_NAME` and `TARGET_TABLE_NAME` instead of
  one combined `TARGET_OBJECT` or `TARGET_TABLE` name. Migration `0033` converts recorded rows
  from their own spelling, keeping values and times. A rule result recorded as `schema.table`
  has no catalog. A recorded name that cannot be split stops the upgrade before any change and
  names the row. Target locks use the resolved `catalog.schema.table`, so one target named with
  or without its catalog takes one lock.

- Developer CI partitions complete test collections across jobs and isolated worker processes,
  shares the built wheel with the installed demos, and verifies test identities and matrix results
  before accepting combined Python/platform coverage at the unchanged 90% threshold. Release evidence
  retains its strict no-skip policy; manual cold/warm timing validation is separate from PR runs.

- SQL tasks and `validate` refuse repeated column names in `MERGE_KEY` and
  `MERGE_COMPARE_COLUMNS`, compared case-insensitively. Errors identify the task, parameter,
  repeated column and correction. Lists remain ordered task parameters; valid contracts and
  stored hashes are unchanged. After removing a repeated compare column from an existing
  target's contract, rehash it before resuming merges to avoid false changes.

- Business rules reference scoped table contracts through `TARGET_TABLE_ID`. Config files
  hold separate catalog/schema/table fields; migration 0029 preserves rule IDs, stamps,
  counters and historical target names. Export and adapt legacy rule CSVs after upgrading.

- `etl-craft rehash` records its request in `AUD_ACTIONS`, as every other command that changes
  something does; `--dry-run` writes nothing and records nothing.

- `AUD_METADATA_CHANGES` is a view over the configuration history tables rather than a table: the
  same columns, one row per change with its values before and after as JSON, as `etl-craft audit`
  shows them. On SQLite it now records a change to a pipeline's schedule columns, which a new
  SQLite Engine DB did not.

- Run-condition and self-dependency errors name the task by its code, such as `task publish
  requires 5 satisfied dependencies but only has 2`, rather than by its id.

- The read-only check of a SQL task's SELECT, from a file or inline, and of business-rule SQL
  reads the statement with sqlglot in the warehouse's dialect: it refuses anything that is not a
  query or that writes anywhere in its tree, such as a `DELETE` inside a `WITH`, and accepts
  columns named like statements, such as `copy`. SQL sqlglot cannot parse is checked word by
  word as before, and `validate` warns about it with the line and column where parsing stopped.

### Documentation

- Added generated action request fields and a versioned JSON response reference.

- Documented supported Python contracts, tested ingestion and warehouse examples, and an Engine DB export recipe.

- Added Concepts and Access guides and branding usage guidance.

- Added a remote CLI guide for laptop and CI deployment and run control, with a local-server
  Quick Start example.

[Unreleased]: https://github.com/etl-craft/etl-craft/compare/v0.9.0a18...HEAD
[0.9.0a18]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a18
[0.9.0a17]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a17
[0.9.0a16]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a16
[0.9.0a15]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a15
[0.9.0a14]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a14
[0.9.0a13]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a13
[0.9.0a12]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a12
[0.9.0a11]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a11
[0.9.0a10]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a10
[0.9.0a9]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a9
[0.9.0a8]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a8
[0.9.0a7]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a7
[0.9.0a6]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a6
[0.9.0a5]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a5
[0.9.0a4]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a4
[0.9.0a3]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a3
[0.9.0a2]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a2
[0.9.0a1]: https://github.com/etl-craft/etl-craft/releases/tag/v0.9.0a1
