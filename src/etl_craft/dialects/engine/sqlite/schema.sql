-- etl-craft Engine DB schema for SQLite.
--
-- The same tables and columns as the PostgreSQL schema, so every Engine DB query reads the same
-- shape from either. `etl-craft init-db` applies it to an empty database in one transaction.
-- Where SQLite differs:
--
--   * Identity columns are INTEGER PRIMARY KEY AUTOINCREMENT, so an id is never reused: the
--     dependency trackers compare runs by id.
--   * Timestamps are TIMESTAMP holding UTC text in one fixed format
--     ('YYYY-MM-DD HH:MM:SS.ffffff+00:00'), so text comparison orders them. The connection
--     writes and reads that format; the column defaults produce it too.
--   * PIPELINE_PARAMETERS is TEXT holding JSON, checked with json_valid.
--   * SQLite actor functions supply the identity; triggers stamp CREATED_BY and UPDATED_BY.
--     AFTER UPDATE triggers keep CREATED_BY and CREATED_AT unchanged and stamp UPDATED_AT,
--     since SQLite triggers cannot assign to NEW; their own UPDATE does not fire them again.
--   * A task dependency without DEPENDS_ON_PIPELINE_ID is filled in by an AFTER trigger, and
--     ck_taskdep_no_self_dep is checked again when it does.
--   * There is no COMMENT ON; the PostgreSQL schema carries the table comments.
--
-- Trigger bodies contain semicolons; the dialect splits this file with SQLite's own
-- complete_statement, which keeps each BEGIN ... END; whole.
--
-- The CFG_ change-history triggers and the AUD_METADATA_CHANGES view over the history tables are
-- installed by the dialect's refresh_metadata_triggers, which every schema install and migration
-- runs, from the tables' current columns. Only the package config tables listed in
-- dialects/engine/tables.py receive metadata guards. Other CFG_ tables are team-owned; AUD_
-- remains reserved for package audit records.
--
-- Layout: each table, in reference order, with its indexes; built-in rows; then triggers,
-- grouped by table.

-- Groups of agents that tasks can be sent to.
CREATE TABLE CFG_POOLS (
    POOL_NAME   VARCHAR NOT NULL PRIMARY KEY,
    DESCRIPTION VARCHAR,
    ACTIVE_FLAG VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY  VARCHAR NOT NULL DEFAULT (etl_craft_actor()),
    CREATED_AT  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00'),
    UPDATED_BY  VARCHAR NOT NULL DEFAULT (etl_craft_actor()),
    UPDATED_AT  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00')
);

-- Projects and their settings; each pipeline belongs to one.
CREATE TABLE CFG_PROJECTS (
    PROJECT_ID                  INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_CODE                VARCHAR NOT NULL,
    PROJECT_NAME                VARCHAR NOT NULL,
    TIMEZONE                    VARCHAR NOT NULL DEFAULT 'UTC',
    DEFAULT_POOL                VARCHAR NOT NULL REFERENCES CFG_POOLS(POOL_NAME),
    MAX_RUNNING_TASKS           INTEGER NOT NULL DEFAULT 8 CHECK (MAX_RUNNING_TASKS > 0),
    ACTIVE_FLAG                 VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY                  VARCHAR NOT NULL DEFAULT (etl_craft_actor()),
    CREATED_AT                  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY                  VARCHAR NOT NULL DEFAULT (etl_craft_actor()),
    UPDATED_AT                  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    ENVIRONMENT_TYPE            VARCHAR NOT NULL DEFAULT 'CUSTOM'
        CHECK (ENVIRONMENT_TYPE IN ('DEV', 'SIT', 'UAT', 'PROD', 'SANDBOX', 'CUSTOM')),
    ENVIRONMENT_NAME            VARCHAR,
    GOVERNANCE                  VARCHAR NOT NULL DEFAULT 'STRICT'
        CHECK (GOVERNANCE IN ('STRICT',
            'RELAXED') AND NOT (ENVIRONMENT_TYPE='PROD' AND GOVERNANCE='RELAXED')),
    SCHEMA_CHECK_SCHEDULE       VARCHAR,
    SCHEMA_CHECK_ON_DEMAND_FLAG VARCHAR NOT NULL DEFAULT 'Y'
        CHECK (SCHEMA_CHECK_ON_DEMAND_FLAG IN ('Y', 'N')),
    ALLOWED_AUTO_RESTARTS       VARCHAR NOT NULL DEFAULT 'SCHEDULE|ALWAYS'
        CHECK (length(ALLOWED_AUTO_RESTARTS) > 0 AND ALLOWED_AUTO_RESTARTS NOT GLOB '*[^A-Z|]*'),
    CONSTRAINT ck_projects_code
        CHECK (PROJECT_CODE GLOB '[A-Za-z]*'
            AND PROJECT_CODE NOT GLOB '*[^A-Za-z0-9_]*'
            AND length(PROJECT_CODE) <= 128
            AND instr(PROJECT_CODE,
            char(0)) = 0)
);

CREATE UNIQUE INDEX ux_projects_code_identity ON CFG_PROJECTS (PROJECT_CODE);

-- A project's business calendars: weekend days and holidays its pipelines' schedules skip or move
-- past.
CREATE TABLE CFG_CALENDARS (
    CALENDAR_ID   INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_ID    BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    CALENDAR_CODE VARCHAR NOT NULL,
    CALENDAR_NAME VARCHAR,
    WEEKEND_DAYS  VARCHAR,
    ACTIVE_FLAG   VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY    VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT    TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00'),
    UPDATED_BY    VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT    TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00'),
    CONSTRAINT ck_calendars_active CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_calendars_code CHECK (length(CALENDAR_CODE) > 0)
);

CREATE UNIQUE INDEX ux_calendars_code ON CFG_CALENDARS (PROJECT_ID, CALENDAR_CODE);

-- One row per pipeline: its code, schedule, SLA, refresh type and generated-DAG settings.
CREATE TABLE CFG_PIPELINES (
    PIPELINE_ID                 INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_CODE               VARCHAR NOT NULL,
    PIPELINE_NAME               VARCHAR NOT NULL,
    DESCRIPTION                 VARCHAR,
    RUN_SCHEDULE                VARCHAR,
    SLA_HOURS                   NUMERIC,
    REFRESH_TYPE                VARCHAR NOT NULL,
    ACTIVE_FLAG                 VARCHAR NOT NULL DEFAULT 'Y',
    PIPELINE_PARAMETERS         VARCHAR,
    CREATED_BY                  VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT                  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY                  VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT                  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    SCHEDULE_TIMEZONE           VARCHAR,
    CATCHUP_FLAG                VARCHAR NOT NULL DEFAULT 'N'
        CONSTRAINT ck_schedule_catchup
        CHECK (CATCHUP_FLAG IN ('Y', 'N')),
    MAX_CATCHUP_RUNS            INTEGER NOT NULL DEFAULT 1
        CONSTRAINT ck_schedule_catchup_runs
        CHECK (MAX_CATCHUP_RUNS > 0 AND typeof(MAX_CATCHUP_RUNS) = 'integer'),
    OVERLAP_POLICY              VARCHAR NOT NULL DEFAULT 'SKIP'
        CONSTRAINT ck_schedule_overlap
        CHECK (OVERLAP_POLICY IN ('SKIP', 'QUEUE')),
    SCHEDULE_START_DATE         DATE,
    MAX_PARALLEL_TASKS          INTEGER NOT NULL DEFAULT 8 CHECK (MAX_PARALLEL_TASKS > 0),
    PRIORITY                    INTEGER NOT NULL DEFAULT 0,
    PROJECT_ID                  BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    BLOCK_ON_REPARSE_ERROR_FLAG VARCHAR NOT NULL DEFAULT 'N'
        CONSTRAINT ck_pipeline_block_reparse
        CHECK (BLOCK_ON_REPARSE_ERROR_FLAG IN ('Y', 'N')),
    START_CONDITION             VARCHAR,
    CONSUME_REPAIRS_FLAG        VARCHAR NOT NULL DEFAULT 'Y'
        CONSTRAINT ck_pipelines_consume_repairs
        CHECK (CONSUME_REPAIRS_FLAG IN ('Y', 'N')),
    CALENDAR_ID                 BIGINT REFERENCES CFG_CALENDARS(CALENDAR_ID),
    NON_BUSINESS_DAY_POLICY     VARCHAR NOT NULL DEFAULT 'SKIP'
        CHECK (NON_BUSINESS_DAY_POLICY IN ('SKIP', 'NEXT_BUSINESS_DAY')),
    STEWARDABLE_FLAG            VARCHAR NOT NULL DEFAULT 'N' CHECK (STEWARDABLE_FLAG IN ('Y','N')),
    -- What may start a pipeline on its own: SCHEDULE (its RUN_SCHEDULE, the default), run endings,
    -- or NONE.
    AUTO_RESTART_CONDITION      VARCHAR NOT NULL DEFAULT 'SCHEDULE'
        CHECK (length(AUTO_RESTART_CONDITION) > 0 AND AUTO_RESTART_CONDITION NOT GLOB '*[^A-Z|]*'),
    -- TASK (or NULL) commits each source position when its task succeeds; RUN holds them until
    -- the run ends SUCCESS or SKIPPED. validate refuses any other value.
    COMMIT_POSITIONS            VARCHAR NOT NULL DEFAULT 'TASK'
        CHECK (COMMIT_POSITIONS IN ('TASK', 'RUN')),
    CONSTRAINT ck_pipelines_code
        CHECK (PIPELINE_CODE GLOB '[A-Za-z]*'
            AND PIPELINE_CODE NOT GLOB '*[^A-Za-z0-9_]*'
            AND length(PIPELINE_CODE) <= 128
            AND instr(PIPELINE_CODE,
            char(0)) = 0),
    CONSTRAINT ck_pipelines_refresh_type CHECK (REFRESH_TYPE IN ('FULL', 'INCREMENTAL')),
    CONSTRAINT ck_pipelines_active_flag CHECK (ACTIVE_FLAG IN ('Y', 'N')),
    CONSTRAINT ck_pipelines_parameters_json
        CHECK (PIPELINE_PARAMETERS IS NULL OR json_valid(PIPELINE_PARAMETERS))
);

CREATE UNIQUE INDEX ux_pipelines_code_identity ON CFG_PIPELINES (PROJECT_ID,PIPELINE_CODE);
CREATE INDEX ix_pipelines_calendar ON CFG_PIPELINES (CALENDAR_ID) WHERE CALENDAR_ID IS NOT NULL;
CREATE INDEX ix_pipelines_stewardable
ON CFG_PIPELINES(PROJECT_ID, PIPELINE_CODE)
WHERE STEWARDABLE_FLAG='Y' AND ACTIVE_FLAG='Y';

-- The pipelines each pipeline's start condition names, one per row.
CREATE TABLE CFG_PIPELINE_DEPENDENCIES (
    PIPELINE_DEPENDENCY_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID            BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    DEPENDS_ON_PIPELINE_ID BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    ACTIVE_FLAG            VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY             VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT             TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY             VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT             TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT ck_pipedep_active_flag CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_pipedep_no_self_dep CHECK (PIPELINE_ID <> DEPENDS_ON_PIPELINE_ID)
);

CREATE UNIQUE INDEX ux_pipedep_edge_identity
ON CFG_PIPELINE_DEPENDENCIES (PIPELINE_ID, DEPENDS_ON_PIPELINE_ID);
CREATE INDEX ix_pipedep_depends_on ON CFG_PIPELINE_DEPENDENCIES (DEPENDS_ON_PIPELINE_ID);

-- The warehouse tables and views a project uses, and what it declares about each. The warehouse
-- decides their real structure.
CREATE TABLE CFG_TABLES (
    TABLE_ID                INTEGER PRIMARY KEY AUTOINCREMENT,
    CATALOG_NAME            VARCHAR,
    SCHEMA_NAME             VARCHAR NOT NULL,
    TABLE_NAME              VARCHAR NOT NULL,
    OBJECT_TYPE             VARCHAR,
    ACTIVE_FLAG             VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY              VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT              TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY              VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT              TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    PROJECT_ID              BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    -- Per-target auxiliary retention leaves business rows outside purge.
    REJECT_RETENTION_DAYS   INTEGER
        CHECK (REJECT_RETENTION_DAYS IS NULL
            OR (typeof(REJECT_RETENTION_DAYS)='integer'
                AND REJECT_RETENTION_DAYS BETWEEN 1
                AND 36500)),
    SNAPSHOT_RETENTION_DAYS INTEGER
        CHECK (SNAPSHOT_RETENTION_DAYS IS NULL
            OR (typeof(SNAPSHOT_RETENTION_DAYS)='integer'
                AND SNAPSHOT_RETENTION_DAYS BETWEEN 7
                AND 36500)),
    ORPHAN_RETENTION_DAYS   INTEGER
        CHECK (ORPHAN_RETENTION_DAYS IS NULL
            OR (typeof(ORPHAN_RETENTION_DAYS)='integer'
                AND ORPHAN_RETENTION_DAYS BETWEEN 7
                AND 36500)),
    DOCUMENTATION           VARCHAR,
    CONSTRAINT ck_tables_active CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_tables_catalog CHECK (CATALOG_NAME IS NULL OR length(CATALOG_NAME) > 0),
    CONSTRAINT ck_tables_schema CHECK (length(SCHEMA_NAME) > 0),
    CONSTRAINT ck_tables_name CHECK (length(TABLE_NAME) > 0),
    CONSTRAINT ck_tables_type CHECK (OBJECT_TYPE IS NULL OR OBJECT_TYPE IN ('TABLE','VIEW'))
);

CREATE UNIQUE INDEX ux_tables_catalog_identity
ON CFG_TABLES (PROJECT_ID, CATALOG_NAME, SCHEMA_NAME, TABLE_NAME)
WHERE CATALOG_NAME IS NOT NULL;
CREATE UNIQUE INDEX ux_tables_no_catalog_identity
ON CFG_TABLES (PROJECT_ID, SCHEMA_NAME, TABLE_NAME)
WHERE CATALOG_NAME IS NULL;
CREATE INDEX ix_cfg_tables_warehouse_object
ON CFG_TABLES(lower(SCHEMA_NAME), lower(TABLE_NAME), lower(CATALOG_NAME));

-- One row per task: its pipeline, its type and its run condition.
CREATE TABLE CFG_TASKS (
    TASK_ID            INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_CODE          VARCHAR NOT NULL,
    PIPELINE_ID        BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    TASK_TYPE          VARCHAR NOT NULL,
    RUN_CONDITION      VARCHAR,
    ACTIVE_FLAG        VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY         VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT         TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY         VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT         TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    TARGET_TABLE_ID    BIGINT REFERENCES CFG_TABLES(TABLE_ID),
    TARGET_ACTIVE_FLAG VARCHAR NOT NULL DEFAULT 'Y'
        CONSTRAINT ck_tasks_target_active
        CHECK (TARGET_ACTIVE_FLAG IN ('Y', 'N')),
    CONSTRAINT ck_tasks_code
        CHECK (TASK_CODE GLOB '[A-Za-z]*'
            AND TASK_CODE NOT GLOB '*[^A-Za-z0-9_]*'
            AND length(TASK_CODE) <= 128
            AND instr(TASK_CODE,
            char(0)) = 0),
    CONSTRAINT ck_tasks_task_type
        CHECK (TASK_TYPE IN ('PYTHON',
            'SQL',
            'SQL_SCRIPT',
            'BUSINESS_RULES',
            'ALERT',
            'EVENT_WAIT',
            'RUN_PIPELINE',
            'FILE_VALIDATION')),
    CONSTRAINT ck_tasks_active_flag CHECK (ACTIVE_FLAG IN ('Y','N'))
);

CREATE INDEX ix_tasks_target ON CFG_TASKS (TARGET_TABLE_ID) WHERE TARGET_TABLE_ID IS NOT NULL;
CREATE UNIQUE INDEX ux_tasks_code_identity ON CFG_TASKS (PIPELINE_ID, TASK_CODE);

-- The tasks each task's run condition names, in its own pipeline or, with DEPENDS_ON_PIPELINE_ID,
-- in another.
CREATE TABLE CFG_TASK_DEPENDENCIES (
    TASK_DEPENDENCY_ID     INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID            BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    TASK_ID                BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    DEPENDS_ON_PIPELINE_ID BIGINT REFERENCES CFG_PIPELINES(PIPELINE_ID),
    DEPENDS_ON_TASK_ID     BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    ACTIVE_FLAG            VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY             VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT             TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY             VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT             TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT ck_taskdep_active_flag CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_taskdep_no_self_dep
        CHECK (NOT (TASK_ID = DEPENDS_ON_TASK_ID AND PIPELINE_ID = DEPENDS_ON_PIPELINE_ID))
);

CREATE UNIQUE INDEX ux_taskdep_edge_identity ON CFG_TASK_DEPENDENCIES (TASK_ID, DEPENDS_ON_TASK_ID);
CREATE INDEX ix_taskdep_depends_on ON CFG_TASK_DEPENDENCIES (DEPENDS_ON_TASK_ID);

-- A task's settings, as name and value rows; each handler reads its own names.
CREATE TABLE CFG_TASK_PARAMETERS (
    TASK_PARAMETER_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_ID           BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    PARAMETER_NAME    VARCHAR NOT NULL,
    PARAMETER_VALUE   VARCHAR,
    ACTIVE_FLAG       VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY        VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT        TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY        VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT        TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT ck_taskparameters_target CHECK (upper(trim(PARAMETER_NAME)) <> 'TARGET_OBJECT'),
    CONSTRAINT ck_taskparameters_active_flag CHECK (ACTIVE_FLAG IN ('Y','N'))
);

CREATE UNIQUE INDEX ux_taskparameters_name_identity
ON CFG_TASK_PARAMETERS (TASK_ID, PARAMETER_NAME);

-- A BUSINESS_RULES task's rules: a correlated SELECT that finds rows of the referenced target that
-- break it, and what a failing row gets flagged as.
CREATE TABLE CFG_BUSINESS_RULES (
    BUSINESS_RULE_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    RULE_NAME        VARCHAR NOT NULL,
    PIPELINE_ID      BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    TASK_ID          BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    RULE_SQL         VARCHAR NOT NULL,
    RULE_TYPE        VARCHAR NOT NULL,
    RULE_KEY_COLUMN  VARCHAR,
    WAVE_NUMBER      BIGINT NOT NULL,
    ACTIVE_FLAG      VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT       TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT       TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    TARGET_TABLE_ID  BIGINT NOT NULL REFERENCES CFG_TABLES(TABLE_ID),
    RULE_LEVEL       VARCHAR NOT NULL DEFAULT 'ROW',
    CONSTRAINT ck_br_level CHECK (RULE_LEVEL IN ('ROW','TABLE')),
    CONSTRAINT ck_br_level_key
        CHECK ((RULE_LEVEL='ROW' AND NULLIF(trim(RULE_KEY_COLUMN),
            '') IS NOT NULL)
                OR (RULE_LEVEL='TABLE'
                    AND (RULE_KEY_COLUMN IS NULL OR RULE_KEY_COLUMN='')
                    AND RULE_TYPE<>'INCOMPLETE')),
    CONSTRAINT ck_br_type CHECK (RULE_TYPE IN ('INCOMPLETE','REJECT','REPORT')),
    CONSTRAINT ck_br_active_flag CHECK (ACTIVE_FLAG IN ('Y','N'))
);

CREATE UNIQUE INDEX ux_br_name_identity ON CFG_BUSINESS_RULES (TASK_ID, RULE_NAME);
CREATE INDEX ix_br_pipeline ON CFG_BUSINESS_RULES (PIPELINE_ID);

-- Every published version of a project, and where its files are stored.
CREATE TABLE AUD_PROJECT_BUNDLES (
    BUNDLE_ID                 VARCHAR PRIMARY KEY,
    MANIFEST                  VARCHAR NOT NULL,
    CREATED_BY                VARCHAR NOT NULL,
    CREATED_AT                TIMESTAMP NOT NULL,
    PROJECT_ID                BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    CONNECTIONS_SHA256        VARCHAR NOT NULL DEFAULT
        '0000000000000000000000000000000000000000000000000000000000000000'
        ,
    CONNECTIONS_APPROVED_FLAG VARCHAR NOT NULL DEFAULT 'N'
        CHECK (CONNECTIONS_APPROVED_FLAG IN ('Y', 'N')),
    MAX_WAREHOUSE_QUERIES     INTEGER
        CHECK (MAX_WAREHOUSE_QUERIES IS NULL OR MAX_WAREHOUSE_QUERIES > 0),
    PUBLISHED_PART            VARCHAR NOT NULL DEFAULT 'BOTH'
        CHECK (PUBLISHED_PART IN ('BOTH', 'CODE', 'CONNECTOR'))
);

CREATE INDEX ix_project_bundles_latest
ON AUD_PROJECT_BUNDLES (PROJECT_ID, CREATED_AT DESC, BUNDLE_ID DESC);
CREATE INDEX ix_project_bundle_age ON AUD_PROJECT_BUNDLES(PROJECT_ID,CREATED_AT,BUNDLE_ID);

-- One row per task per run, updated by each attempt: the latest attempt's status, counts,
-- message and log tail.
CREATE TABLE AUD_TASK_RUNS (
    TASK_RUN_ID        INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_ID            BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    PIPELINE_RUN_ID    BIGINT NOT NULL REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    STARTED_AT         TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    ENDED_AT           TIMESTAMP,
    STATUS             VARCHAR NOT NULL,
    SOURCE_COUNT       BIGINT,
    INSERT_COUNT       BIGINT,
    UPDATE_COUNT       BIGINT,
    DELETE_COUNT       BIGINT,
    ERROR_MESSAGE      VARCHAR,
    LOG_SUMMARY        VARCHAR,
    ATTEMPT_COUNT      INTEGER NOT NULL DEFAULT 1,
    ROWS_WRITTEN       BIGINT,
    REJECT_COUNT       BIGINT,
    WATERMARK_FROM     VARCHAR,
    WATERMARK_TO       VARCHAR,
    TRIGGER_GENERATION INTEGER NOT NULL DEFAULT 0 CHECK (TRIGGER_GENERATION >= 0),
    ROW_CHANGED_AT     TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    DUPLICATE_COUNT    BIGINT,
    TASK_RUN_LABEL     VARCHAR NOT NULL DEFAULT '',
    CONSTRAINT ck_task_run_status
        CHECK (STATUS IN ('IN_PROGRESS', 'SUCCESS', 'FAILED', 'SKIPPED', 'CANCELLED'))
);

CREATE UNIQUE INDEX ux_task_run_one_per_pipeline_run ON AUD_TASK_RUNS (TASK_ID, PIPELINE_RUN_ID);
CREATE INDEX ix_task_run_pipeline_run ON AUD_TASK_RUNS (PIPELINE_RUN_ID);
CREATE INDEX ix_catalog_task_runs ON AUD_TASK_RUNS (TASK_ID, TASK_RUN_ID DESC);

-- One row per pipeline run: its status, when it ran, whether it met its SLA, the date it ran
-- as of (RUN_DATE, the SQL tasks' $$run_date), and whether it was part of a backfill.
CREATE TABLE AUD_PIPELINE_RUNS (
    PIPELINE_RUN_ID          INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID              BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    STARTED_AT               TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    ENDED_AT                 TIMESTAMP,
    STATUS                   VARCHAR NOT NULL,
    SLA_STATUS               VARCHAR,
    RUN_DATE                 DATE,
    BACKFILL_FLAG            VARCHAR NOT NULL DEFAULT 'N',
    RUN_KEY                  VARCHAR NOT NULL DEFAULT ('manual:' || lower(hex(randomblob(16)))),
    TRIGGER_TYPE             VARCHAR NOT NULL DEFAULT 'MANUAL',
    LEASE_OWNER_ID           VARCHAR,
    LEASE_EXPIRES_AT         TIMESTAMP,
    OUTPUT_REVISION          INTEGER NOT NULL DEFAULT 1,
    STARTED_BY               VARCHAR DEFAULT (etl_craft_actor()),
    STARTED_BY_TYPE          VARCHAR DEFAULT (etl_craft_actor_kind())
        CONSTRAINT ck_aud_pipeline_runs_started_by_type
        CHECK (STARTED_BY_TYPE IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    ENDED_BY                 VARCHAR,
    ENDED_BY_TYPE            VARCHAR
        CONSTRAINT ck_aud_pipeline_runs_ended_by_type
        CHECK (ENDED_BY_TYPE IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    REPAIR_PENDING_FLAG      VARCHAR NOT NULL DEFAULT 'N'
        CONSTRAINT ck_run_repair_pending
        CHECK (REPAIR_PENDING_FLAG IN ('Y', 'N')),
    TASK_SELECTION           VARCHAR,
    EXCLUSIVE_FLAG           VARCHAR NOT NULL DEFAULT 'Y'
        CONSTRAINT ck_run_exclusive
        CHECK (EXCLUSIVE_FLAG IN ('Y', 'N') AND (EXCLUSIVE_FLAG='Y' OR TASK_SELECTION IS NOT NULL)),
    TRIGGERED_BY_TASK_RUN_ID BIGINT REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    SSO_GROUP_IDS            VARCHAR NOT NULL DEFAULT '[]',
    BUNDLE_ID                VARCHAR REFERENCES AUD_PROJECT_BUNDLES(BUNDLE_ID),
    METADATA_VERSION         VARCHAR,
    METADATA_SNAPSHOT        VARCHAR,
    ROW_CHANGED_AT           TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    SLA_BREACHED_AT          TIMESTAMP,
    RUN_LABEL                VARCHAR NOT NULL DEFAULT '',
    FULL_REFRESH_FLAG        VARCHAR NOT NULL DEFAULT 'N'
        CONSTRAINT ck_run_full_refresh
        CHECK (FULL_REFRESH_FLAG IN ('Y', 'N')),
    FULL_REFRESH_PLAN        VARCHAR
        CONSTRAINT ck_run_full_refresh_plan
        CHECK ((FULL_REFRESH_FLAG = 'Y') = (FULL_REFRESH_PLAN IS NOT NULL)),
    CONSTRAINT ck_pipeline_run_trigger_type
        CHECK (TRIGGER_TYPE IN ('SCHEDULE',
            'MANUAL',
            'BACKFILL',
            'ORCHESTRATOR',
            'STAND_IN',
            'PIPELINE_TASK',
            'RESTART')),
    CONSTRAINT ck_pipeline_run_backfill CHECK (BACKFILL_FLAG IN ('Y','N')),
    CONSTRAINT ck_pipeline_run_status
        CHECK (STATUS IN ('QUEUED', 'IN_PROGRESS', 'SUCCESS', 'FAILED', 'SKIPPED', 'CANCELLED')),
    CONSTRAINT ck_pipeline_run_sla_status CHECK (SLA_STATUS IN ('MET','BREACHED'))
);

CREATE UNIQUE INDEX ux_pipeline_run_one_active
ON AUD_PIPELINE_RUNS (PIPELINE_ID)
WHERE STATUS = 'IN_PROGRESS' AND EXCLUSIVE_FLAG='Y';
CREATE INDEX ix_catalog_pipeline_runs ON AUD_PIPELINE_RUNS (PIPELINE_ID, PIPELINE_RUN_ID DESC);
CREATE UNIQUE INDEX ux_pipeline_run_key ON AUD_PIPELINE_RUNS (PIPELINE_ID, RUN_KEY);
CREATE INDEX ix_run_trigger_task ON AUD_PIPELINE_RUNS (TRIGGERED_BY_TASK_RUN_ID);
CREATE INDEX ix_pipeline_schedule_key
ON AUD_PIPELINE_RUNS (PIPELINE_ID, RUN_KEY)
WHERE TRIGGER_TYPE = 'SCHEDULE';
-- Scheduled keys sort by their UTC instant, byte-wise: Monitor reads a window across pipelines.
CREATE INDEX ix_schedule_run_keys
ON AUD_PIPELINE_RUNS (RUN_KEY)
WHERE TRIGGER_TYPE = 'SCHEDULE';
CREATE INDEX ix_pipeline_runs_pending
ON AUD_PIPELINE_RUNS (PIPELINE_ID, PIPELINE_RUN_ID)
WHERE STATUS IN ('QUEUED', 'IN_PROGRESS');
CREATE INDEX ix_pipeline_runs_retention ON AUD_PIPELINE_RUNS (PIPELINE_ID, STARTED_AT);
CREATE INDEX ix_metrics_runs
ON AUD_PIPELINE_RUNS (STATUS, PIPELINE_ID, PIPELINE_RUN_ID)
WHERE STATUS IN ('QUEUED', 'IN_PROGRESS');
CREATE INDEX ix_pipeline_run_bundle ON AUD_PIPELINE_RUNS(BUNDLE_ID);
CREATE INDEX ix_project_health_runs_end
ON AUD_PIPELINE_RUNS (ENDED_AT, PIPELINE_ID)
WHERE ENDED_AT IS NOT NULL;
CREATE INDEX ix_project_health_running
ON AUD_PIPELINE_RUNS (PIPELINE_ID)
WHERE STATUS='IN_PROGRESS';
CREATE INDEX ix_seed_successful_runs
ON AUD_PIPELINE_RUNS(ENDED_AT, PIPELINE_RUN_ID)
WHERE STATUS='SUCCESS' AND ENDED_AT IS NOT NULL;
CREATE INDEX ix_alert_source_failure
ON AUD_PIPELINE_RUNS(PIPELINE_ID, PIPELINE_RUN_ID)
WHERE STATUS='FAILED';
CREATE INDEX ix_alert_source_sla
ON AUD_PIPELINE_RUNS(PIPELINE_ID, PIPELINE_RUN_ID)
WHERE SLA_STATUS='BREACHED';

-- Every change an operator made to a run: a task or a run marked, a stand-in run recorded, a run
-- cancelled or reopened, a task reset to run again or run again, a task run without its
-- dependencies, and a dependency gate bypassed. TASK_ID is NULL for a change to the run.
-- FROM_STATUS and PREVIOUS_MESSAGE keep what the row held before, so nothing is erased;
-- TO_STATUS is NULL for a task reset to not run yet.
CREATE TABLE AUD_RUN_INTERVENTIONS (
    INTERVENTION_ID   INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID       BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    PIPELINE_RUN_ID   BIGINT NOT NULL REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    TASK_ID           BIGINT REFERENCES CFG_TASKS(TASK_ID),
    ACTION            VARCHAR NOT NULL,
    FROM_STATUS       VARCHAR,
    TO_STATUS         VARCHAR,
    ROWS_WRITTEN      BIGINT,
    PREVIOUS_MESSAGE  VARCHAR,
    REASON            VARCHAR NOT NULL,
    REQUESTED_BY      VARCHAR NOT NULL,
    REQUESTED_AT      TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    REQUESTED_BY_TYPE VARCHAR DEFAULT (etl_craft_actor_kind())
        CONSTRAINT ck_aud_run_interventions_requested_by_type
        CHECK (REQUESTED_BY_TYPE IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    ITEM_KEY          VARCHAR,
    CONSTRAINT ck_intervention_action
        CHECK (ACTION IN ('MARK',
            'NEW_RUN',
            'CANCEL',
            'REOPEN',
            'RESET',
            'GATE_BYPASS',
            'IGNORE_DEPENDENCIES',
            'RERUN',
            'PAUSE_ADMISSION',
            'PAUSE_APPLIED',
            'WINDOW_RELEASED'))
);

CREATE INDEX ix_run_interventions_run ON AUD_RUN_INTERVENTIONS (PIPELINE_RUN_ID);
CREATE INDEX ix_interventions_pipeline_run ON AUD_RUN_INTERVENTIONS (PIPELINE_ID, PIPELINE_RUN_ID);
CREATE INDEX ix_pause_references
ON AUD_RUN_INTERVENTIONS (ITEM_KEY)
WHERE ACTION IN ('PAUSE_ADMISSION', 'PAUSE_APPLIED');
CREATE INDEX ix_seed_reopened_runs
ON AUD_RUN_INTERVENTIONS(REQUESTED_AT, PIPELINE_RUN_ID)
WHERE ACTION='REOPEN' AND TASK_ID IS NULL AND FROM_STATUS='SUCCESS';

-- Each time a pipeline was paused: while a pause has no RESUMED_AT, `run` starts nothing of the
-- pipeline, and a run in progress starts no more tasks until the pipeline is resumed.
CREATE TABLE AUD_PAUSES (
    PIPELINE_PAUSE_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID       BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    PAUSED_AT         TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    PAUSED_BY         VARCHAR NOT NULL,
    REASON            VARCHAR NOT NULL,
    RESUMED_AT        TIMESTAMP,
    RESUMED_BY        VARCHAR,
    RESUME_REASON     VARCHAR,
    PAUSED_BY_TYPE    VARCHAR DEFAULT (etl_craft_actor_kind())
        CONSTRAINT ck_aud_pauses_paused_by_type
        CHECK (PAUSED_BY_TYPE IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    RESUMED_BY_TYPE   VARCHAR
        CONSTRAINT ck_aud_pauses_resumed_by_type
        CHECK (RESUMED_BY_TYPE IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    ROW_CHANGED_AT    TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    TASK_ID           BIGINT REFERENCES CFG_TASKS(TASK_ID),
    OUTCOME           VARCHAR,
    EXPIRES_AT        TIMESTAMP,
    ACTIVE_RUNS       VARCHAR,
    CONSTRAINT ck_pause_scope
        CHECK ((TASK_ID IS NULL
            AND OUTCOME IS NULL
            AND ACTIVE_RUNS IS NOT NULL
            AND ACTIVE_RUNS IN ('DRAIN',
            'FINISH'))
                OR (TASK_ID IS NOT NULL
                    AND ACTIVE_RUNS IS NULL
                    AND OUTCOME IS NOT NULL
                    AND OUTCOME IN ('SUCCESS',
            'FAILED',
            'SKIPPED')))
);

CREATE UNIQUE INDEX ux_pipeline_pauses_open
ON AUD_PAUSES (PIPELINE_ID)
WHERE RESUMED_AT IS NULL AND TASK_ID IS NULL;
CREATE UNIQUE INDEX ux_task_pauses_open
ON AUD_PAUSES (TASK_ID)
WHERE RESUMED_AT IS NULL AND TASK_ID IS NOT NULL;
CREATE INDEX ix_task_pauses_versions ON AUD_PAUSES (TASK_ID,PIPELINE_PAUSE_ID);
CREATE INDEX ix_pause_identity_text ON AUD_PAUSES ((CAST(PIPELINE_PAUSE_ID AS varchar)));
CREATE INDEX ix_pause_history ON AUD_PAUSES (PIPELINE_ID,RESUMED_AT DESC);
CREATE INDEX ix_pipeline_pause_resume
ON AUD_PAUSES (PIPELINE_ID, RESUMED_AT DESC)
WHERE TASK_ID IS NULL AND RESUMED_AT IS NOT NULL;
CREATE INDEX ix_pause_retention
ON AUD_PAUSES (COALESCE(RESUMED_AT, EXPIRES_AT), PIPELINE_PAUSE_ID);

-- One row per business rule per task run: whether the rule ran, and how long it took.
CREATE TABLE AUD_BUSINESS_RULE_RUNS (
    BUSINESS_RULE_RUN_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    BUSINESS_RULE_ID     BIGINT NOT NULL REFERENCES CFG_BUSINESS_RULES(BUSINESS_RULE_ID),
    TASK_RUN_ID          BIGINT NOT NULL REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    STARTED_AT           TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    ENDED_AT             TIMESTAMP,
    STATUS               VARCHAR NOT NULL,
    ROW_CHANGED_AT       TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    PASSED_FLAG          VARCHAR CHECK (PASSED_FLAG IN ('Y','N')),
    OBSERVED             VARCHAR CHECK (length(OBSERVED)<=4096),
    DETAIL               VARCHAR CHECK (length(DETAIL)<=4096),
    CONSTRAINT ck_br_run_status CHECK (STATUS IN ('IN_PROGRESS','SUCCESS','FAILED','SKIPPED'))
);

CREATE UNIQUE INDEX ux_br_run_one_per_task_run
ON AUD_BUSINESS_RULE_RUNS (BUSINESS_RULE_ID, TASK_RUN_ID);
CREATE INDEX ix_rule_runs_task_run ON AUD_BUSINESS_RULE_RUNS (TASK_RUN_ID);
CREATE INDEX ix_rule_runs_in_progress
ON AUD_BUSINESS_RULE_RUNS (TASK_RUN_ID)
WHERE STATUS='IN_PROGRESS';

-- The rows each rule flagged, by key; a flag is cleared (ACTIVE_FLAG 'N') once its row passes.
CREATE TABLE AUD_BUSINESS_RULE_FLAGS (
    BUSINESS_RULE_FLAG_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    BUSINESS_RULE_RUN_ID  BIGINT NOT NULL
        REFERENCES AUD_BUSINESS_RULE_RUNS(BUSINESS_RULE_RUN_ID),
    BUSINESS_RULE_ID      BIGINT NOT NULL REFERENCES CFG_BUSINESS_RULES(BUSINESS_RULE_ID),
    FLAGGED_KEY           VARCHAR NOT NULL,
    STATUS                VARCHAR NOT NULL,
    ACTIVE_FLAG           VARCHAR NOT NULL DEFAULT 'Y',
    STARTED_AT            TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    ENDED_AT              TIMESTAMP,
    TARGET_CATALOG_NAME   VARCHAR,
    TARGET_SCHEMA_NAME    VARCHAR NOT NULL,
    TARGET_TABLE_NAME     VARCHAR NOT NULL,
    ROW_CHANGED_AT        TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CONSTRAINT ck_brresults_status CHECK (STATUS IN ('INCOMPLETE','REJECT','REPORT')),
    CONSTRAINT ck_brresults_active_flag CHECK (ACTIVE_FLAG IN ('Y','N'))
);

CREATE INDEX ix_brresults_run ON AUD_BUSINESS_RULE_FLAGS (BUSINESS_RULE_RUN_ID);
CREATE INDEX ix_brresults_rule ON AUD_BUSINESS_RULE_FLAGS (BUSINESS_RULE_ID);
CREATE UNIQUE INDEX ux_brresults_active_key
ON AUD_BUSINESS_RULE_FLAGS (BUSINESS_RULE_ID, FLAGGED_KEY)
WHERE ACTIVE_FLAG = 'Y';

-- Where each incremental Python script got to: the offset it reads from next.
CREATE TABLE SYS_TASK_OFFSETS (
    TASK_ID             BIGINT PRIMARY KEY REFERENCES CFG_TASKS(TASK_ID),
    OFFSET_TYPE         VARCHAR NOT NULL,
    OFFSET_VALUE        VARCHAR,
    OFFSET_SAVED_AT     TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    ROW_CHANGED_AT      TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    PENDING_TASK_RUN_ID BIGINT REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    PENDING_UPPER_BOUND TIMESTAMP
        CONSTRAINT ck_offset_pending
        CHECK ( (PENDING_TASK_RUN_ID IS NULL AND PENDING_UPPER_BOUND IS NULL)
            OR (PENDING_TASK_RUN_ID IS NOT NULL
                AND PENDING_UPPER_BOUND IS NOT NULL
                AND OFFSET_TYPE='TIMESTAMP') ),
    CONSTRAINT ck_offset_type CHECK (OFFSET_TYPE IN ('NUMBER','TEXT','TIMESTAMP','PARTITIONS'))
);

CREATE INDEX ix_offset_pending_owner
ON SYS_TASK_OFFSETS (PENDING_TASK_RUN_ID)
WHERE PENDING_TASK_RUN_ID IS NOT NULL;
CREATE INDEX ix_offset_clock ON SYS_TASK_OFFSETS (OFFSET_SAVED_AT);
CREATE INDEX ix_offset_pending_clock ON SYS_TASK_OFFSETS (PENDING_UPPER_BOUND);

-- The last schedule tick a pipeline skipped because its run was still active: no run row is kept.
CREATE TABLE SYS_SCHEDULE_CURSORS (
    PIPELINE_ID    BIGINT PRIMARY KEY REFERENCES CFG_PIPELINES(PIPELINE_ID),
    LAST_TICK_KEY  VARCHAR NOT NULL,
    ROW_CHANGED_AT TIMESTAMP NOT NULL
);

-- Column lineage traced from each SQL task's SELECT, stored by a hash of what it depends on.
CREATE TABLE SYS_LINEAGE_CACHE (
    COLUMN_LINEAGE_ID   INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_ID             BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    SOURCE_SQL_HASH     VARCHAR NOT NULL,
    TARGET_CATALOG_NAME VARCHAR,
    TARGET_SCHEMA_NAME  VARCHAR NOT NULL,
    TARGET_TABLE_NAME   VARCHAR NOT NULL,
    TARGET_COLUMN       VARCHAR NOT NULL,
    SOURCE_CATALOG_NAME VARCHAR,
    SOURCE_SCHEMA_NAME  VARCHAR,
    SOURCE_TABLE_NAME   VARCHAR,
    SOURCE_COLUMN       VARCHAR,
    TRANSFORMATION      VARCHAR,
    COMPUTED_AT         TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00')
);

CREATE INDEX ix_column_lineage_task ON SYS_LINEAGE_CACHE (TASK_ID, SOURCE_SQL_HASH);
CREATE INDEX ix_column_lineage_target
ON SYS_LINEAGE_CACHE (TARGET_CATALOG_NAME, TARGET_SCHEMA_NAME, TARGET_TABLE_NAME, TARGET_COLUMN);
CREATE INDEX ix_column_lineage_source
ON SYS_LINEAGE_CACHE (SOURCE_CATALOG_NAME, SOURCE_SCHEMA_NAME, SOURCE_TABLE_NAME, SOURCE_COLUMN);

-- Every version of a table's lineage, and when it applied.
CREATE TABLE AUD_LINEAGE_VERSIONS (
    LINEAGE_VERSION_ID  INTEGER PRIMARY KEY AUTOINCREMENT,
    TARGET_CATALOG_NAME VARCHAR,
    TARGET_SCHEMA_NAME  VARCHAR NOT NULL,
    TARGET_TABLE_NAME   VARCHAR NOT NULL,
    VERSION_NUMBER      INTEGER NOT NULL CHECK (VERSION_NUMBER > 0),
    EDGES_HASH          VARCHAR NOT NULL,
    VALID_FROM          TIMESTAMP NOT NULL,
    VALID_TO            TIMESTAMP NOT NULL,
    CURRENT_FLAG        VARCHAR NOT NULL CHECK (CURRENT_FLAG IN ('Y','N')),
    PROJECT_ID          BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    ROW_CHANGED_AT      TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CHECK (VALID_TO >= VALID_FROM)
);

CREATE UNIQUE INDEX ux_lineage_version_number
ON AUD_LINEAGE_VERSIONS (PROJECT_ID,
    COALESCE(TARGET_CATALOG_NAME, ''),
    TARGET_SCHEMA_NAME,
    TARGET_TABLE_NAME,
    VERSION_NUMBER);
CREATE UNIQUE INDEX ux_lineage_version_current
ON AUD_LINEAGE_VERSIONS (PROJECT_ID,
    COALESCE(TARGET_CATALOG_NAME, ''),
    TARGET_SCHEMA_NAME,
    TARGET_TABLE_NAME)
WHERE CURRENT_FLAG='Y';

-- The source columns and writing tasks of each lineage version.
CREATE TABLE AUD_LINEAGE_VERSION_EDGES (
    LINEAGE_VERSION_EDGE_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    LINEAGE_VERSION_ID      BIGINT NOT NULL REFERENCES AUD_LINEAGE_VERSIONS(LINEAGE_VERSION_ID),
    TASK_ID                 BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    TARGET_COLUMN           VARCHAR NOT NULL,
    SOURCE_CATALOG_NAME     VARCHAR,
    SOURCE_SCHEMA_NAME      VARCHAR,
    SOURCE_TABLE_NAME       VARCHAR,
    SOURCE_COLUMN           VARCHAR,
    TRANSFORMATION          VARCHAR
);

CREATE INDEX ix_lineage_version_edges ON AUD_LINEAGE_VERSION_EDGES (LINEAGE_VERSION_ID);

-- The URL the catalog site is published at, one row per URL: the latest is current. A publish
-- that is given another URL fails unless told to accept it, so shared links keep working.
CREATE TABLE AUD_DOCS_PUBLICATIONS (
    DOCS_PUBLICATION_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    PUBLISHED_URL       VARCHAR NOT NULL,
    FIRST_PUBLISHED_AT  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    LAST_PUBLISHED_AT   TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    PROJECT_ID          BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    ROW_CHANGED_AT      TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- The versions of each task's DOCUMENTATION, one row per change.
CREATE TABLE AUD_TASK_DOCUMENTATION_VERSIONS (
    TASK_DOCUMENTATION_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_ID               BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    VERSION_NUMBER        INTEGER NOT NULL,
    DOCUMENTATION_HASH    VARCHAR NOT NULL,
    DOCUMENTATION         VARCHAR NOT NULL,
    RECORDED_AT           TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT ux_task_documentation_version UNIQUE (TASK_ID, VERSION_NUMBER)
);

CREATE INDEX ix_task_documentation_task ON AUD_TASK_DOCUMENTATION_VERSIONS (TASK_ID,
    VERSION_NUMBER DESC);

-- Every upstream run a downstream consumed, one row each, never updated: for a dependency on a
-- pipeline, the downstream run and the upstream run; for a dependency on another pipeline's task,
-- the downstream task and the upstream task run. A dependency's latest row is what it last
-- consumed: an upstream run satisfies it only when it is newer than that one. PIPELINE_RUN_ID is
-- NULL on the rows carried over from the trackers this table replaced.
CREATE TABLE AUD_CONSUMED_RUNS (
    CONSUMED_RUN_ID          INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_DEPENDENCY_ID   BIGINT REFERENCES CFG_PIPELINE_DEPENDENCIES(PIPELINE_DEPENDENCY_ID),
    TASK_DEPENDENCY_ID       BIGINT REFERENCES CFG_TASK_DEPENDENCIES(TASK_DEPENDENCY_ID),
    PIPELINE_ID              BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    PIPELINE_RUN_ID          BIGINT REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    TASK_ID                  BIGINT REFERENCES CFG_TASKS(TASK_ID),
    DEPENDS_ON_PIPELINE_ID   BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    CONSUMED_PIPELINE_RUN_ID BIGINT NOT NULL REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    CONSUMED_TASK_RUN_ID     BIGINT REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    CONSUMED_AT              TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSUMED_REVISION        INTEGER NOT NULL DEFAULT 1,
    CONSTRAINT ck_consumed_runs_one_dependency
        CHECK ( (PIPELINE_DEPENDENCY_ID IS NULL) <> (TASK_DEPENDENCY_ID IS NULL) )
);

CREATE INDEX ix_consumed_runs_pipeline_dependency
ON AUD_CONSUMED_RUNS (PIPELINE_DEPENDENCY_ID, CONSUMED_RUN_ID);
CREATE INDEX ix_consumed_runs_task_dependency
ON AUD_CONSUMED_RUNS (TASK_DEPENDENCY_ID, CONSUMED_RUN_ID);
CREATE INDEX ix_consumed_runs_run ON AUD_CONSUMED_RUNS (PIPELINE_RUN_ID);
CREATE INDEX ix_consumed_runs_upstream_run ON AUD_CONSUMED_RUNS (CONSUMED_PIPELINE_RUN_ID);
CREATE INDEX ix_consumed_runs_upstream_task
ON AUD_CONSUMED_RUNS (CONSUMED_TASK_RUN_ID)
WHERE CONSUMED_TASK_RUN_ID IS NOT NULL;
CREATE INDEX ix_consumed_runs_retention ON AUD_CONSUMED_RUNS (CONSUMED_AT);
CREATE INDEX ix_consumed_task_retention ON AUD_CONSUMED_RUNS (CONSUMED_TASK_RUN_ID);
CREATE INDEX ix_consumed_run_retention ON AUD_CONSUMED_RUNS (CONSUMED_PIPELINE_RUN_ID);

-- Every migration applied, from etl-craft (ENGINE) and from the project (PROJECT), with its
-- checksum.
CREATE TABLE AUD_MIGRATIONS (
    SOURCE     VARCHAR NOT NULL,
    VERSION    VARCHAR NOT NULL,
    CHECKSUM   VARCHAR NOT NULL,
    APPLIED_AT TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00'),
    PROJECT_ID BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    CONSTRAINT pk_aud_migrations PRIMARY KEY (SOURCE,PROJECT_ID,VERSION),
    CONSTRAINT ck_aud_migrations_source CHECK (SOURCE IN ('ENGINE','PROJECT')),
    CONSTRAINT ck_aud_migrations_checksum
        CHECK (length(CHECKSUM)=64 AND CHECKSUM NOT GLOB '*[^0-9a-f]*'),
    CONSTRAINT ck_aud_migrations_engine_scope CHECK (SOURCE='PROJECT' OR PROJECT_ID=1)
);

-- One row per attempt of a task run, with the dependencies judged when it started.
CREATE TABLE AUD_TASK_ATTEMPTS (
    ATTEMPT_ID                INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_RUN_ID               BIGINT NOT NULL REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    ATTEMPT_NUMBER            INTEGER NOT NULL,
    STATUS                    VARCHAR NOT NULL,
    LEASE_OWNER_ID            VARCHAR,
    LEASE_EXPIRES_AT          TIMESTAMP,
    HEARTBEAT_AT              TIMESTAMP,
    QUEUED_AT                 TIMESTAMP,
    CLAIMED_AT                TIMESTAMP,
    STARTED_AT                TIMESTAMP,
    ENDED_AT                  TIMESTAMP,
    HOST                      VARCHAR,
    PROCESS_ID                INTEGER,
    PROCESS_BIRTH             VARCHAR,
    EXIT_CODE                 INTEGER,
    SOURCE_COUNT              BIGINT,
    INSERT_COUNT              BIGINT,
    UPDATE_COUNT              BIGINT,
    DELETE_COUNT              BIGINT,
    ROWS_WRITTEN              BIGINT,
    ERROR_MESSAGE             VARCHAR,
    LOG_SUMMARY               VARCHAR,
    LOG_PATH                  VARCHAR,
    REQUESTED_BY              VARCHAR DEFAULT (etl_craft_actor()),
    REQUESTED_BY_TYPE         VARCHAR DEFAULT (etl_craft_actor_kind())
        CONSTRAINT ck_aud_task_attempts_requested_by_type
        CHECK (REQUESTED_BY_TYPE IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    RETRY_NOT_BEFORE          TIMESTAMP,
    RETRYABLE_FLAG            VARCHAR NOT NULL DEFAULT 'Y' CHECK (RETRYABLE_FLAG IN ('Y', 'N')),
    REJECT_COUNT              BIGINT,
    WATERMARK_FROM            VARCHAR,
    WATERMARK_TO              VARCHAR,
    FAILURE_CLASS             VARCHAR
        CHECK (FAILURE_CLASS IN ('TRANSIENT', 'PERMANENT', 'UNKNOWN')),
    FAILURE_SOURCE            VARCHAR,
    FAILURE_CODE              VARCHAR,
    FIRST_ERROR_SEQUENCE      BIGINT,
    FIRST_ERROR_OFFSET        BIGINT,
    FIRST_ERROR_LINE          BIGINT,
    FIRST_ERROR_STEP          VARCHAR,
    FIRST_ERROR_CLASS         VARCHAR,
    FIRST_ERROR_EXIT_CODE     VARCHAR,
    FIRST_ERROR_FAILURE_CLASS VARCHAR,
    LAST_ERROR_SEQUENCE       BIGINT,
    LAST_ERROR_OFFSET         BIGINT,
    LAST_ERROR_LINE           BIGINT,
    LAST_ERROR_STEP           VARCHAR,
    LAST_ERROR_CLASS          VARCHAR,
    LAST_ERROR_EXIT_CODE      VARCHAR,
    LAST_ERROR_FAILURE_CLASS  VARCHAR,
    PEAK_MEMORY_BYTES         BIGINT,
    CPU_SECONDS               REAL,
    RETRY_ON                  VARCHAR
        CHECK (RETRY_ON IN ('NONE', 'TRANSIENT', 'TRANSIENT_AND_UNKNOWN', 'ANY')),
    POOL                      VARCHAR NOT NULL DEFAULT 'default',
    SLOT_TYPE                 VARCHAR NOT NULL DEFAULT 'WAREHOUSE'
        CHECK (SLOT_TYPE IN ('PYTHON', 'WAREHOUSE')),
    PRIORITY                  INTEGER NOT NULL DEFAULT 0,
    CANCEL_REQUESTED_AT       TIMESTAMP,
    CANCEL_ACKNOWLEDGED_AT    TIMESTAMP,
    -- Admission flags remain typed across queue delivery and controller restarts.
    FORCE_FLAG                VARCHAR NOT NULL DEFAULT 'N' CHECK (FORCE_FLAG IN ('Y','N')),
    RERUN_FLAG                VARCHAR NOT NULL DEFAULT 'N' CHECK (RERUN_FLAG IN ('Y','N')),
    RESERVED_CPU              REAL NOT NULL DEFAULT 0 CHECK (RESERVED_CPU >= 0),
    RESERVED_MEMORY_MB        BIGINT NOT NULL DEFAULT 0 CHECK (RESERVED_MEMORY_MB >= 0),
    -- Bounded history deletion and recoverable local log cleanup.
    LOG_REMOVED_AT            TIMESTAMP,
    ROW_CHANGED_AT            TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    DUPLICATE_COUNT           BIGINT,
    AGENT_INSTANCE_ID         VARCHAR,
    CONSTRAINT ck_attempt_status
        CHECK (STATUS IN ('QUEUED',
            'CLAIMED',
            'RUNNING',
            'SUCCESS',
            'FAILED',
            'TIMED_OUT',
            'CANCELLED',
            'LOST',
            'HANDED_OFF'))
);

CREATE UNIQUE INDEX ux_attempt_number ON AUD_TASK_ATTEMPTS (TASK_RUN_ID, ATTEMPT_NUMBER);
CREATE UNIQUE INDEX ux_attempt_one_active
ON AUD_TASK_ATTEMPTS (TASK_RUN_ID)
WHERE STATUS IN ('QUEUED', 'CLAIMED', 'RUNNING');
CREATE INDEX ix_attempt_status_lease ON AUD_TASK_ATTEMPTS (STATUS, LEASE_EXPIRES_AT);
CREATE INDEX ix_attempt_queue
ON AUD_TASK_ATTEMPTS (POOL, SLOT_TYPE, PRIORITY DESC, QUEUED_AT)
WHERE STATUS = 'QUEUED';
CREATE INDEX ix_attempt_live_host
ON AUD_TASK_ATTEMPTS (HOST, SLOT_TYPE)
WHERE STATUS IN ('CLAIMED', 'RUNNING');
CREATE INDEX ix_attempt_retention ON AUD_TASK_ATTEMPTS (ENDED_AT, ATTEMPT_ID);
CREATE INDEX ix_attempt_log_pending
ON AUD_TASK_ATTEMPTS (ATTEMPT_ID)
WHERE LOG_PATH IS NULL AND LOG_REMOVED_AT IS NULL AND STATUS NOT IN ('QUEUED',
    'CLAIMED',
    'RUNNING');
CREATE INDEX ix_project_health_queued_tasks
ON AUD_TASK_ATTEMPTS (TASK_RUN_ID)
WHERE STATUS='QUEUED';
CREATE INDEX ix_attempt_ending_evidence
ON AUD_TASK_ATTEMPTS (TASK_RUN_ID, ATTEMPT_ID)
WHERE STARTED_AT IS NOT NULL AND STATUS IN ('SUCCESS', 'FAILED', 'TIMED_OUT', 'CANCELLED', 'LOST');
CREATE INDEX ix_alert_lost_attempts
ON AUD_TASK_ATTEMPTS(TASK_RUN_ID, ATTEMPT_ID)
WHERE STATUS='LOST';

-- Each dependency judged before a start: the earlier run that was chosen, and why.
CREATE TABLE AUD_GATE_DECISIONS (
    GATE_DECISION_ID         INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_RUN_ID          BIGINT NOT NULL REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    ATTEMPT_ID               BIGINT REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    PIPELINE_DEPENDENCY_ID   BIGINT REFERENCES CFG_PIPELINE_DEPENDENCIES(PIPELINE_DEPENDENCY_ID),
    TASK_DEPENDENCY_ID       BIGINT REFERENCES CFG_TASK_DEPENDENCIES(TASK_DEPENDENCY_ID),
    TASK_ID                  BIGINT REFERENCES CFG_TASKS(TASK_ID),
    CONDITION_TEXT           VARCHAR,
    CONDITION_VALUES         VARCHAR,
    SELECTED_PIPELINE_RUN_ID BIGINT REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    SELECTED_TASK_RUN_ID     BIGINT REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    SELECTED_REVISION        INTEGER,
    RESULT                   VARCHAR NOT NULL,
    REASON                   VARCHAR NOT NULL,
    DECIDED_AT               TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT ck_gate_one_dependency
        CHECK ( (PIPELINE_DEPENDENCY_ID IS NOT NULL
            AND TASK_DEPENDENCY_ID IS NULL
            AND CONDITION_TEXT IS NULL)
            OR (PIPELINE_DEPENDENCY_ID IS NULL
                AND TASK_DEPENDENCY_ID IS NOT NULL
                AND CONDITION_TEXT IS NULL)
            OR (PIPELINE_DEPENDENCY_ID IS NULL
                AND TASK_DEPENDENCY_ID IS NULL
                AND CONDITION_TEXT IS NOT NULL) ),
    CONSTRAINT ck_gate_result CHECK (RESULT IN ('SATISFIED','UNSATISFIED','BYPASSED'))
);

CREATE INDEX ix_gate_decisions_run ON AUD_GATE_DECISIONS (PIPELINE_RUN_ID, GATE_DECISION_ID);
CREATE INDEX ix_gate_attempt_retention ON AUD_GATE_DECISIONS (ATTEMPT_ID);
CREATE INDEX ix_gate_selected_task_retention ON AUD_GATE_DECISIONS (SELECTED_TASK_RUN_ID);
CREATE INDEX ix_gate_selected_run_retention ON AUD_GATE_DECISIONS (SELECTED_PIPELINE_RUN_ID);

-- Every command anyone asked for. How runs and attempts ended is in their own tables.
CREATE TABLE AUD_ACTIONS (
    ACTION_ID         INTEGER PRIMARY KEY AUTOINCREMENT,
    STARTED_AT        TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    ENDED_AT          TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    REQUESTED_BY      VARCHAR NOT NULL,
    REQUESTED_BY_TYPE VARCHAR NOT NULL,
    HOST              VARCHAR NOT NULL,
    COMMAND           VARCHAR NOT NULL,
    ARGUMENTS         VARCHAR NOT NULL,
    PIPELINE_ID       BIGINT REFERENCES CFG_PIPELINES(PIPELINE_ID),
    PIPELINE_RUN_ID   BIGINT REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    TASK_ID           BIGINT REFERENCES CFG_TASKS(TASK_ID),
    OUTCOME           VARCHAR NOT NULL,
    EXIT_CODE         INTEGER,
    PROJECT_ID        BIGINT REFERENCES CFG_PROJECTS(PROJECT_ID),
    CONSTRAINT ck_actions_requested_by_type
        CHECK (REQUESTED_BY_TYPE IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER'))
);

CREATE INDEX ix_actions_pipeline ON AUD_ACTIONS (PIPELINE_ID, STARTED_AT);
CREATE INDEX ix_actions_docs_requested
ON AUD_ACTIONS (ACTION_ID DESC)
WHERE COMMAND = 'generate-docs' AND OUTCOME = 'REQUESTED';
CREATE INDEX ix_agent_ending_receipt
ON AUD_ACTIONS ((json_extract(ARGUMENTS, '$.attempt_id')))
WHERE COMMAND='agent report' AND json_extract(ARGUMENTS, '$.operation')='END';
CREATE INDEX ix_actions_run_retention ON AUD_ACTIONS (PIPELINE_RUN_ID);
CREATE INDEX ix_actions_catalog_success
ON AUD_ACTIONS (PROJECT_ID, ACTION_ID DESC)
WHERE COMMAND='generate-docs' AND OUTCOME='SUCCESS';
CREATE INDEX ix_actions_signin_success
ON AUD_ACTIONS (REQUESTED_BY, ACTION_ID DESC)
WHERE COMMAND='login' AND OUTCOME='SUCCESS';

-- Every version of a CFG_PIPELINES row, valid from VALID_FROM until VALID_TO (the far future while
-- it
-- is the current one, CURRENT_FLAG 'Y'): its values after each insert and update, and its
-- values when deleted, with who changed it and the project migration that did.
CREATE TABLE AUD_CFG_PIPELINES_HISTORY (
    CHANGE_ID                   BIGINT PRIMARY KEY,
    VALID_FROM                  TIMESTAMP NOT NULL,
    VALID_TO                    TIMESTAMP NOT NULL,
    CURRENT_FLAG                VARCHAR NOT NULL,
    OPERATION                   VARCHAR NOT NULL,
    CHANGED_BY                  VARCHAR NOT NULL,
    CHANGED_BY_TYPE             VARCHAR NOT NULL,
    MIGRATION                   VARCHAR,
    PIPELINE_ID                 BIGINT,
    PIPELINE_CODE               VARCHAR,
    PIPELINE_NAME               VARCHAR,
    DESCRIPTION                 VARCHAR,
    RUN_SCHEDULE                VARCHAR,
    SLA_HOURS                   NUMERIC,
    REFRESH_TYPE                VARCHAR,
    ACTIVE_FLAG                 VARCHAR,
    PIPELINE_PARAMETERS         VARCHAR,
    CREATED_BY                  VARCHAR,
    CREATED_AT                  TIMESTAMP,
    UPDATED_BY                  VARCHAR,
    UPDATED_AT                  TIMESTAMP,
    SCHEDULE_TIMEZONE           VARCHAR,
    CATCHUP_FLAG                VARCHAR,
    MAX_CATCHUP_RUNS            INTEGER,
    OVERLAP_POLICY              VARCHAR,
    SCHEDULE_START_DATE         DATE,
    MAX_PARALLEL_TASKS          BIGINT,
    PRIORITY                    BIGINT,
    PROJECT_ID                  BIGINT DEFAULT 1,
    ROW_CHANGED_AT              TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    BLOCK_ON_REPARSE_ERROR_FLAG VARCHAR DEFAULT 'N',
    START_CONDITION             VARCHAR,
    CONSUME_REPAIRS_FLAG        VARCHAR,
    CALENDAR_ID                 BIGINT,
    NON_BUSINESS_DAY_POLICY     VARCHAR,
    STEWARDABLE_FLAG            VARCHAR DEFAULT 'N',
    AUTO_RESTART_CONDITION      VARCHAR DEFAULT 'SCHEDULE',
    COMMIT_POSITIONS            VARCHAR,
    CONSTRAINT ck_aud_cfg_pipelines_history_operation
        CHECK (OPERATION IN ('INSERT', 'UPDATE', 'DELETE')),
    CONSTRAINT ck_aud_cfg_pipelines_history_current CHECK (CURRENT_FLAG IN ('Y','N'))
);

CREATE INDEX ix_aud_cfg_pipelines_history_row ON AUD_CFG_PIPELINES_HISTORY (PIPELINE_ID, CHANGE_ID);
CREATE INDEX ix_aud_cfg_pipelines_history_current
ON AUD_CFG_PIPELINES_HISTORY (PIPELINE_ID)
WHERE CURRENT_FLAG = 'Y';
CREATE INDEX ix_sql_edits_pipelines
ON AUD_CFG_PIPELINES_HISTORY(PIPELINE_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';
CREATE INDEX ix_pipeline_rename_history
ON AUD_CFG_PIPELINES_HISTORY (PROJECT_ID, PIPELINE_ID, CHANGE_ID)
WHERE MIGRATION='rename';

-- Every version of a CFG_PIPELINE_DEPENDENCIES row, valid from VALID_FROM until VALID_TO (the far
-- future while it
-- is the current one, CURRENT_FLAG 'Y'): its values after each insert and update, and its
-- values when deleted, with who changed it and the project migration that did.
CREATE TABLE AUD_CFG_PIPELINE_DEPENDENCIES_HISTORY (
    CHANGE_ID              BIGINT PRIMARY KEY,
    VALID_FROM             TIMESTAMP NOT NULL,
    VALID_TO               TIMESTAMP NOT NULL,
    CURRENT_FLAG           VARCHAR NOT NULL,
    OPERATION              VARCHAR NOT NULL,
    CHANGED_BY             VARCHAR NOT NULL,
    CHANGED_BY_TYPE        VARCHAR NOT NULL,
    MIGRATION              VARCHAR,
    PIPELINE_DEPENDENCY_ID BIGINT,
    PIPELINE_ID            BIGINT,
    DEPENDS_ON_PIPELINE_ID BIGINT,
    ACTIVE_FLAG            VARCHAR,
    CREATED_BY             VARCHAR,
    CREATED_AT             TIMESTAMP,
    UPDATED_BY             VARCHAR,
    UPDATED_AT             TIMESTAMP,
    ROW_CHANGED_AT         TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CONSTRAINT ck_aud_cfg_pipeline_dependencies_history_operation
        CHECK (OPERATION IN ('INSERT', 'UPDATE', 'DELETE')),
    CONSTRAINT ck_aud_cfg_pipeline_dependencies_history_current CHECK (CURRENT_FLAG IN ('Y','N'))
);

CREATE INDEX ix_aud_cfg_pipeline_dependencies_history_row
ON AUD_CFG_PIPELINE_DEPENDENCIES_HISTORY (PIPELINE_DEPENDENCY_ID, CHANGE_ID);
CREATE INDEX ix_aud_cfg_pipeline_dependencies_history_current
ON AUD_CFG_PIPELINE_DEPENDENCIES_HISTORY (PIPELINE_DEPENDENCY_ID)
WHERE CURRENT_FLAG = 'Y';

-- Every version of a CFG_TASKS row, valid from VALID_FROM until VALID_TO (the far future while it
-- is the current one, CURRENT_FLAG 'Y'): its values after each insert and update, and its
-- values when deleted, with who changed it and the project migration that did.
CREATE TABLE AUD_CFG_TASKS_HISTORY (
    CHANGE_ID          BIGINT PRIMARY KEY,
    VALID_FROM         TIMESTAMP NOT NULL,
    VALID_TO           TIMESTAMP NOT NULL,
    CURRENT_FLAG       VARCHAR NOT NULL,
    OPERATION          VARCHAR NOT NULL,
    CHANGED_BY         VARCHAR NOT NULL,
    CHANGED_BY_TYPE    VARCHAR NOT NULL,
    MIGRATION          VARCHAR,
    TASK_ID            BIGINT,
    TASK_CODE          VARCHAR,
    PIPELINE_ID        BIGINT,
    TASK_TYPE          VARCHAR,
    RUN_CONDITION      VARCHAR,
    ACTIVE_FLAG        VARCHAR,
    CREATED_BY         VARCHAR,
    CREATED_AT         TIMESTAMP,
    UPDATED_BY         VARCHAR,
    UPDATED_AT         TIMESTAMP,
    TARGET_TABLE_ID    BIGINT,
    TARGET_ACTIVE_FLAG VARCHAR,
    ROW_CHANGED_AT     TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CONSTRAINT ck_aud_cfg_tasks_history_operation CHECK (OPERATION IN ('INSERT','UPDATE','DELETE')),
    CONSTRAINT ck_aud_cfg_tasks_history_current CHECK (CURRENT_FLAG IN ('Y','N'))
);

CREATE INDEX ix_aud_cfg_tasks_history_row ON AUD_CFG_TASKS_HISTORY (TASK_ID, CHANGE_ID);
CREATE INDEX ix_aud_cfg_tasks_history_current
ON AUD_CFG_TASKS_HISTORY (TASK_ID)
WHERE CURRENT_FLAG = 'Y';
CREATE INDEX ix_sql_edits_tasks
ON AUD_CFG_TASKS_HISTORY(PIPELINE_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';
CREATE INDEX ix_task_rename_history
ON AUD_CFG_TASKS_HISTORY (PIPELINE_ID, TASK_ID, CHANGE_ID)
WHERE MIGRATION='rename';

-- Every version of a CFG_TASK_DEPENDENCIES row, valid from VALID_FROM until VALID_TO (the far
-- future
-- while it
-- is the current one, CURRENT_FLAG 'Y'): its values after each insert and update, and its
-- values when deleted, with who changed it and the project migration that did.
CREATE TABLE AUD_CFG_TASK_DEPENDENCIES_HISTORY (
    CHANGE_ID              BIGINT PRIMARY KEY,
    VALID_FROM             TIMESTAMP NOT NULL,
    VALID_TO               TIMESTAMP NOT NULL,
    CURRENT_FLAG           VARCHAR NOT NULL,
    OPERATION              VARCHAR NOT NULL,
    CHANGED_BY             VARCHAR NOT NULL,
    CHANGED_BY_TYPE        VARCHAR NOT NULL,
    MIGRATION              VARCHAR,
    TASK_DEPENDENCY_ID     BIGINT,
    PIPELINE_ID            BIGINT,
    TASK_ID                BIGINT,
    DEPENDS_ON_PIPELINE_ID BIGINT,
    DEPENDS_ON_TASK_ID     BIGINT,
    ACTIVE_FLAG            VARCHAR,
    CREATED_BY             VARCHAR,
    CREATED_AT             TIMESTAMP,
    UPDATED_BY             VARCHAR,
    UPDATED_AT             TIMESTAMP,
    ROW_CHANGED_AT         TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CONSTRAINT ck_aud_cfg_task_dependencies_history_operation
        CHECK (OPERATION IN ('INSERT', 'UPDATE', 'DELETE')),
    CONSTRAINT ck_aud_cfg_task_dependencies_history_current CHECK (CURRENT_FLAG IN ('Y','N'))
);

CREATE INDEX ix_aud_cfg_task_dependencies_history_row
ON AUD_CFG_TASK_DEPENDENCIES_HISTORY (TASK_DEPENDENCY_ID, CHANGE_ID);
CREATE INDEX ix_aud_cfg_task_dependencies_history_current
ON AUD_CFG_TASK_DEPENDENCIES_HISTORY (TASK_DEPENDENCY_ID)
WHERE CURRENT_FLAG = 'Y';
CREATE INDEX ix_sql_edits_task_dependency
ON AUD_CFG_TASK_DEPENDENCIES_HISTORY(PIPELINE_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';

-- Every version of a CFG_TASK_PARAMETERS row, valid from VALID_FROM until VALID_TO (the far future
-- while it
-- is the current one, CURRENT_FLAG 'Y'): its values after each insert and update, and its
-- values when deleted, with who changed it and the project migration that did.
CREATE TABLE AUD_CFG_TASK_PARAMETERS_HISTORY (
    CHANGE_ID         BIGINT PRIMARY KEY,
    VALID_FROM        TIMESTAMP NOT NULL,
    VALID_TO          TIMESTAMP NOT NULL,
    CURRENT_FLAG      VARCHAR NOT NULL,
    OPERATION         VARCHAR NOT NULL,
    CHANGED_BY        VARCHAR NOT NULL,
    CHANGED_BY_TYPE   VARCHAR NOT NULL,
    MIGRATION         VARCHAR,
    TASK_PARAMETER_ID BIGINT,
    TASK_ID           BIGINT,
    PARAMETER_NAME    VARCHAR,
    PARAMETER_VALUE   VARCHAR,
    ACTIVE_FLAG       VARCHAR,
    CREATED_BY        VARCHAR,
    CREATED_AT        TIMESTAMP,
    UPDATED_BY        VARCHAR,
    UPDATED_AT        TIMESTAMP,
    ROW_CHANGED_AT    TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CONSTRAINT ck_aud_cfg_task_parameters_history_operation
        CHECK (OPERATION IN ('INSERT', 'UPDATE', 'DELETE')),
    CONSTRAINT ck_aud_cfg_task_parameters_history_current CHECK (CURRENT_FLAG IN ('Y','N'))
);

CREATE INDEX ix_aud_cfg_task_parameters_history_row
ON AUD_CFG_TASK_PARAMETERS_HISTORY (TASK_PARAMETER_ID, CHANGE_ID);
CREATE INDEX ix_aud_cfg_task_parameters_history_current
ON AUD_CFG_TASK_PARAMETERS_HISTORY (TASK_PARAMETER_ID)
WHERE CURRENT_FLAG = 'Y';
CREATE INDEX ix_sql_edits_task_parameters
ON AUD_CFG_TASK_PARAMETERS_HISTORY(TASK_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';

-- Every version of a CFG_BUSINESS_RULES row, valid from VALID_FROM until VALID_TO (the far future
-- while it
-- is the current one, CURRENT_FLAG 'Y'): its values after each insert and update, and its
-- values when deleted, with who changed it and the project migration that did.
CREATE TABLE AUD_CFG_BUSINESS_RULES_HISTORY (
    CHANGE_ID        BIGINT PRIMARY KEY,
    VALID_FROM       TIMESTAMP NOT NULL,
    VALID_TO         TIMESTAMP NOT NULL,
    CURRENT_FLAG     VARCHAR NOT NULL,
    OPERATION        VARCHAR NOT NULL,
    CHANGED_BY       VARCHAR NOT NULL,
    CHANGED_BY_TYPE  VARCHAR NOT NULL,
    MIGRATION        VARCHAR,
    BUSINESS_RULE_ID BIGINT,
    RULE_NAME        VARCHAR,
    PIPELINE_ID      BIGINT,
    TASK_ID          BIGINT,
    RULE_SQL         VARCHAR,
    RULE_TYPE        VARCHAR,
    RULE_KEY_COLUMN  VARCHAR,
    WAVE_NUMBER      BIGINT,
    ACTIVE_FLAG      VARCHAR,
    CREATED_BY       VARCHAR,
    CREATED_AT       TIMESTAMP,
    UPDATED_BY       VARCHAR,
    UPDATED_AT       TIMESTAMP,
    TARGET_TABLE_ID  BIGINT,
    ROW_CHANGED_AT   TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    RULE_LEVEL       VARCHAR DEFAULT 'ROW',
    CONSTRAINT ck_aud_cfg_business_rules_history_operation
        CHECK (OPERATION IN ('INSERT', 'UPDATE', 'DELETE')),
    CONSTRAINT ck_aud_cfg_business_rules_history_current CHECK (CURRENT_FLAG IN ('Y','N'))
);

CREATE INDEX ix_aud_cfg_business_rules_history_row
ON AUD_CFG_BUSINESS_RULES_HISTORY (BUSINESS_RULE_ID, CHANGE_ID);
CREATE INDEX ix_aud_cfg_business_rules_history_current
ON AUD_CFG_BUSINESS_RULES_HISTORY (BUSINESS_RULE_ID)
WHERE CURRENT_FLAG = 'Y';
CREATE INDEX ix_sql_edits_business_rules
ON AUD_CFG_BUSINESS_RULES_HISTORY(PIPELINE_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';

-- What etl-craft last made in each warehouse target: its change-hash version, and the fingerprint
-- of a view's statement. Each is published after the warehouse committed it.
CREATE TABLE SYS_TARGETS (
    PROJECT_ID            BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    TARGET_CATALOG_NAME   VARCHAR NOT NULL,
    TARGET_SCHEMA_NAME    VARCHAR NOT NULL,
    TARGET_TABLE_NAME     VARCHAR NOT NULL,
    HASH_VERSION          INTEGER CHECK (HASH_VERSION IN (1, 2)),
    HASH_RECOMPUTED_AT    TIMESTAMP,
    VIEW_STATEMENT_SHA256 VARCHAR,
    VIEW_RECORDED_AT      TIMESTAMP,
    ROW_CHANGED_AT        TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    PRIMARY KEY (PROJECT_ID, TARGET_CATALOG_NAME, TARGET_SCHEMA_NAME, TARGET_TABLE_NAME)
);

-- Controller processes, past and present. The session lock, not this table, decides which one
-- leads.
CREATE TABLE SYS_CONTROLLERS (
    CONTROLLER_ID         INTEGER PRIMARY KEY AUTOINCREMENT,
    HOST                  VARCHAR NOT NULL,
    PROCESS_ID            INTEGER NOT NULL CHECK (PROCESS_ID > 0),
    VERSION               VARCHAR NOT NULL,
    STARTED_AT            TIMESTAMP NOT NULL,
    HEARTBEAT_AT          TIMESTAMP NOT NULL,
    STOPPED_AT            TIMESTAMP,
    STARTED_BY            VARCHAR NOT NULL,
    STARTED_BY_TYPE       VARCHAR NOT NULL,
    STOPPED_BY            VARCHAR,
    STOPPED_BY_TYPE       VARCHAR,
    ROW_CHANGED_AT        TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    ALLOWED_AUTO_RESTARTS VARCHAR NOT NULL DEFAULT 'SCHEDULE|ALWAYS'
);

CREATE INDEX ix_controller_unclosed ON SYS_CONTROLLERS (CONTROLLER_ID) WHERE STOPPED_AT IS NULL;

-- What is waiting for a dependency, and when it is checked next. TASK_ID is NULL for a waiting
-- pipeline, and NEXT_CHECK_AT is NULL once settled.
CREATE TABLE SYS_GATE_WAITS (
    GATE_WAIT_ID     INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_RUN_ID  BIGINT NOT NULL REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    TASK_ID          BIGINT REFERENCES CFG_TASKS(TASK_ID),
    FIRST_CHECKED_AT TIMESTAMP NOT NULL,
    NEXT_CHECK_AT    TIMESTAMP,
    CHECK_COUNT      INTEGER NOT NULL,
    WAIT_UNTIL       TIMESTAMP,
    WAIT_TYPE        VARCHAR NOT NULL DEFAULT 'DEPENDENCY'
        CHECK (WAIT_TYPE IN ('DEPENDENCY', 'EVENT', 'PIPELINE_RUN')),
    SEEN_EVENTS      VARCHAR,
    ROW_CHANGED_AT   TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CONSTRAINT ck_gate_wait_deadline
        CHECK (WAIT_TYPE IN ('EVENT', 'PIPELINE_RUN') OR WAIT_UNTIL IS NOT NULL),
    CONSTRAINT ck_gate_wait_task CHECK (TASK_ID IS NULL OR TASK_ID > 0),
    CONSTRAINT ck_gate_wait_looks CHECK (CHECK_COUNT >= 0 AND (WAIT_TYPE <> 'DEPENDENCY'
        OR CHECK_COUNT <= 30))
);

CREATE UNIQUE INDEX ux_gate_wait
ON SYS_GATE_WAITS (PIPELINE_RUN_ID, COALESCE(TASK_ID, 0), WAIT_TYPE);
CREATE INDEX ix_trigger_wait_active
ON SYS_GATE_WAITS (PIPELINE_RUN_ID, TASK_ID)
WHERE WAIT_TYPE='PIPELINE_RUN' AND NEXT_CHECK_AT IS NOT NULL;
CREATE INDEX ix_metrics_gates ON SYS_GATE_WAITS (PIPELINE_RUN_ID) WHERE NEXT_CHECK_AT IS NOT NULL;
CREATE INDEX ix_alert_gate_waits
ON SYS_GATE_WAITS(PIPELINE_RUN_ID, FIRST_CHECKED_AT)
WHERE NEXT_CHECK_AT IS NOT NULL;

-- People and service accounts, with their role. An account is retired, never deleted.
CREATE TABLE CFG_ACCOUNTS (
    ACCOUNT_ID                INTEGER PRIMARY KEY AUTOINCREMENT,
    ACCOUNT_NAME              VARCHAR NOT NULL UNIQUE
        CHECK (length(trim(ACCOUNT_NAME)) BETWEEN 1 AND 128),
    ACCOUNT_TYPE              VARCHAR NOT NULL CHECK (ACCOUNT_TYPE IN ('USER','SERVICE')),
    ACCOUNT_ROLE              VARCHAR NOT NULL
        CHECK (ACCOUNT_ROLE IN ('VIEWER', 'OPERATOR', 'DEVELOPER', 'ADMIN')),
    EMAIL                     VARCHAR,
    PASSWORD_HASH             VARCHAR,
    OIDC_SUBJECT              VARCHAR UNIQUE,
    ACTIVE_FLAG               VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY                VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT                TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY                VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT                TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    FAILED_SIGNINS            BIGINT NOT NULL DEFAULT 0 CHECK (FAILED_SIGNINS>=0),
    LOCKED_AT                 TIMESTAMP,
    MUST_CHANGE_PASSWORD_FLAG VARCHAR NOT NULL DEFAULT 'N'
        CHECK (MUST_CHANGE_PASSWORD_FLAG IN ('Y','N')),
    UI_SETTINGS               VARCHAR NOT NULL DEFAULT '{}'
        CHECK (json_valid(UI_SETTINGS) AND json_type(UI_SETTINGS)='object'),
    FIRST_NAME                VARCHAR,
    LAST_NAME                 VARCHAR,
    CHECK (ACCOUNT_TYPE = 'USER' OR PASSWORD_HASH IS NULL)
);

-- Sign-in and API tokens. Only their hashes are kept.
CREATE TABLE CFG_API_TOKENS (
    TOKEN_ID         INTEGER PRIMARY KEY AUTOINCREMENT,
    TOKEN_NAME       VARCHAR NOT NULL,
    TOKEN_SHA256     VARCHAR NOT NULL UNIQUE,
    PROJECT_ID       BIGINT,
    CREATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT       TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    EXPIRES_AT       TIMESTAMP,
    REVOKED_AT       TIMESTAMP,
    ACTIVE_FLAG      VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    UPDATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT       TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    ACCOUNT_ID       BIGINT NOT NULL REFERENCES CFG_ACCOUNTS(ACCOUNT_ID),
    TOKEN_TYPE       VARCHAR NOT NULL DEFAULT 'SERVICE'
        CONSTRAINT ck_api_token_type
        CHECK (TOKEN_TYPE IN ('SERVICE', 'ACCESS', 'REFRESH', 'AGENT', 'ATTEMPT')),
    REFRESH_TOKEN_ID BIGINT
        REFERENCES CFG_API_TOKENS(TOKEN_ID)
        CONSTRAINT ck_api_token_refresh
        CHECK (REFRESH_TOKEN_ID IS NULL OR TOKEN_TYPE='ACCESS'),
    SSO_GROUP_IDS    VARCHAR NOT NULL DEFAULT '[]',
    POOL             VARCHAR REFERENCES CFG_POOLS(POOL_NAME),
    ATTEMPT_ID       BIGINT REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID) ON DELETE CASCADE,
    LAST_USED_AT     TIMESTAMP,
    CONSTRAINT ck_api_token_attempt CHECK ((TOKEN_TYPE='ATTEMPT') = (ATTEMPT_ID IS NOT NULL)),
    CONSTRAINT ck_api_token_pool CHECK (POOL IS NULL OR TOKEN_TYPE='AGENT')
);

-- What started each successful event task.
CREATE TABLE AUD_TASK_EVENTS (
    TASK_RUN_ID   BIGINT PRIMARY KEY REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    EVENT_DETAILS VARCHAR NOT NULL
);

-- The files an event task has already used, so none is used twice.
CREATE TABLE AUD_CONSUMED_FILES (
    TASK_ID     BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    FILE_PATH   VARCHAR NOT NULL,
    TASK_RUN_ID BIGINT NOT NULL REFERENCES AUD_TASK_EVENTS(TASK_RUN_ID),
    CONSTRAINT pk_consumed_files PRIMARY KEY (TASK_ID, FILE_PATH)
);

-- Whether each file an event task found was accepted or refused, with the digest it was read at.
CREATE TABLE AUD_EVENT_FILE_DECISIONS (
    EVENT_FILE_DECISION_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_ID                BIGINT NOT NULL,
    FILE_PATH              VARCHAR NOT NULL,
    VALIDATION_TASK_RUN_ID BIGINT NOT NULL REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    SHA256                 VARCHAR NOT NULL,
    SIZE_BYTES             BIGINT NOT NULL,
    STATUS                 VARCHAR NOT NULL CHECK (STATUS IN ('ACCEPTED','REFUSED')),
    REASON                 VARCHAR,
    DECIDED_AT             TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT fk_event_file_decision_file
        FOREIGN KEY (TASK_ID, FILE_PATH)
        REFERENCES AUD_CONSUMED_FILES(TASK_ID, FILE_PATH),
    CONSTRAINT ck_event_file_decision_reason CHECK ((STATUS = 'REFUSED') = (REASON IS NOT NULL))
);

CREATE INDEX ix_event_file_decisions_file
ON AUD_EVENT_FILE_DECISIONS (TASK_ID, FILE_PATH, EVENT_FILE_DECISION_ID);
CREATE INDEX ix_event_file_decisions_run ON AUD_EVENT_FILE_DECISIONS (VALIDATION_TASK_RUN_ID);

-- The declared columns of those tables and views.
CREATE TABLE CFG_COLUMNS (
    COLUMN_ID       INTEGER PRIMARY KEY AUTOINCREMENT,
    TABLE_ID        BIGINT NOT NULL REFERENCES CFG_TABLES(TABLE_ID),
    COLUMN_NAME     VARCHAR NOT NULL,
    DATA_TYPE       VARCHAR NOT NULL,
    COLUMN_POSITION INTEGER NOT NULL,
    NULLABLE_FLAG   VARCHAR,
    DOCUMENTATION   VARCHAR,
    ACTIVE_FLAG     VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY      VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT      TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY      VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT      TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT ck_columns_active CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_columns_name CHECK (length(COLUMN_NAME) > 0),
    CONSTRAINT ck_columns_type CHECK (length(DATA_TYPE) > 0),
    CONSTRAINT ck_columns_position
        CHECK (COLUMN_POSITION > 0 AND typeof(COLUMN_POSITION) = 'integer'),
    CONSTRAINT ck_columns_nullable CHECK (NULLABLE_FLAG IS NULL OR NULLABLE_FLAG IN ('Y','N'))
);

CREATE UNIQUE INDEX ux_columns_identity ON CFG_COLUMNS (TABLE_ID, lower(COLUMN_NAME));
CREATE UNIQUE INDEX ux_columns_position_active
ON CFG_COLUMNS (TABLE_ID, COLUMN_POSITION)
WHERE ACTIVE_FLAG = 'Y';

-- Immutable versions of the CFG_TABLES contract.
CREATE TABLE AUD_CFG_TABLES_HISTORY (
    CHANGE_ID               BIGINT PRIMARY KEY,
    VALID_FROM              TIMESTAMP NOT NULL,
    VALID_TO                TIMESTAMP NOT NULL,
    CURRENT_FLAG            VARCHAR NOT NULL,
    OPERATION               VARCHAR NOT NULL,
    CHANGED_BY              VARCHAR NOT NULL,
    CHANGED_BY_TYPE         VARCHAR NOT NULL,
    MIGRATION               VARCHAR,
    TABLE_ID                BIGINT,
    CATALOG_NAME            VARCHAR,
    SCHEMA_NAME             VARCHAR,
    TABLE_NAME              VARCHAR,
    OBJECT_TYPE             VARCHAR,
    ACTIVE_FLAG             VARCHAR,
    CREATED_BY              VARCHAR,
    CREATED_AT              TIMESTAMP,
    UPDATED_BY              VARCHAR,
    UPDATED_AT              TIMESTAMP,
    PROJECT_ID              BIGINT DEFAULT 1,
    REJECT_RETENTION_DAYS   INTEGER
        CHECK (REJECT_RETENTION_DAYS IS NULL
            OR (typeof(REJECT_RETENTION_DAYS)='integer'
                AND REJECT_RETENTION_DAYS BETWEEN 1
                AND 36500)),
    SNAPSHOT_RETENTION_DAYS INTEGER
        CHECK (SNAPSHOT_RETENTION_DAYS IS NULL
            OR (typeof(SNAPSHOT_RETENTION_DAYS)='integer'
                AND SNAPSHOT_RETENTION_DAYS BETWEEN 7
                AND 36500)),
    ORPHAN_RETENTION_DAYS   INTEGER
        CHECK (ORPHAN_RETENTION_DAYS IS NULL
            OR (typeof(ORPHAN_RETENTION_DAYS)='integer'
                AND ORPHAN_RETENTION_DAYS BETWEEN 7
                AND 36500)),
    DOCUMENTATION           VARCHAR,
    ROW_CHANGED_AT          TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_sql_edits_tables
ON AUD_CFG_TABLES_HISTORY(PROJECT_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';

-- Immutable versions of the CFG_COLUMNS contract.
CREATE TABLE AUD_CFG_COLUMNS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMP NOT NULL,
    VALID_TO        TIMESTAMP NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    COLUMN_ID       BIGINT,
    TABLE_ID        BIGINT,
    COLUMN_NAME     VARCHAR,
    DATA_TYPE       VARCHAR,
    COLUMN_POSITION BIGINT,
    NULLABLE_FLAG   VARCHAR,
    DOCUMENTATION   VARCHAR,
    ACTIVE_FLAG     VARCHAR,
    CREATED_BY      VARCHAR,
    CREATED_AT      TIMESTAMP,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMP,
    ROW_CHANGED_AT  TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_sql_edits_columns
ON AUD_CFG_COLUMNS_HISTORY(TABLE_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';

-- Account history excludes password hashes.
CREATE TABLE AUD_CFG_ACCOUNTS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMP NOT NULL,
    VALID_TO        TIMESTAMP NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    ACCOUNT_ID      BIGINT,
    ACCOUNT_NAME    VARCHAR,
    ACCOUNT_TYPE    VARCHAR,
    ACCOUNT_ROLE    VARCHAR,
    EMAIL           VARCHAR,
    OIDC_SUBJECT    VARCHAR,
    ACTIVE_FLAG     VARCHAR,
    CREATED_BY      VARCHAR,
    CREATED_AT      TIMESTAMP,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMP,
    ROW_CHANGED_AT  TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- How etl-craft confirmed that an attempt's process and queries had ended.
CREATE TABLE AUD_ATTEMPT_END_CHECKS (
    ATTEMPT_ID        BIGINT NOT NULL REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    CHECKED_PART      VARCHAR NOT NULL CHECK (CHECKED_PART IN ('PROCESS','QUERIES')),
    CONFIRMED_AT      TIMESTAMP NOT NULL,
    CONFIRMATION_TYPE VARCHAR CHECK (CONFIRMATION_TYPE IN ('VERIFIED','ATTESTED')),
    CONFIRMED_BY      VARCHAR,
    REASON            VARCHAR,
    VERIFIED_CHECKS   VARCHAR,
    CONSTRAINT pk_attempt_end_checks PRIMARY KEY (ATTEMPT_ID, CHECKED_PART)
);

-- Requests to stop, abort, recover or restart, and how far each one got.
CREATE TABLE AUD_CONTROL_REQUESTS (
    CONTROL_ID        INTEGER PRIMARY KEY AUTOINCREMENT,
    REQUEST_KEY       VARCHAR NOT NULL UNIQUE,
    PIPELINE_RUN_ID   BIGINT NOT NULL REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    TASK_ID           BIGINT REFERENCES CFG_TASKS(TASK_ID),
    ACTION            VARCHAR NOT NULL
        CONSTRAINT ck_control_action
        CHECK (ACTION IN ('STOP', 'ABORT', 'RECOVER', 'RESTART', 'RUN_PAUSED')),
    STATUS            VARCHAR NOT NULL
        CHECK (STATUS IN ('REQUESTED', 'ACKNOWLEDGED', 'COMPLETED')),
    ATTEMPT_IDS       VARCHAR NOT NULL,
    REQUESTED_BY      VARCHAR NOT NULL,
    REQUESTED_BY_TYPE VARCHAR NOT NULL CHECK (REQUESTED_BY_TYPE IN ('USER','SERVICE','SYSTEM')),
    REASON            VARCHAR NOT NULL,
    REQUESTED_AT      TIMESTAMP NOT NULL,
    ACKNOWLEDGED_AT   TIMESTAMP,
    COMPLETED_AT      TIMESTAMP,
    MESSAGE           VARCHAR NOT NULL,
    ROW_CHANGED_AT    TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_control_scope ON AUD_CONTROL_REQUESTS (PIPELINE_RUN_ID,TASK_ID,CONTROL_ID);
CREATE INDEX ix_control_pending
ON AUD_CONTROL_REQUESTS (PIPELINE_RUN_ID)
WHERE STATUS <> 'COMPLETED';

-- Groups of accounts. An inactive group keeps its name reserved.
CREATE TABLE CFG_GROUPS (
    GROUP_ID    INTEGER PRIMARY KEY AUTOINCREMENT,
    GROUP_NAME  VARCHAR NOT NULL UNIQUE CHECK (length(trim(GROUP_NAME)) BETWEEN 1 AND 128),
    DESCRIPTION VARCHAR,
    ACTIVE_FLAG VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY  VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY  VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Which account is in which group. ACTIVE_FLAG 'N' ends a membership without deleting it.
CREATE TABLE CFG_GROUP_MEMBERS (
    GROUP_MEMBER_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    GROUP_ID        BIGINT NOT NULL REFERENCES CFG_GROUPS(GROUP_ID),
    ACCOUNT_ID      BIGINT NOT NULL REFERENCES CFG_ACCOUNTS(ACCOUNT_ID),
    ACTIVE_FLAG     VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY      VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY      VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ux_group_member_identity UNIQUE (GROUP_ID, ACCOUNT_ID)
);

-- Typed, actor-attributed versions of permission group identities.
CREATE TABLE AUD_CFG_GROUPS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMP NOT NULL,
    VALID_TO        TIMESTAMP NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    GROUP_ID        BIGINT,
    GROUP_NAME      VARCHAR,
    DESCRIPTION     VARCHAR,
    ACTIVE_FLAG     VARCHAR,
    CREATED_BY      VARCHAR,
    CREATED_AT      TIMESTAMP,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMP,
    ROW_CHANGED_AT  TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- Typed, actor-attributed versions of explicit group memberships.
CREATE TABLE AUD_CFG_GROUP_MEMBERS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMP NOT NULL,
    VALID_TO        TIMESTAMP NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    GROUP_MEMBER_ID BIGINT,
    GROUP_ID        BIGINT,
    ACCOUNT_ID      BIGINT,
    ACTIVE_FLAG     VARCHAR,
    CREATED_BY      VARCHAR,
    CREATED_AT      TIMESTAMP,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMP,
    ROW_CHANGED_AT  TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- Which task attempt or command is using each shared resource, such as a target table.
CREATE TABLE SYS_RESOURCE_LOCKS (
    LOCK_KEY         BIGINT PRIMARY KEY,
    RESOURCE_NAME    VARCHAR NOT NULL,
    HOLDER_ID        VARCHAR NOT NULL,
    ATTEMPT_ID       BIGINT REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    LEASE_OWNER_ID   VARCHAR NOT NULL,
    ACQUIRED_BY      VARCHAR NOT NULL,
    ACQUIRED_BY_TYPE VARCHAR NOT NULL,
    ACQUIRED_AT      TIMESTAMP NOT NULL,
    LEASE_EXPIRES_AT TIMESTAMP NOT NULL,
    ROW_CHANGED_AT   TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_resource_locks_attempt
ON SYS_RESOURCE_LOCKS (ATTEMPT_ID)
WHERE ATTEMPT_ID IS NOT NULL;

-- The agents and their capacity. An agent is known by its token, never by a name it sends.
CREATE TABLE SYS_AGENTS (
    AGENT_ID           BIGINT PRIMARY KEY REFERENCES CFG_API_TOKENS(TOKEN_ID),
    POOL               VARCHAR NOT NULL,
    HOST               VARCHAR NOT NULL,
    VERSION            VARCHAR NOT NULL,
    PYTHON_SLOTS       INTEGER NOT NULL CHECK (PYTHON_SLOTS >= 0),
    WAREHOUSE_SLOTS    INTEGER NOT NULL CHECK (WAREHOUSE_SLOTS >= 0),
    STARTED_AT         TIMESTAMP NOT NULL,
    HEARTBEAT_AT       TIMESTAMP NOT NULL,
    STATUS             VARCHAR NOT NULL CHECK (STATUS IN ('ACTIVE','DRAINING','GONE')),
    RESOURCE_REPORT    VARCHAR NOT NULL,
    CPU_CAPACITY       REAL NOT NULL DEFAULT 0 CHECK (CPU_CAPACITY >= 0),
    MEMORY_CAPACITY_MB BIGINT NOT NULL DEFAULT 0 CHECK (MEMORY_CAPACITY_MB >= 0),
    CAPACITY_SOURCE    VARCHAR NOT NULL DEFAULT 'MEASURED'
        CHECK (CAPACITY_SOURCE IN ('MEASURED', 'DECLARED')),
    ROW_CHANGED_AT     TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    INSTANCE_ID        VARCHAR
);

CREATE INDEX ix_agents_placement
ON SYS_AGENTS (POOL, STATUS, MEMORY_CAPACITY_MB DESC, CPU_CAPACITY DESC, HEARTBEAT_AT);
CREATE INDEX ix_agents_status ON SYS_AGENTS (STATUS,AGENT_ID);
CREATE INDEX ix_agent_owner_identity ON SYS_AGENTS ((CAST(AGENT_ID AS varchar)));

-- Commands sent to an agent (drain, resume, stop), and when the agent acknowledged them.
CREATE TABLE AUD_AGENT_COMMANDS (
    COMMAND_ID        INTEGER PRIMARY KEY,
    AGENT_ID          BIGINT NOT NULL REFERENCES SYS_AGENTS(AGENT_ID),
    COMMAND           VARCHAR NOT NULL CHECK (COMMAND IN ('DRAIN','RESUME','STOP')),
    REQUESTED_BY      VARCHAR NOT NULL,
    REQUESTED_BY_TYPE VARCHAR NOT NULL,
    REQUESTED_AT      TIMESTAMP NOT NULL,
    ACKNOWLEDGED_AT   TIMESTAMP,
    ROW_CHANGED_AT    TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_agent_commands_pending
ON AUD_AGENT_COMMANDS (AGENT_ID, COMMAND_ID)
WHERE ACKNOWLEDGED_AT IS NULL;

-- Pieces of a running attempt's log, readable from every API process.
CREATE TABLE SYS_ATTEMPT_LOG_CHUNKS (
    ATTEMPT_ID      BIGINT NOT NULL REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    SEQUENCE_NUMBER INTEGER NOT NULL CHECK (SEQUENCE_NUMBER >= 0),
    CONTENT_SHA256  VARCHAR NOT NULL,
    CONTENT         VARCHAR NOT NULL CHECK (length(CAST(CONTENT AS BLOB)) <= 65536),
    BYTE_OFFSET     BIGINT NOT NULL CHECK (BYTE_OFFSET >= 0),
    BYTE_LENGTH     INTEGER NOT NULL CHECK (BYTE_LENGTH BETWEEN 0 AND 65536),
    CREATED_AT      TIMESTAMP NOT NULL,
    CONSTRAINT pk_attempt_log_chunk PRIMARY KEY (ATTEMPT_ID, SEQUENCE_NUMBER)
);

-- The signals an event task has already used, so none is used twice.
CREATE TABLE AUD_CONSUMED_KEYS (
    TASK_ID     BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    EVENT_KEY   VARCHAR NOT NULL,
    TASK_RUN_ID BIGINT NOT NULL REFERENCES AUD_TASK_EVENTS(TASK_RUN_ID),
    CREATED_BY  VARCHAR NOT NULL,
    CREATED_AT  TIMESTAMP NOT NULL,
    CONSTRAINT pk_consumed_keys PRIMARY KEY (TASK_ID, EVENT_KEY)
);

-- Every pool version, with its actor and validity interval.
CREATE TABLE AUD_CFG_POOLS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMP NOT NULL,
    VALID_TO        TIMESTAMP NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL CHECK (CURRENT_FLAG IN ('Y','N')),
    OPERATION       VARCHAR NOT NULL CHECK (OPERATION IN ('INSERT','UPDATE','DELETE')),
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    POOL_NAME       VARCHAR,
    DESCRIPTION     VARCHAR,
    ACTIVE_FLAG     VARCHAR,
    CREATED_BY      VARCHAR,
    CREATED_AT      TIMESTAMP,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMP,
    ROW_CHANGED_AT  TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_aud_cfg_pools_history_row ON AUD_CFG_POOLS_HISTORY (POOL_NAME, CHANGE_ID);
CREATE INDEX ix_aud_cfg_pools_history_current
ON AUD_CFG_POOLS_HISTORY (POOL_NAME)
WHERE CURRENT_FLAG='Y';

-- The progress of each item in a task that works item by item: starts, results and operator
-- decisions.
CREATE TABLE AUD_TASK_ITEMS (
    TASK_ITEM_ID        INTEGER PRIMARY KEY AUTOINCREMENT,
    REPORT_ID           VARCHAR NOT NULL UNIQUE,
    TASK_RUN_ID         BIGINT NOT NULL REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    ATTEMPT_ID          BIGINT NOT NULL REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    ITEM_KEY            VARCHAR NOT NULL CHECK (length(ITEM_KEY) BETWEEN 1 AND 512),
    ITEM_ATTEMPT_NUMBER INTEGER NOT NULL CHECK (ITEM_ATTEMPT_NUMBER >= 0),
    STATUS              VARCHAR NOT NULL
        CHECK (STATUS IN ('QUEUED',
            'RUNNING',
            'SUCCESS',
            'FAILED',
            'SKIPPED',
            'CANCEL_REQUESTED',
            'CANCELLED')),
    STARTED_AT          TIMESTAMP,
    ENDED_AT            TIMESTAMP,
    ROW_COUNT           BIGINT CHECK (ROW_COUNT >= 0),
    ERROR_MESSAGE       VARCHAR,
    CREATED_BY          VARCHAR NOT NULL,
    CREATED_AT          TIMESTAMP NOT NULL,
    OFFSET_POSITION     BIGINT
        CHECK (OFFSET_POSITION >= 0 AND (OFFSET_POSITION IS NULL OR STATUS IN ('SUCCESS',
            'SKIPPED')))
);

CREATE INDEX ix_task_items_latest ON AUD_TASK_ITEMS (TASK_RUN_ID, ITEM_KEY, TASK_ITEM_ID DESC);
CREATE INDEX ix_task_items_attempt ON AUD_TASK_ITEMS (ATTEMPT_ID, ITEM_KEY, TASK_ITEM_ID DESC);

-- Immutable versions of project settings.
CREATE TABLE AUD_CFG_PROJECTS_HISTORY (
    CHANGE_ID         BIGINT PRIMARY KEY,
    VALID_FROM        TIMESTAMP NOT NULL,
    VALID_TO          TIMESTAMP NOT NULL,
    CURRENT_FLAG      VARCHAR NOT NULL CHECK (CURRENT_FLAG IN ('Y','N')),
    OPERATION         VARCHAR NOT NULL CHECK (OPERATION IN ('INSERT','UPDATE','DELETE')),
    CHANGED_BY        VARCHAR NOT NULL,
    CHANGED_BY_TYPE   VARCHAR NOT NULL,
    MIGRATION         VARCHAR,
    PROJECT_ID        BIGINT,
    PROJECT_CODE      VARCHAR,
    PROJECT_NAME      VARCHAR,
    TIMEZONE          VARCHAR,
    DEFAULT_POOL      VARCHAR,
    MAX_RUNNING_TASKS INTEGER,
    ACTIVE_FLAG       VARCHAR,
    CREATED_BY        VARCHAR,
    CREATED_AT        TIMESTAMP,
    UPDATED_BY        VARCHAR,
    UPDATED_AT        TIMESTAMP,
    ROW_CHANGED_AT    TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_aud_cfg_projects_history_row ON AUD_CFG_PROJECTS_HISTORY (PROJECT_ID,CHANGE_ID);
CREATE INDEX ix_aud_cfg_projects_history_current
ON AUD_CFG_PROJECTS_HISTORY (PROJECT_ID)
WHERE CURRENT_FLAG='Y';

-- The database connections each running process may use.
CREATE TABLE SYS_CONNECTION_RESERVATIONS (
    RESERVATION_ID         VARCHAR PRIMARY KEY,
    PROCESS_TYPE           VARCHAR NOT NULL CHECK (PROCESS_TYPE IN ('CONTROLLER','UI','RUN')),
    HOST                   VARCHAR NOT NULL,
    PROCESS_ID             INTEGER NOT NULL,
    PROCESS_BIRTH          VARCHAR NOT NULL,
    POOL_CONNECTIONS       INTEGER NOT NULL CHECK (POOL_CONNECTIONS > 0),
    SESSION_CONNECTIONS    INTEGER NOT NULL CHECK (SESSION_CONNECTIONS >= 0),
    LOCAL_TASK_CONNECTIONS INTEGER NOT NULL CHECK (LOCAL_TASK_CONNECTIONS >= 0),
    DATABASE_PROCESS_ID    INTEGER NOT NULL,
    BACKEND_STARTED_AT     TIMESTAMP NOT NULL,
    STARTED_AT             TIMESTAMP NOT NULL,
    HEARTBEAT_AT           TIMESTAMP NOT NULL,
    EXPIRES_AT             TIMESTAMP NOT NULL,
    STOPPED_AT             TIMESTAMP,
    STARTED_BY             VARCHAR NOT NULL,
    STARTED_BY_TYPE        VARCHAR NOT NULL,
    ROW_CHANGED_AT         TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_connection_reservations_active
ON SYS_CONNECTION_RESERVATIONS (EXPIRES_AT)
WHERE STOPPED_AT IS NULL;

-- Log files about to be deleted, recorded before the files are touched.
CREATE TABLE SYS_PENDING_LOG_DELETIONS (
    ATTEMPT_ID  BIGINT PRIMARY KEY,
    PROJECT_ID  BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    LOG_PATH    VARCHAR NOT NULL,
    RECORDED_AT TIMESTAMP NOT NULL
);

CREATE INDEX ix_pending_log_deletions_project ON SYS_PENDING_LOG_DELETIONS (PROJECT_ID, ATTEMPT_ID);

-- The last day each project was purged, in its own time zone.
CREATE TABLE SYS_LAST_PURGES (
    PROJECT_ID     BIGINT PRIMARY KEY REFERENCES CFG_PROJECTS(PROJECT_ID),
    PURGE_DATE     DATE NOT NULL,
    ROW_CHANGED_AT TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- The id of this Engine DB, which keeps its archived rows apart from another's.
CREATE TABLE SYS_ENGINE_IDENTITY (
    IDENTITY_ID INTEGER PRIMARY KEY CHECK (IDENTITY_ID=1),
    ENGINE_ID   VARCHAR NOT NULL
);

-- The archive being written before a purge, one per project, so an interrupted one can be
-- finished.
CREATE TABLE SYS_PENDING_ARCHIVES (
    PROJECT_ID  BIGINT PRIMARY KEY REFERENCES CFG_PROJECTS(PROJECT_ID),
    BATCH_ID    VARCHAR NOT NULL,
    DESTINATION VARCHAR NOT NULL,
    SCHEMA_NAME VARCHAR NOT NULL,
    BODY        VARCHAR NOT NULL,
    CREATED_AT  TIMESTAMP NOT NULL
);

-- Which Engine DB tables are copied to which warehouse, and the columns last copied.
CREATE TABLE SYS_CLONE_TABLES (
    MIRROR_ID        VARCHAR NOT NULL,
    TABLE_NAME       VARCHAR NOT NULL,
    SCHEMA_SHA256    VARCHAR NOT NULL DEFAULT '',
    INITIALIZED_FLAG VARCHAR NOT NULL DEFAULT 'N' CHECK (INITIALIZED_FLAG IN ('Y', 'N')),
    COPIED_AT        TIMESTAMP,
    PRIMARY KEY (MIRROR_ID, TABLE_NAME)
);

CREATE INDEX ix_clone_state_table ON SYS_CLONE_TABLES(TABLE_NAME,MIRROR_ID);

-- Changed rows still to be copied to a warehouse.
CREATE TABLE SYS_CLONE_CHANGES (
    MIRROR_ID  VARCHAR NOT NULL,
    TABLE_NAME VARCHAR NOT NULL,
    ROW_KEY    VARCHAR NOT NULL,
    VERSION    VARCHAR NOT NULL,
    PRIMARY KEY (MIRROR_ID, TABLE_NAME, ROW_KEY),
    FOREIGN KEY (MIRROR_ID, TABLE_NAME) REFERENCES SYS_CLONE_TABLES(MIRROR_ID, TABLE_NAME)
);

-- Each re-parse of a pipeline, what it found, and the last good definition that runs start from.
CREATE TABLE AUD_PIPELINE_REPARSES (
    REPARSE_ID          INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_ID          BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    PIPELINE_ID         BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    REPARSED_AT         TIMESTAMP NOT NULL,
    REPARSED_BY         VARCHAR NOT NULL,
    REPARSED_BY_TYPE    VARCHAR NOT NULL,
    STATUS              VARCHAR NOT NULL CHECK (STATUS IN ('SUCCESS','FAILED')),
    METADATA_VERSION    VARCHAR NOT NULL,
    METADATA_SNAPSHOT   VARCHAR,
    SNAPSHOT_REPARSE_ID BIGINT,
    BUNDLE_ID           VARCHAR REFERENCES AUD_PROJECT_BUNDLES(BUNDLE_ID),
    FINDINGS            VARCHAR NOT NULL,
    UNIQUE (REPARSE_ID,PIPELINE_ID),
    FOREIGN KEY (SNAPSHOT_REPARSE_ID, PIPELINE_ID)
        REFERENCES AUD_PIPELINE_REPARSES(REPARSE_ID, PIPELINE_ID),
    CHECK ((METADATA_SNAPSHOT IS NOT NULL AND SNAPSHOT_REPARSE_ID IS NULL)
        OR (METADATA_SNAPSHOT IS NULL AND SNAPSHOT_REPARSE_ID IS NOT NULL)),
    CHECK (STATUS <> 'SUCCESS' OR BUNDLE_ID IS NOT NULL)
);

CREATE INDEX ix_pipeline_reparse_latest
ON AUD_PIPELINE_REPARSES(PIPELINE_ID, REPARSE_ID DESC, PROJECT_ID);
CREATE INDEX ix_pipeline_reparse_good
ON AUD_PIPELINE_REPARSES(PIPELINE_ID, REPARSE_ID DESC)
WHERE STATUS='SUCCESS';
CREATE INDEX ix_pipeline_reparse_reference ON AUD_PIPELINE_REPARSES(SNAPSHOT_REPARSE_ID);
CREATE INDEX ix_pipeline_reparse_bundle ON AUD_PIPELINE_REPARSES(BUNDLE_ID);
CREATE INDEX ix_pipeline_reparse_age ON AUD_PIPELINE_REPARSES(PROJECT_ID,REPARSED_AT,REPARSE_ID);

-- Which project owns each team table: claimed by the first project migration that changes it.
CREATE TABLE SYS_TEAM_TABLES (
    TABLE_NAME VARCHAR PRIMARY KEY CHECK (TABLE_NAME = upper(TABLE_NAME)),
    PROJECT_ID BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    MIGRATION  VARCHAR NOT NULL,
    CLAIMED_BY VARCHAR NOT NULL,
    CLAIMED_AT TIMESTAMP NOT NULL
);

CREATE INDEX ix_team_tables_project ON SYS_TEAM_TABLES (PROJECT_ID);

-- The holidays of each business calendar.
CREATE TABLE CFG_CALENDAR_HOLIDAYS (
    HOLIDAY_ID   INTEGER PRIMARY KEY AUTOINCREMENT,
    CALENDAR_ID  BIGINT NOT NULL REFERENCES CFG_CALENDARS(CALENDAR_ID),
    HOLIDAY_DATE DATE NOT NULL,
    HOLIDAY_NAME VARCHAR,
    ACTIVE_FLAG  VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY   VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT   TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00'),
    UPDATED_BY   VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT   TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00'),
    CONSTRAINT ck_holidays_active CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_holidays_date CHECK (HOLIDAY_DATE = date(HOLIDAY_DATE))
);

CREATE UNIQUE INDEX ux_holidays_date ON CFG_CALENDAR_HOLIDAYS (CALENDAR_ID, HOLIDAY_DATE);

-- Immutable versions of CFG_CALENDARS rows.
CREATE TABLE AUD_CFG_CALENDARS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMP NOT NULL,
    VALID_TO        TIMESTAMP NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    CALENDAR_ID     BIGINT,
    PROJECT_ID      BIGINT,
    CALENDAR_CODE   VARCHAR,
    CALENDAR_NAME   VARCHAR,
    WEEKEND_DAYS    VARCHAR,
    ACTIVE_FLAG     VARCHAR,
    CREATED_BY      VARCHAR,
    CREATED_AT      TIMESTAMP,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMP,
    ROW_CHANGED_AT  TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_sql_edits_calendars
ON AUD_CFG_CALENDARS_HISTORY(PROJECT_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';

-- Immutable versions of CFG_CALENDAR_HOLIDAYS rows.
CREATE TABLE AUD_CFG_CALENDAR_HOLIDAYS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMP NOT NULL,
    VALID_TO        TIMESTAMP NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    HOLIDAY_ID      BIGINT,
    CALENDAR_ID     BIGINT,
    HOLIDAY_DATE    DATE,
    HOLIDAY_NAME    VARCHAR,
    ACTIVE_FLAG     VARCHAR,
    CREATED_BY      VARCHAR,
    CREATED_AT      TIMESTAMP,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMP,
    ROW_CHANGED_AT  TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_sql_edits_calendar_holidays
ON AUD_CFG_CALENDAR_HOLIDAYS_HISTORY(CALENDAR_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';

-- What a task does with each kind of bad value, per column: one row per line of
-- config/load_rules.csv.
CREATE TABLE CFG_LOAD_RULES (
    LOAD_RULE_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID  BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    TASK_ID      BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    COLUMN_NAME  VARCHAR,
    PROBLEM      VARCHAR NOT NULL,
    ACTION       VARCHAR NOT NULL,
    ROW_LIMIT    VARCHAR,
    DATE_FORMAT  VARCHAR,
    TIMEZONE     VARCHAR,
    ACTIVE_FLAG  VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY   VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT   TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY   VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT   TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT ck_load_rules_problem CHECK (PROBLEM IN (
        'TEXT_TOO_LONG','BAD_DATE','BAD_NUMBER','BAD_VALUE',
        'EMPTY_TEXT','VALUE_CHANGES','NULL_VALUE','NULL_KEY','DUPLICATE_KEY'
    )),
    CONSTRAINT ck_load_rules_action CHECK (ACTION IN ('FAIL','LOAD','REJECT','TRIM','SET_NULL')),
    CONSTRAINT ck_load_rules_active CHECK (ACTIVE_FLAG IN ('Y','N'))
);

CREATE UNIQUE INDEX ux_load_rules_column
ON CFG_LOAD_RULES (TASK_ID, COLUMN_NAME, PROBLEM)
WHERE COLUMN_NAME IS NOT NULL;
CREATE UNIQUE INDEX ux_load_rules_all_columns
ON CFG_LOAD_RULES (TASK_ID, PROBLEM)
WHERE COLUMN_NAME IS NULL;
CREATE INDEX ix_load_rules_pipeline ON CFG_LOAD_RULES (PIPELINE_ID);

-- Immutable versions of CFG_LOAD_RULES rows.
CREATE TABLE AUD_CFG_LOAD_RULES_HISTORY (
    CHANGE_ID       INTEGER PRIMARY KEY,
    VALID_FROM      TIMESTAMP NOT NULL,
    VALID_TO        TIMESTAMP NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    LOAD_RULE_ID    INTEGER,
    PIPELINE_ID     BIGINT,
    TASK_ID         BIGINT,
    COLUMN_NAME     VARCHAR,
    PROBLEM         VARCHAR,
    ACTION          VARCHAR,
    ROW_LIMIT       VARCHAR,
    DATE_FORMAT     VARCHAR,
    TIMEZONE        VARCHAR,
    ACTIVE_FLAG     VARCHAR,
    CREATED_BY      VARCHAR,
    CREATED_AT      TIMESTAMP,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMP,
    ROW_CHANGED_AT  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00')
);

CREATE INDEX ix_history_load_rules
ON AUD_CFG_LOAD_RULES_HISTORY (LOAD_RULE_ID, CHANGE_ID);
CREATE UNIQUE INDEX ux_history_load_rules_current
ON AUD_CFG_LOAD_RULES_HISTORY (LOAD_RULE_ID)
WHERE CURRENT_FLAG = 'Y';
CREATE INDEX ix_sql_edits_load_rules
ON AUD_CFG_LOAD_RULES_HISTORY(PIPELINE_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';

-- Administrator announcements, shown as a banner on every page from their start until their
-- end, or until an administrator ends them.
CREATE TABLE AUD_ANNOUNCEMENTS (
    ANNOUNCEMENT_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    LEVEL           VARCHAR NOT NULL CHECK (LEVEL IN ('INFO','WARNING','CRITICAL')),
    MESSAGE         VARCHAR NOT NULL,
    STARTS_AT       TIMESTAMP NOT NULL,
    ENDS_AT         TIMESTAMP,
    REASON          VARCHAR NOT NULL,
    CREATED_BY      VARCHAR NOT NULL,
    CREATED_BY_TYPE VARCHAR NOT NULL,
    CREATED_AT      TIMESTAMP NOT NULL,
    ENDED_BY        VARCHAR,
    ENDED_BY_TYPE   VARCHAR,
    ENDED_AT        TIMESTAMP,
    ROW_CHANGED_AT  TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CHECK (ENDS_AT IS NULL OR ENDS_AT > STARTS_AT)
);

CREATE INDEX ix_announcements_current ON AUD_ANNOUNCEMENTS (STARTS_AT) WHERE ENDED_AT IS NULL;

-- The files people uploaded, why any was refused, and the run that loaded each one.
CREATE TABLE AUD_UPLOADS (
    UPLOAD_ID        INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID      BIGINT REFERENCES CFG_PIPELINES(PIPELINE_ID),
    UPLOADED_BY      VARCHAR NOT NULL,
    FILE_NAME        VARCHAR NOT NULL,
    STORED_NAME      VARCHAR,
    ARCHIVE_LOCATION VARCHAR,
    ARCHIVED_AT      TIMESTAMP,
    SHA256           VARCHAR,
    SIZE_BYTES       BIGINT NOT NULL,
    PIPELINE_RUN_ID  BIGINT REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    STATUS           VARCHAR NOT NULL CHECK (STATUS IN ('QUEUED','REFUSED','LOADED','FAILED')),
    REASON           VARCHAR,
    UPLOADED_AT      TIMESTAMP NOT NULL,
    TAKEN_AT         TIMESTAMP,
    ENDED_AT         TIMESTAMP,
    CHECK ((STORED_NAME IS NULL) = (SHA256 IS NULL)),
    CHECK ((ARCHIVE_LOCATION IS NULL) = (ARCHIVED_AT IS NULL))
);

CREATE INDEX ix_uploads_pipeline_queue
ON AUD_UPLOADS(PIPELINE_ID, UPLOAD_ID)
WHERE STATUS='QUEUED' AND PIPELINE_RUN_ID IS NULL;
CREATE INDEX ix_uploads_run ON AUD_UPLOADS(PIPELINE_RUN_ID,UPLOAD_ID);
CREATE INDEX ix_uploads_content ON AUD_UPLOADS(PIPELINE_ID,SHA256,STATUS);
CREATE INDEX ix_uploads_retention
ON AUD_UPLOADS(ENDED_AT, UPLOAD_ID)
WHERE ENDED_AT IS NOT NULL AND ARCHIVE_LOCATION IS NULL AND STORED_NAME IS NOT NULL;
CREATE INDEX ix_uploads_seed_handover
ON AUD_UPLOADS(PIPELINE_RUN_ID, UPLOAD_ID)
WHERE STATUS='LOADED';

-- Each load of a seed file into its table, failed ones included.
CREATE TABLE AUD_SEED_LOADS (
    PROJECT_ID     BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    CATALOG_NAME   VARCHAR NOT NULL,
    SCHEMA_NAME    VARCHAR NOT NULL,
    TABLE_NAME     VARCHAR NOT NULL,
    CONTENT_SHA256 VARCHAR NOT NULL,
    SEED_LOAD_ID   VARCHAR PRIMARY KEY,
    STATUS         VARCHAR NOT NULL CHECK (STATUS IN ('UNCHANGED','LOADED','LOCKED','FAILED')),
    ERROR_MESSAGE  VARCHAR,
    CREATED_BY     VARCHAR NOT NULL,
    CREATED_AT     TIMESTAMP NOT NULL,
    CHECK ((STATUS='FAILED' AND ERROR_MESSAGE IS NOT NULL)
        OR (STATUS<>'FAILED' AND ERROR_MESSAGE IS NULL))
);

CREATE INDEX ix_seed_loads_latest
ON AUD_SEED_LOADS (PROJECT_ID,
    CATALOG_NAME,
    SCHEMA_NAME,
    TABLE_NAME,
    CREATED_AT DESC,
    SEED_LOAD_ID DESC);

-- The people whose data must stay out of the warehouse. An entry can only be lifted, never
-- changed.
CREATE TABLE AUD_ERASURE_SUBJECTS (
    PROJECT_ID        BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    TABLE_NAME        VARCHAR NOT NULL,
    COLUMN_NAME       VARCHAR NOT NULL,
    SUBJECT_KEY       VARCHAR NOT NULL,
    ERASURE_ACTION    VARCHAR NOT NULL DEFAULT 'DROP'
        CHECK (ERASURE_ACTION IN ('DROP','ANONYMIZE')),
    KEY_HMAC          VARCHAR NOT NULL CHECK (length(KEY_HMAC)=64),
    PRIVACY_KEY_CHECK VARCHAR NOT NULL CHECK (length(PRIVACY_KEY_CHECK)=64),
    ACTIVE_FLAG       VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    REASON            VARCHAR NOT NULL CHECK (length(trim(REASON))>0),
    CREATED_BY        VARCHAR NOT NULL,
    CREATED_AT        TIMESTAMP NOT NULL,
    LIFTED_BY         VARCHAR,
    LIFTED_AT         TIMESTAMP,
    LIFT_REASON       VARCHAR,
    PRIMARY KEY (PROJECT_ID,TABLE_NAME,COLUMN_NAME,KEY_HMAC,CREATED_AT),
    CHECK ((ACTIVE_FLAG='Y' AND LIFTED_BY IS NULL AND LIFTED_AT IS NULL AND LIFT_REASON IS NULL)
        OR (ACTIVE_FLAG='N'
            AND LIFTED_BY IS NOT NULL
            AND LIFTED_AT IS NOT NULL
            AND LIFT_REASON IS NOT NULL
            AND length(trim(LIFT_REASON))>0))
);

CREATE UNIQUE INDEX ux_erasure_active
ON AUD_ERASURE_SUBJECTS (PROJECT_ID, TABLE_NAME, COLUMN_NAME, KEY_HMAC)
WHERE ACTIVE_FLAG='Y';
CREATE INDEX ix_erasure_project_active
ON AUD_ERASURE_SUBJECTS(PROJECT_ID, KEY_HMAC)
WHERE ACTIVE_FLAG='Y';
CREATE INDEX ix_erasure_privacy ON AUD_ERASURE_SUBJECTS (PROJECT_ID,PRIVACY_KEY_CHECK);

-- Edits, locks and unlocks of protected rows, recorded before the warehouse is changed. Values
-- are kept only as hashes.
CREATE TABLE AUD_PROTECTION_EVENTS (
    PROTECTION_EVENT_ID   INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_ID            BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    TARGET_NAME           VARCHAR NOT NULL,
    REQUEST_ID            VARCHAR NOT NULL,
    ATTEMPT_ID            BIGINT,
    EVENT_TYPE            VARCHAR NOT NULL
        CHECK (EVENT_TYPE IN ('ENABLE',
            'KEY',
            'VERSION',
            'SOFT_DELETE',
            'WRITE',
            'LOCK',
            'UNLOCK',
            'REHASH',
            'HARD_DELETE',
            'ERASURE')),
    PRIVACY_KEY_CHECK     VARCHAR NOT NULL CHECK (length(PRIVACY_KEY_CHECK)=64),
    KEY_HASH              VARCHAR CHECK (KEY_HASH IS NULL OR length(KEY_HASH)=64),
    COLUMN_NAMES          VARCHAR NOT NULL,
    VALUE_HASHES          VARCHAR NOT NULL,
    STATUS                VARCHAR NOT NULL
        CHECK (STATUS IN ('PENDING', 'COMMITTED', 'ABANDONED')),
    CREATED_BY            VARCHAR NOT NULL,
    CREATED_AT            TIMESTAMP NOT NULL,
    RECOVERING_ATTEMPT_ID BIGINT,
    RECOVERED_BY          VARCHAR,
    UPLOAD_ID             BIGINT REFERENCES AUD_UPLOADS(UPLOAD_ID),
    CHECK (UPLOAD_ID IS NULL OR EVENT_TYPE IN ('ENABLE','KEY','VERSION','WRITE','LOCK','UNLOCK')),
    CHECK ((STATUS='PENDING'
        AND KEY_HASH IS NOT NULL
        AND RECOVERED_BY IS NULL
        AND RECOVERING_ATTEMPT_ID IS NULL)
        OR (STATUS<>'PENDING' AND KEY_HASH IS NULL)),
    CHECK (RECOVERING_ATTEMPT_ID IS NULL OR RECOVERED_BY IS NOT NULL)
);

CREATE INDEX ix_protection_privacy ON AUD_PROTECTION_EVENTS (PROJECT_ID,PRIVACY_KEY_CHECK);
CREATE INDEX ix_protection_attempt
ON AUD_PROTECTION_EVENTS (ATTEMPT_ID, PROJECT_ID, REQUEST_ID)
WHERE STATUS='PENDING' AND ATTEMPT_ID IS NOT NULL;
CREATE INDEX ix_protection_request
ON AUD_PROTECTION_EVENTS (PROJECT_ID, TARGET_NAME, REQUEST_ID, PROTECTION_EVENT_ID);
CREATE INDEX ix_protection_recovery ON AUD_PROTECTION_EVENTS (PROJECT_ID,TARGET_NAME,STATUS,
    PROTECTION_EVENT_ID);
CREATE INDEX ix_protection_keys ON AUD_PROTECTION_EVENTS (PROJECT_ID,TARGET_NAME,KEY_HASH,
    PROTECTION_EVENT_ID);
CREATE INDEX ix_protection_final_target
ON AUD_PROTECTION_EVENTS (PROJECT_ID, TARGET_NAME, PROTECTION_EVENT_ID DESC, REQUEST_ID)
WHERE STATUS<>'PENDING';
CREATE UNIQUE INDEX ux_protection_final
ON AUD_PROTECTION_EVENTS (PROJECT_ID, REQUEST_ID)
WHERE STATUS<>'PENDING';

-- A run's immutable parameter overrides, read by every attempt of the run. A repeated start
-- with the same REQUEST_KEY returns that run; a different payload (REQUEST_DIGEST) is refused.
CREATE TABLE AUD_RUN_PARAMETER_OVERRIDES (
    PIPELINE_RUN_ID BIGINT PRIMARY KEY REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID)
    ON DELETE CASCADE,
    PROJECT_ID      BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    REQUEST_KEY     VARCHAR,
    REQUEST_DIGEST  VARCHAR NOT NULL,
    OVERRIDES       VARCHAR NOT NULL,
    CREATED_BY      VARCHAR NOT NULL,
    CREATED_BY_TYPE VARCHAR NOT NULL,
    CREATED_AT      TIMESTAMP NOT NULL,
    UNIQUE (PROJECT_ID, REQUEST_KEY)
);

-- Where a project's alerts are sent: email recipients, or the names of the variables holding a
-- webhook or Slack address.
CREATE TABLE CFG_ALERT_CHANNELS (
    CHANNEL_ID       INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_ID       BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    CHANNEL_NAME     VARCHAR NOT NULL,
    CHANNEL_TYPE     VARCHAR NOT NULL CHECK (CHANNEL_TYPE IN ('EMAIL','WEBHOOK','SLACK')),
    URL_SECRET       VARCHAR,
    SIGNING_SECRET   VARCHAR,
    RECIPIENTS       VARCHAR,
    DEFAULT_ALERT_ON VARCHAR,
    ACTIVE_FLAG      VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT       TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT       TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UNIQUE (PROJECT_ID, CHANNEL_NAME),
    CHECK (URL_SECRET GLOB '[A-Za-z_]*' AND URL_SECRET NOT GLOB '*[^A-Za-z0-9_]*'),
    CHECK (SIGNING_SECRET GLOB '[A-Za-z_]*' AND SIGNING_SECRET NOT GLOB '*[^A-Za-z0-9_]*'),
    CHECK ((CHANNEL_TYPE='EMAIL'
        AND RECIPIENTS IS NOT NULL
        AND URL_SECRET IS NULL
        AND SIGNING_SECRET IS NULL)
        OR (CHANNEL_TYPE IN ('WEBHOOK',
            'SLACK')
                AND RECIPIENTS IS NULL
                AND URL_SECRET IS NOT NULL
                AND SIGNING_SECRET IS NOT NULL))
);

-- Answers kept so that an agent can safely repeat a request.
CREATE TABLE SYS_AGENT_REQUEST_RECEIPTS (
    CREDENTIAL_TOKEN_ID BIGINT NOT NULL,
    REQUEST_KEY         VARCHAR NOT NULL,
    COMPLETED_FLAG      VARCHAR NOT NULL CHECK (COMPLETED_FLAG IN ('Y', 'N')),
    ACTION              VARCHAR NOT NULL,
    REQUEST_SHA256      VARCHAR NOT NULL CHECK (length(REQUEST_SHA256)=64),
    ATTEMPT_ID          BIGINT,
    CREDENTIAL_SHA256   VARCHAR CHECK (length(CREDENTIAL_SHA256)=64),
    RESULT              VARCHAR NOT NULL,
    CREATED_BY          VARCHAR NOT NULL,
    CREATED_BY_TYPE     VARCHAR NOT NULL,
    CREATED_AT          TIMESTAMP NOT NULL,
    RETRY_UNTIL         TIMESTAMP NOT NULL,
    PRIMARY KEY (CREDENTIAL_TOKEN_ID, REQUEST_KEY, COMPLETED_FLAG)
);

CREATE INDEX ix_agent_request_receipts_retention
ON SYS_AGENT_REQUEST_RECEIPTS(RETRY_UNTIL, CREDENTIAL_TOKEN_ID, REQUEST_KEY);

-- Source positions a COMMIT_POSITIONS=RUN task reached, held until its run ends SUCCESS.
CREATE TABLE SYS_HELD_POSITIONS (
    HELD_POSITION_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_RUN_ID  BIGINT NOT NULL REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    TASK_ID          BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    TASK_RUN_ID      BIGINT NOT NULL REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    POSITION_TYPE    VARCHAR NOT NULL
        CHECK (POSITION_TYPE IN ('OFFSET', 'EVENT_KEY', 'EVENT_FILE')),
    OFFSET_TYPE      VARCHAR
        CHECK (OFFSET_TYPE IN ('NUMBER', 'TEXT', 'TIMESTAMP', 'PARTITIONS')),
    POSITION_VALUE   VARCHAR,
    CREATED_BY       VARCHAR NOT NULL,
    CREATED_BY_TYPE  VARCHAR NOT NULL,
    CREATED_AT       TIMESTAMP NOT NULL,
    CHECK ((POSITION_TYPE = 'OFFSET' AND OFFSET_TYPE IS NOT NULL)
        OR (POSITION_TYPE <> 'OFFSET' AND OFFSET_TYPE IS NULL AND POSITION_VALUE IS NOT NULL))
);

CREATE INDEX ix_held_positions_run ON SYS_HELD_POSITIONS(PIPELINE_RUN_ID, HELD_POSITION_ID);
CREATE INDEX ix_held_positions_task_run ON SYS_HELD_POSITIONS(TASK_RUN_ID);
CREATE INDEX ix_held_positions_task ON SYS_HELD_POSITIONS(TASK_ID, CREATED_AT);
CREATE INDEX ix_held_positions_created ON SYS_HELD_POSITIONS(CREATED_AT, HELD_POSITION_ID);

-- Temporary warehouse tables that could not be dropped, and when they were dropped later.
CREATE TABLE AUD_SCRATCH_LEFTOVERS (
    SCRATCH_LEFTOVER_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_ID          BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    TARGET_KEY          VARCHAR NOT NULL,
    TARGET_NAME         VARCHAR NOT NULL,
    SCRATCH_OBJECT      VARCHAR NOT NULL,
    EVENT_TYPE          VARCHAR NOT NULL CHECK (EVENT_TYPE IN ('LEFT_BEHIND', 'DROPPED')),
    ATTEMPT_ID          BIGINT,
    TASK_RUN_ID         BIGINT,
    ERROR_MESSAGE       VARCHAR,
    CREATED_BY          VARCHAR NOT NULL,
    CREATED_BY_TYPE     VARCHAR NOT NULL,
    CREATED_AT          TIMESTAMP NOT NULL
);

CREATE INDEX ix_scratch_leftovers_target
ON AUD_SCRATCH_LEFTOVERS(PROJECT_ID, TARGET_KEY, SCRATCH_OBJECT, SCRATCH_LEFTOVER_ID);
CREATE INDEX ix_scratch_leftovers_retention
ON AUD_SCRATCH_LEFTOVERS(PROJECT_ID, CREATED_AT, SCRATCH_LEFTOVER_ID);

-- How many rows each load rule touched, per attempt, column and problem.
CREATE TABLE AUD_LOAD_RULE_COUNTS (
    LOAD_RULE_COUNT_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_ID         BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    PIPELINE_RUN_ID    BIGINT NOT NULL REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    TASK_RUN_ID        BIGINT NOT NULL REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    ATTEMPT_ID         BIGINT NOT NULL REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    COLUMN_NAME        VARCHAR NOT NULL,
    PROBLEM            VARCHAR NOT NULL CHECK (PROBLEM IN (
        'TEXT_TOO_LONG','BAD_DATE','BAD_NUMBER','BAD_VALUE',
        'EMPTY_TEXT','VALUE_CHANGES','NULL_VALUE','NULL_KEY','DUPLICATE_KEY'
    )),
    ACTION             VARCHAR NOT NULL CHECK (ACTION IN (
        'FAIL','LOAD','REJECT','TRIM','SET_NULL'
    )),
    ROW_COUNT          BIGINT NOT NULL CHECK (ROW_COUNT >= 0),
    CREATED_BY         VARCHAR NOT NULL,
    CREATED_BY_TYPE    VARCHAR NOT NULL,
    CREATED_AT         TIMESTAMP NOT NULL
);

CREATE INDEX ix_load_rule_counts_attempt ON AUD_LOAD_RULE_COUNTS(ATTEMPT_ID);
CREATE INDEX ix_load_rule_counts_task_run ON AUD_LOAD_RULE_COUNTS(TASK_RUN_ID);
CREATE INDEX ix_load_rule_counts_pipeline_run ON AUD_LOAD_RULE_COUNTS(PIPELINE_RUN_ID);
CREATE INDEX ix_load_rule_counts_retention
ON AUD_LOAD_RULE_COUNTS(PROJECT_ID, CREATED_AT, LOAD_RULE_COUNT_ID);

-- Each alert sent about a run, and the run's ending as the alert reported it.
CREATE TABLE AUD_ALERT_DELIVERIES (
    DELIVERY_ID       INTEGER PRIMARY KEY AUTOINCREMENT,
    CHANNEL_ID        BIGINT NOT NULL REFERENCES CFG_ALERT_CHANNELS(CHANNEL_ID),
    PIPELINE_RUN_ID   BIGINT NOT NULL REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    SOURCE_RUN_ID     BIGINT NOT NULL,
    SOURCE_TASK_ID    BIGINT REFERENCES CFG_TASKS(TASK_ID),
    SOURCE_ATTEMPT_ID BIGINT,
    TASK_RUN_ID       BIGINT REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    ALERT_ID          VARCHAR NOT NULL,
    TRIGGER           VARCHAR NOT NULL,
    ATTEMPT_NUMBER    INTEGER NOT NULL CHECK (ATTEMPT_NUMBER BETWEEN 1 AND 4),
    STATUS            VARCHAR NOT NULL
        CHECK (STATUS IN ('ADMITTED', 'STARTED', 'SENDING', 'SENT', 'RETRY', 'FAILED')),
    HTTP_STATUS       INTEGER,
    ERROR_CLASS       VARCHAR,
    CREATED_BY        VARCHAR NOT NULL,
    CREATED_BY_TYPE   VARCHAR NOT NULL,
    CREATED_AT        TIMESTAMP NOT NULL,
    ENDING_SNAPSHOT   VARCHAR
);

CREATE INDEX ix_alert_event_delivery_run ON AUD_ALERT_DELIVERIES(PIPELINE_RUN_ID,DELIVERY_ID);
CREATE INDEX ix_alert_event_delivery_source
ON AUD_ALERT_DELIVERIES(SOURCE_RUN_ID,DELIVERY_ID);
CREATE INDEX ix_alert_event_delivery_task ON AUD_ALERT_DELIVERIES(TASK_RUN_ID);
CREATE INDEX ix_alert_event_delivery_event
ON AUD_ALERT_DELIVERIES(CHANNEL_ID, ALERT_ID, ATTEMPT_NUMBER, DELIVERY_ID);
CREATE UNIQUE INDEX ux_alert_event_delivery_admission
ON AUD_ALERT_DELIVERIES(CHANNEL_ID, ALERT_ID)
WHERE STATUS='ADMITTED';

-- Actor-attributed versions of administrator-owned channel definitions.
CREATE TABLE AUD_CFG_ALERT_CHANNELS_HISTORY (
    CHANGE_ID        BIGINT PRIMARY KEY,
    VALID_FROM       TIMESTAMP NOT NULL,
    VALID_TO         TIMESTAMP NOT NULL,
    CURRENT_FLAG     VARCHAR NOT NULL,
    OPERATION        VARCHAR NOT NULL,
    CHANGED_BY       VARCHAR NOT NULL,
    CHANGED_BY_TYPE  VARCHAR NOT NULL,
    MIGRATION        VARCHAR,
    CHANNEL_ID       BIGINT,
    PROJECT_ID       BIGINT,
    CHANNEL_NAME     VARCHAR,
    CHANNEL_TYPE     VARCHAR,
    URL_SECRET       VARCHAR,
    SIGNING_SECRET   VARCHAR,
    RECIPIENTS       VARCHAR,
    DEFAULT_ALERT_ON VARCHAR,
    ACTIVE_FLAG      VARCHAR,
    CREATED_BY       VARCHAR,
    CREATED_AT       TIMESTAMP,
    UPDATED_BY       VARCHAR,
    UPDATED_AT       TIMESTAMP,
    ROW_CHANGED_AT   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_alert_channel_history_project
ON AUD_CFG_ALERT_CHANNELS_HISTORY(PROJECT_ID, VALID_TO)
WHERE CURRENT_FLAG='N';

-- Roles are named sets of actions. The four built-in roles keep the CAN_* meaning they had as
-- pipeline grant permissions; custom roles list their actions in CFG_ROLE_ACTIONS.
CREATE TABLE CFG_ROLES (
    ROLE_ID       INTEGER PRIMARY KEY AUTOINCREMENT,
    ROLE_NAME     VARCHAR NOT NULL UNIQUE CHECK (length(trim(ROLE_NAME)) BETWEEN 1 AND 64),
    DESCRIPTION   VARCHAR,
    BUILT_IN_FLAG VARCHAR NOT NULL DEFAULT 'N' CHECK (BUILT_IN_FLAG IN ('Y','N')),
    ACTIVE_FLAG   VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY    VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY    VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- What each role may do, one action per row. ACTIVE_FLAG 'N' takes an action away without
-- deleting it.
CREATE TABLE CFG_ROLE_ACTIONS (
    ROLE_ACTION_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    ROLE_ID        BIGINT NOT NULL REFERENCES CFG_ROLES(ROLE_ID),
    ACTION_NAME    VARCHAR NOT NULL,
    ACTIVE_FLAG    VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY     VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY     VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE UNIQUE INDEX ux_role_action ON CFG_ROLE_ACTIONS (ROLE_ID, ACTION_NAME) WHERE ACTIVE_FLAG='Y';

-- Who has which role or action, and where: the whole deployment, an environment, a project or
-- part of one.
CREATE TABLE CFG_ACCESS_GRANTS (
    ACCESS_GRANT_ID  INTEGER PRIMARY KEY AUTOINCREMENT,
    GROUP_ID         BIGINT REFERENCES CFG_GROUPS(GROUP_ID),
    ACCOUNT_ID       BIGINT REFERENCES CFG_ACCOUNTS(ACCOUNT_ID),
    ACCOUNT_ROLE     VARCHAR CHECK (ACCOUNT_ROLE IN ('VIEWER','OPERATOR','DEVELOPER')),
    ROLE_NAME        VARCHAR REFERENCES CFG_ROLES(ROLE_NAME),
    ACTION_NAME      VARCHAR,
    ENVIRONMENT_TYPE VARCHAR
        CHECK (ENVIRONMENT_TYPE IN ('DEV', 'SIT', 'UAT', 'PROD', 'SANDBOX', 'CUSTOM')),
    PROJECT_ID       BIGINT REFERENCES CFG_PROJECTS(PROJECT_ID),
    PIPELINE_CODE    VARCHAR,
    TAG              VARCHAR,
    ACTIVE_FLAG      VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (PROJECT_ID, PIPELINE_CODE)
        REFERENCES CFG_PIPELINES(PROJECT_ID, PIPELINE_CODE) DEFERRABLE INITIALLY DEFERRED,
    CHECK ((CASE
        WHEN GROUP_ID IS NULL THEN 0
        ELSE 1 END + CASE
        WHEN ACCOUNT_ID IS NULL THEN 0
        ELSE 1 END + CASE
        WHEN ACCOUNT_ROLE IS NULL THEN 0
        ELSE 1 END)=1),
    CHECK ((ROLE_NAME IS NULL) <> (ACTION_NAME IS NULL)),
    CHECK (ENVIRONMENT_TYPE IS NULL OR PROJECT_ID IS NULL),
    CHECK (PROJECT_ID IS NOT NULL OR (PIPELINE_CODE IS NULL AND TAG IS NULL)),
    CHECK (PIPELINE_CODE IS NULL OR TAG IS NULL)
);

CREATE INDEX ix_access_grants_project ON CFG_ACCESS_GRANTS (PROJECT_ID) WHERE ACTIVE_FLAG='Y';
CREATE UNIQUE INDEX ux_access_builtin_level
ON CFG_ACCESS_GRANTS ( COALESCE(ENVIRONMENT_TYPE, ''),
    COALESCE(PROJECT_ID, 0),
    COALESCE(PIPELINE_CODE, ''),
    COALESCE(TAG, ''),
    COALESCE(GROUP_ID, 0),
    COALESCE(ACCOUNT_ID, 0),
    COALESCE(ACCOUNT_ROLE, '') )
WHERE ACTIVE_FLAG='Y' AND ROLE_NAME IN ('CAN_VIEW', 'CAN_UPLOAD', 'CAN_RUN', 'CAN_MANAGE');
CREATE UNIQUE INDEX ux_access_grants_custom
ON CFG_ACCESS_GRANTS ( COALESCE(ENVIRONMENT_TYPE, ''),
    COALESCE(PROJECT_ID, 0),
    COALESCE(PIPELINE_CODE, ''),
    COALESCE(TAG, ''),
    COALESCE(GROUP_ID, 0),
    COALESCE(ACCOUNT_ID, 0),
    COALESCE(ACCOUNT_ROLE, ''),
    COALESCE(ROLE_NAME, ''),
    COALESCE(ACTION_NAME, '') )
WHERE ACTIVE_FLAG='Y' AND (ACTION_NAME IS NOT NULL OR ROLE_NAME NOT IN ('CAN_VIEW',
    'CAN_UPLOAD',
    'CAN_RUN',
    'CAN_MANAGE'));

-- Binding history keeps every pipeline grant version under its binding identity.
CREATE TABLE AUD_CFG_ACCESS_GRANTS_HISTORY (
    CHANGE_ID        BIGINT PRIMARY KEY,
    VALID_FROM       TIMESTAMP NOT NULL,
    VALID_TO         TIMESTAMP NOT NULL,
    CURRENT_FLAG     VARCHAR NOT NULL,
    OPERATION        VARCHAR NOT NULL,
    CHANGED_BY       VARCHAR NOT NULL,
    CHANGED_BY_TYPE  VARCHAR NOT NULL,
    MIGRATION        VARCHAR,
    ACCESS_GRANT_ID  BIGINT,
    GROUP_ID         BIGINT,
    ACCOUNT_ID       BIGINT,
    ACCOUNT_ROLE     VARCHAR,
    ROLE_NAME        VARCHAR,
    ACTION_NAME      VARCHAR,
    ENVIRONMENT_TYPE VARCHAR,
    PROJECT_ID       BIGINT,
    PIPELINE_CODE    VARCHAR,
    TAG              VARCHAR,
    ACTIVE_FLAG      VARCHAR,
    CREATED_BY       VARCHAR,
    CREATED_AT       TIMESTAMP,
    UPDATED_BY       VARCHAR,
    UPDATED_AT       TIMESTAMP,
    ROW_CHANGED_AT   TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_access_grants_history_retention
ON AUD_CFG_ACCESS_GRANTS_HISTORY (PROJECT_ID, VALID_TO)
WHERE CURRENT_FLAG='N';

-- Actor-attributed versions of roles and their actions.
CREATE TABLE AUD_CFG_ROLES_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMP NOT NULL,
    VALID_TO        TIMESTAMP NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    ROLE_ID         BIGINT,
    ROLE_NAME       VARCHAR,
    DESCRIPTION     VARCHAR,
    BUILT_IN_FLAG   VARCHAR,
    ACTIVE_FLAG     VARCHAR,
    CREATED_BY      VARCHAR,
    CREATED_AT      TIMESTAMP,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMP,
    ROW_CHANGED_AT  TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- Actor-attributed versions of each action included in a custom role.
CREATE TABLE AUD_CFG_ROLE_ACTIONS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMP NOT NULL,
    VALID_TO        TIMESTAMP NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    ROLE_ACTION_ID  BIGINT,
    ROLE_ID         BIGINT,
    ACTION_NAME     VARCHAR,
    ACTIVE_FLAG     VARCHAR,
    CREATED_BY      VARCHAR,
    CREATED_AT      TIMESTAMP,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMP,
    ROW_CHANGED_AT  TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- Built-in rows: the default pool and project, the four built-in roles, the default
-- project's viewer and operator bindings, the first history version of each, and this
-- Engine DB's identity.

INSERT INTO CFG_POOLS (POOL_NAME, DESCRIPTION) VALUES ('default', 'Deployment default pool');

INSERT INTO CFG_PROJECTS (PROJECT_CODE, PROJECT_NAME, TIMEZONE, DEFAULT_POOL, MAX_RUNNING_TASKS)
VALUES ('default', 'Default project', 'UTC', 'default', 8);

INSERT INTO CFG_ROLES (ROLE_NAME, DESCRIPTION, BUILT_IN_FLAG) VALUES
    ('CAN_VIEW', 'Read pipelines, runs, logs and the catalog', 'Y'),
    ('CAN_UPLOAD', 'CAN_VIEW and upload stewarded files', 'Y'),
    ('CAN_RUN', 'CAN_UPLOAD and start, stop and recover runs', 'Y'),
    ('CAN_MANAGE', 'CAN_RUN and manage access and definitions', 'Y');

-- CAN_VIEW and every higher built-in role read pipelines, runs, logs and the catalog.
INSERT INTO CFG_ROLE_ACTIONS (ROLE_ID, ACTION_NAME)
SELECT r.ROLE_ID, v.column1 FROM CFG_ROLES r, (VALUES
    ('attempt'),
    ('audit'),
    ('capabilities'),
    ('catalog gaps'),
    ('catalog page'),
    ('control-request'),
    ('data provenance'),
    ('docs-version check'),
    ('explain'),
    ('graph'),
    ('history'),
    ('insights'),
    ('items'),
    ('lineage'),
    ('log events'),
    ('logs'),
    ('monitor'),
    ('offset'),
    ('pipeline'),
    ('pipeline re-parse history'),
    ('pipelines'),
    ('rehash plan'),
    ('run detail'),
    ('run statistics'),
    ('reject breakdown'),
    ('run log'),
    ('run zip'),
    ('schedule preview'),
    ('search'),
    ('status'),
    ('steps'),
    ('task'),
    ('upload pipelines'),
    ('uploads'),
    ('validate')
) v
WHERE r.ROLE_NAME IN ('CAN_VIEW', 'CAN_UPLOAD', 'CAN_RUN', 'CAN_MANAGE');

-- CAN_UPLOAD and higher also upload stewarded files.
INSERT INTO CFG_ROLE_ACTIONS (ROLE_ID, ACTION_NAME)
SELECT r.ROLE_ID, v.column1 FROM CFG_ROLES r, (VALUES
    ('upload')
) v
WHERE r.ROLE_NAME IN ('CAN_UPLOAD', 'CAN_RUN', 'CAN_MANAGE');

-- CAN_RUN and higher also start, stop, mark and recover runs.
INSERT INTO CFG_ROLE_ACTIONS (ROLE_ID, ACTION_NAME)
SELECT r.ROLE_ID, v.column1 FROM CFG_ROLES r, (VALUES
    ('control'),
    ('control bulk'),
    ('item control'),
    ('mark'),
    ('reconcile'),
    ('run'),
    ('trigger-pipeline')
) v
WHERE r.ROLE_NAME IN ('CAN_RUN', 'CAN_MANAGE');

-- CAN_MANAGE also manages access and the project's definitions.
INSERT INTO CFG_ROLE_ACTIONS (ROLE_ID, ACTION_NAME)
SELECT r.ROLE_ID, v.column1 FROM CFG_ROLES r, (VALUES
    ('access grant'),
    ('access revoke'),
    ('deploy'),
    ('config plan'),
    ('generate-docs'),
    ('migrate'),
    ('pipelines re-parse'),
    ('rename')
) v
WHERE r.ROLE_NAME IN ('CAN_MANAGE');

INSERT INTO CFG_ACCESS_GRANTS (PROJECT_ID, ACCOUNT_ROLE, ROLE_NAME) VALUES
    (1, 'VIEWER', 'CAN_VIEW'),
    (1, 'OPERATOR', 'CAN_RUN');

INSERT INTO AUD_CFG_POOLS_HISTORY (
    CHANGE_ID, VALID_FROM, VALID_TO, CURRENT_FLAG, OPERATION, CHANGED_BY, CHANGED_BY_TYPE,
    MIGRATION,
    POOL_NAME, DESCRIPTION, ACTIVE_FLAG, CREATED_BY, CREATED_AT, UPDATED_BY, UPDATED_AT
)
SELECT 1, CREATED_AT, '9999-12-31 23:59:59+00:00', 'Y', 'INSERT', CREATED_BY,
    etl_craft_actor_kind(), 'baseline-0.9.0',
    POOL_NAME, DESCRIPTION, ACTIVE_FLAG, CREATED_BY, CREATED_AT, UPDATED_BY, UPDATED_AT
FROM CFG_POOLS;

INSERT INTO AUD_CFG_PROJECTS_HISTORY (
    CHANGE_ID, VALID_FROM, VALID_TO, CURRENT_FLAG, OPERATION, CHANGED_BY, CHANGED_BY_TYPE,
    MIGRATION,
    PROJECT_ID, PROJECT_CODE, PROJECT_NAME, TIMEZONE, DEFAULT_POOL, MAX_RUNNING_TASKS,
    ACTIVE_FLAG, CREATED_BY, CREATED_AT, UPDATED_BY, UPDATED_AT
)
SELECT 2, CREATED_AT, '9999-12-31 23:59:59+00:00', 'Y', 'INSERT', CREATED_BY,
    etl_craft_actor_kind(), 'baseline-0.9.0',
    PROJECT_ID, PROJECT_CODE, PROJECT_NAME, TIMEZONE, DEFAULT_POOL, MAX_RUNNING_TASKS,
    ACTIVE_FLAG, CREATED_BY, CREATED_AT, UPDATED_BY, UPDATED_AT
FROM CFG_PROJECTS;

INSERT INTO AUD_CFG_ACCESS_GRANTS_HISTORY (
    CHANGE_ID, VALID_FROM, VALID_TO, CURRENT_FLAG, OPERATION, CHANGED_BY, CHANGED_BY_TYPE,
    MIGRATION,
    ACCESS_GRANT_ID, GROUP_ID, ACCOUNT_ID, ACCOUNT_ROLE, ROLE_NAME, ACTION_NAME, ENVIRONMENT_TYPE,
    PROJECT_ID, PIPELINE_CODE, TAG, ACTIVE_FLAG, CREATED_BY, CREATED_AT, UPDATED_BY,
    UPDATED_AT
)
SELECT 3, CREATED_AT, '9999-12-31 23:59:59+00:00', 'Y', 'INSERT', CREATED_BY,
    etl_craft_actor_kind(), 'baseline-0.9.0',
    ACCESS_GRANT_ID, GROUP_ID, ACCOUNT_ID, ACCOUNT_ROLE, ROLE_NAME, ACTION_NAME, ENVIRONMENT_TYPE,
    PROJECT_ID, PIPELINE_CODE, TAG, ACTIVE_FLAG, CREATED_BY, CREATED_AT, UPDATED_BY,
    UPDATED_AT
FROM CFG_ACCESS_GRANTS WHERE ACCESS_GRANT_ID = 1;

INSERT INTO AUD_CFG_ACCESS_GRANTS_HISTORY (
    CHANGE_ID, VALID_FROM, VALID_TO, CURRENT_FLAG, OPERATION, CHANGED_BY, CHANGED_BY_TYPE,
    MIGRATION,
    ACCESS_GRANT_ID, GROUP_ID, ACCOUNT_ID, ACCOUNT_ROLE, ROLE_NAME, ACTION_NAME, ENVIRONMENT_TYPE,
    PROJECT_ID, PIPELINE_CODE, TAG, ACTIVE_FLAG, CREATED_BY, CREATED_AT, UPDATED_BY,
    UPDATED_AT
)
SELECT 4, CREATED_AT, '9999-12-31 23:59:59+00:00', 'Y', 'INSERT', CREATED_BY,
    etl_craft_actor_kind(), 'baseline-0.9.0',
    ACCESS_GRANT_ID, GROUP_ID, ACCOUNT_ID, ACCOUNT_ROLE, ROLE_NAME, ACTION_NAME, ENVIRONMENT_TYPE,
    PROJECT_ID, PIPELINE_CODE, TAG, ACTIVE_FLAG, CREATED_BY, CREATED_AT, UPDATED_BY,
    UPDATED_AT
FROM CFG_ACCESS_GRANTS WHERE ACCESS_GRANT_ID = 2;

INSERT INTO SYS_ENGINE_IDENTITY (IDENTITY_ID, ENGINE_ID) VALUES (1, lower(hex(randomblob(16))));

CREATE TRIGGER trg_project_scope_cfg_calendars_insert BEFORE INSERT ON CFG_CALENDARS
WHEN etl_craft_migration_project() IS NOT NULL
    AND (NEW.PROJECT_ID IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_CALENDARS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_calendars_update BEFORE UPDATE ON CFG_CALENDARS
WHEN etl_craft_migration_project() IS NOT NULL
    AND (NEW.PROJECT_ID IS NOT etl_craft_migration_project()
        OR OLD.PROJECT_ID IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_CALENDARS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_calendars_delete BEFORE DELETE ON CFG_CALENDARS
WHEN etl_craft_migration_project() IS NOT NULL
    AND (OLD.PROJECT_ID IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_CALENDARS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_actor_guard_cfg_pipelines_insert BEFORE INSERT ON CFG_PIPELINES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_PIPELINES is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT etl_craft_enter_insert('CFG_PIPELINES');
END;

CREATE TRIGGER trg_actor_guard_cfg_pipelines_update BEFORE UPDATE ON CFG_PIPELINES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_PIPELINES is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_cfg_pipelines_delete BEFORE DELETE ON CFG_PIPELINES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_PIPELINES is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_project_scope_cfg_pipelines_insert BEFORE INSERT ON CFG_PIPELINES
WHEN etl_craft_migration_project() IS NOT NULL
    AND (NEW.PROJECT_ID IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_PIPELINES: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_pipelines_update BEFORE UPDATE ON CFG_PIPELINES
WHEN etl_craft_migration_project() IS NOT NULL
    AND (NEW.PROJECT_ID IS NOT etl_craft_migration_project()
        OR OLD.PROJECT_ID IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_PIPELINES: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_pipelines_delete BEFORE DELETE ON CFG_PIPELINES
WHEN etl_craft_migration_project() IS NOT NULL
    AND (OLD.PROJECT_ID IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_PIPELINES: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

-- A pipeline's calendar belongs to the pipeline's own project.
CREATE TRIGGER trg_pipelines_calendar_project_insert BEFORE INSERT ON CFG_PIPELINES
WHEN NEW.CALENDAR_ID IS NOT NULL AND (SELECT c.PROJECT_ID
FROM CFG_CALENDARS c
WHERE c.CALENDAR_ID=NEW.CALENDAR_ID) IS NOT NEW.PROJECT_ID
BEGIN
 SELECT RAISE(ABORT,
     'CFG_PIPELINES: CALENDAR_ID must name a calendar of the pipeline''s own project'
     );
END;

CREATE TRIGGER trg_pipelines_calendar_project_update
BEFORE UPDATE OF CALENDAR_ID, PROJECT_ID
ON CFG_PIPELINES
WHEN NEW.CALENDAR_ID IS NOT NULL AND (SELECT c.PROJECT_ID
FROM CFG_CALENDARS c
WHERE c.CALENDAR_ID=NEW.CALENDAR_ID) IS NOT NEW.PROJECT_ID
BEGIN
 SELECT RAISE(ABORT,
     'CFG_PIPELINES: CALENDAR_ID must name a calendar of the pipeline''s own project'
     );
END;

CREATE TRIGGER trg_actor_guard_cfg_pipeline_dependencies_insert
BEFORE INSERT
ON CFG_PIPELINE_DEPENDENCIES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_PIPELINE_DEPENDENCIES is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
            ) END;
    SELECT etl_craft_enter_insert('CFG_PIPELINE_DEPENDENCIES');
END;

CREATE TRIGGER trg_actor_guard_cfg_pipeline_dependencies_update
BEFORE UPDATE ON CFG_PIPELINE_DEPENDENCIES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_PIPELINE_DEPENDENCIES is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_cfg_pipeline_dependencies_delete
BEFORE DELETE ON CFG_PIPELINE_DEPENDENCIES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_PIPELINE_DEPENDENCIES is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
            ) END;
END;

CREATE TRIGGER trg_project_scope_cfg_pipeline_dependencies_insert
BEFORE INSERT
ON CFG_PIPELINE_DEPENDENCIES
WHEN etl_craft_migration_project() IS NOT NULL
BEGIN
 SELECT RAISE(ABORT,
     'CFG_PIPELINE_DEPENDENCIES is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_pipeline_dependencies_update
BEFORE UPDATE ON CFG_PIPELINE_DEPENDENCIES
WHEN etl_craft_migration_project() IS NOT NULL
BEGIN
 SELECT RAISE(ABORT,
     'CFG_PIPELINE_DEPENDENCIES is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_pipeline_dependencies_delete
BEFORE DELETE ON CFG_PIPELINE_DEPENDENCIES
WHEN etl_craft_migration_project() IS NOT NULL
BEGIN
 SELECT RAISE(ABORT,
     'CFG_PIPELINE_DEPENDENCIES is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_tables_insert BEFORE INSERT ON CFG_TABLES
WHEN etl_craft_migration_project() IS NOT NULL
    AND (NEW.PROJECT_ID IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TABLES: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_tables_update BEFORE UPDATE ON CFG_TABLES
WHEN etl_craft_migration_project() IS NOT NULL
    AND (NEW.PROJECT_ID IS NOT etl_craft_migration_project()
        OR OLD.PROJECT_ID IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TABLES: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_tables_delete BEFORE DELETE ON CFG_TABLES
WHEN etl_craft_migration_project() IS NOT NULL
    AND (OLD.PROJECT_ID IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TABLES: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_actor_guard_cfg_tasks_insert BEFORE INSERT ON CFG_TASKS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_TASKS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT etl_craft_enter_insert('CFG_TASKS');
END;

CREATE TRIGGER trg_actor_guard_cfg_tasks_update BEFORE UPDATE ON CFG_TASKS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_TASKS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_cfg_tasks_delete BEFORE DELETE ON CFG_TASKS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_TASKS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_project_scope_cfg_tasks_insert BEFORE INSERT ON CFG_TASKS
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=NEW.PIPELINE_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TASKS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_tasks_update BEFORE UPDATE ON CFG_TASKS
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=NEW.PIPELINE_ID) IS NOT etl_craft_migration_project() OR (SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=OLD.PIPELINE_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TASKS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_tasks_delete BEFORE DELETE ON CFG_TASKS
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=OLD.PIPELINE_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TASKS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_default_taskdep_pipeline_insert AFTER INSERT ON CFG_TASK_DEPENDENCIES
WHEN NEW.DEPENDS_ON_PIPELINE_ID IS NULL
BEGIN
    UPDATE CFG_TASK_DEPENDENCIES SET DEPENDS_ON_PIPELINE_ID = NEW.PIPELINE_ID
    WHERE TASK_DEPENDENCY_ID = NEW.TASK_DEPENDENCY_ID;
END;

CREATE TRIGGER trg_actor_guard_cfg_task_dependencies_insert BEFORE INSERT ON CFG_TASK_DEPENDENCIES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_TASK_DEPENDENCIES is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
            ) END;
    SELECT etl_craft_enter_insert('CFG_TASK_DEPENDENCIES');
END;

CREATE TRIGGER trg_actor_guard_cfg_task_dependencies_update BEFORE UPDATE ON CFG_TASK_DEPENDENCIES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_TASK_DEPENDENCIES is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_cfg_task_dependencies_delete BEFORE DELETE ON CFG_TASK_DEPENDENCIES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_TASK_DEPENDENCIES is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
            ) END;
END;

CREATE TRIGGER trg_project_scope_cfg_task_dependencies_insert BEFORE INSERT ON CFG_TASK_DEPENDENCIES
WHEN etl_craft_migration_project() IS NOT NULL
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TASK_DEPENDENCIES is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_task_dependencies_update BEFORE UPDATE ON CFG_TASK_DEPENDENCIES
WHEN etl_craft_migration_project() IS NOT NULL
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TASK_DEPENDENCIES is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_task_dependencies_delete BEFORE DELETE ON CFG_TASK_DEPENDENCIES
WHEN etl_craft_migration_project() IS NOT NULL
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TASK_DEPENDENCIES is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
     );
END;

CREATE TRIGGER trg_actor_guard_cfg_task_parameters_insert BEFORE INSERT ON CFG_TASK_PARAMETERS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_TASK_PARAMETERS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT etl_craft_enter_insert('CFG_TASK_PARAMETERS');
END;

CREATE TRIGGER trg_actor_guard_cfg_task_parameters_update BEFORE UPDATE ON CFG_TASK_PARAMETERS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_TASK_PARAMETERS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_cfg_task_parameters_delete BEFORE DELETE ON CFG_TASK_PARAMETERS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_TASK_PARAMETERS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_project_scope_cfg_task_parameters_insert BEFORE INSERT ON CFG_TASK_PARAMETERS
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT p.PROJECT_ID
FROM CFG_TASKS t
JOIN CFG_PIPELINES p
ON p.PIPELINE_ID=t.PIPELINE_ID
WHERE t.TASK_ID=NEW.TASK_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TASK_PARAMETERS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_task_parameters_update BEFORE UPDATE ON CFG_TASK_PARAMETERS
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT p.PROJECT_ID
FROM CFG_TASKS t
JOIN CFG_PIPELINES p
ON p.PIPELINE_ID=t.PIPELINE_ID
WHERE t.TASK_ID=NEW.TASK_ID) IS NOT etl_craft_migration_project() OR (SELECT p.PROJECT_ID
FROM CFG_TASKS t
JOIN CFG_PIPELINES p
ON p.PIPELINE_ID=t.PIPELINE_ID
WHERE t.TASK_ID=OLD.TASK_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TASK_PARAMETERS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_task_parameters_delete BEFORE DELETE ON CFG_TASK_PARAMETERS
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT p.PROJECT_ID
FROM CFG_TASKS t
JOIN CFG_PIPELINES p
ON p.PIPELINE_ID=t.PIPELINE_ID
WHERE t.TASK_ID=OLD.TASK_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TASK_PARAMETERS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_actor_guard_cfg_business_rules_insert BEFORE INSERT ON CFG_BUSINESS_RULES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_BUSINESS_RULES is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT etl_craft_enter_insert('CFG_BUSINESS_RULES');
END;

CREATE TRIGGER trg_actor_guard_cfg_business_rules_update BEFORE UPDATE ON CFG_BUSINESS_RULES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_BUSINESS_RULES is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_cfg_business_rules_delete BEFORE DELETE ON CFG_BUSINESS_RULES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_BUSINESS_RULES is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_project_scope_cfg_business_rules_insert BEFORE INSERT ON CFG_BUSINESS_RULES
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=NEW.PIPELINE_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_BUSINESS_RULES: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_business_rules_update BEFORE UPDATE ON CFG_BUSINESS_RULES
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=NEW.PIPELINE_ID) IS NOT etl_craft_migration_project() OR (SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=OLD.PIPELINE_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_BUSINESS_RULES: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_business_rules_delete BEFORE DELETE ON CFG_BUSINESS_RULES
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=OLD.PIPELINE_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_BUSINESS_RULES: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_actor_guard_aud_project_bundles_insert BEFORE INSERT ON AUD_PROJECT_BUNDLES
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_PROJECT_BUNDLES is written only by etl-craft') END;
END;

CREATE TRIGGER trg_actor_guard_aud_project_bundles_update BEFORE UPDATE ON AUD_PROJECT_BUNDLES
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_PROJECT_BUNDLES is written only by etl-craft') END;
 SELECT CASE
     WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
         'AUD_PROJECT_BUNDLES is append-only; use etl-craft retention'
         ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_project_bundles_delete BEFORE DELETE ON AUD_PROJECT_BUNDLES
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_PROJECT_BUNDLES is written only by etl-craft') END;
 SELECT CASE
     WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
         'AUD_PROJECT_BUNDLES is append-only; use etl-craft retention'
         ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_runs_insert BEFORE INSERT ON AUD_TASK_RUNS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_RUNS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_runs_update BEFORE UPDATE ON AUD_TASK_RUNS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_RUNS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_runs_delete BEFORE DELETE ON AUD_TASK_RUNS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_RUNS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_run_label_aud_task_runs AFTER INSERT ON AUD_TASK_RUNS
BEGIN
    UPDATE AUD_TASK_RUNS SET TASK_RUN_LABEL =
        (SELECT p.PIPELINE_CODE || '-' || t.TASK_CODE
        FROM CFG_TASKS t
        JOIN CFG_PIPELINES p
        ON p.PIPELINE_ID = t.PIPELINE_ID
         WHERE t.TASK_ID = NEW.TASK_ID)
        || '-' || substr(NEW.STARTED_AT, 1, 19) || '-' || NEW.TASK_RUN_ID
    WHERE TASK_RUN_ID = NEW.TASK_RUN_ID;
END;

CREATE TRIGGER trg_actor_guard_aud_pipeline_runs_insert BEFORE INSERT ON AUD_PIPELINE_RUNS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_PIPELINE_RUNS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_pipeline_runs_update BEFORE UPDATE ON AUD_PIPELINE_RUNS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_PIPELINE_RUNS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_pipeline_runs_delete BEFORE DELETE ON AUD_PIPELINE_RUNS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_PIPELINE_RUNS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

-- The run log is mutable; stamp its inserting actor before the transaction commits.
CREATE TRIGGER trg_attribute_run_insert AFTER INSERT ON AUD_PIPELINE_RUNS
BEGIN
    UPDATE AUD_PIPELINE_RUNS
    SET STARTED_BY=COALESCE(NEW.STARTED_BY, etl_craft_actor()),
        STARTED_BY_TYPE=COALESCE(NEW.STARTED_BY_TYPE, etl_craft_actor_kind()),
        ENDED_BY=CASE
        WHEN NEW.ENDED_AT IS NOT NULL THEN COALESCE(NEW.ENDED_BY, etl_craft_actor())
        ELSE NEW.ENDED_BY END,
        ENDED_BY_TYPE=CASE
        WHEN NEW.ENDED_AT IS NOT NULL THEN COALESCE(NEW.ENDED_BY_TYPE, etl_craft_actor_kind())
        ELSE NEW.ENDED_BY_TYPE END
    WHERE PIPELINE_RUN_ID=NEW.PIPELINE_RUN_ID;
END;

CREATE TRIGGER trg_run_definition_immutable
BEFORE UPDATE OF BUNDLE_ID, METADATA_VERSION, METADATA_SNAPSHOT
ON AUD_PIPELINE_RUNS
WHEN OLD.METADATA_SNAPSHOT IS NOT NULL
    AND (NEW.BUNDLE_ID IS NOT OLD.BUNDLE_ID
        OR NEW.METADATA_VERSION IS NOT OLD.METADATA_VERSION
        OR NEW.METADATA_SNAPSHOT IS NOT OLD.METADATA_SNAPSHOT)
BEGIN SELECT RAISE(ABORT, 'run definition is immutable; start a new run'); END;

-- The label is set by the database when the row is inserted, so every insert path names a run.
CREATE TRIGGER trg_run_label_aud_pipeline_runs AFTER INSERT ON AUD_PIPELINE_RUNS
BEGIN
    UPDATE AUD_PIPELINE_RUNS SET RUN_LABEL =
        (SELECT p.PIPELINE_CODE FROM CFG_PIPELINES p WHERE p.PIPELINE_ID = NEW.PIPELINE_ID)
        || '-' || substr(NEW.STARTED_AT, 1, 19) || '-' || NEW.PIPELINE_RUN_ID
    WHERE PIPELINE_RUN_ID = NEW.PIPELINE_RUN_ID;
END;

CREATE TRIGGER trg_actor_guard_aud_run_interventions_insert BEFORE INSERT ON AUD_RUN_INTERVENTIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_RUN_INTERVENTIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_run_interventions_update BEFORE UPDATE ON AUD_RUN_INTERVENTIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_RUN_INTERVENTIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_RUN_INTERVENTIONS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_run_interventions_delete BEFORE DELETE ON AUD_RUN_INTERVENTIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_RUN_INTERVENTIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_RUN_INTERVENTIONS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_business_rule_runs_insert
BEFORE INSERT
ON AUD_BUSINESS_RULE_RUNS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_BUSINESS_RULE_RUNS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_business_rule_runs_update
BEFORE UPDATE ON AUD_BUSINESS_RULE_RUNS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_BUSINESS_RULE_RUNS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_business_rule_runs_delete
BEFORE DELETE ON AUD_BUSINESS_RULE_RUNS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_BUSINESS_RULE_RUNS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_business_rule_flags_insert
BEFORE INSERT
ON AUD_BUSINESS_RULE_FLAGS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_BUSINESS_RULE_FLAGS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_business_rule_flags_update
BEFORE UPDATE ON AUD_BUSINESS_RULE_FLAGS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_BUSINESS_RULE_FLAGS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_business_rule_flags_delete
BEFORE DELETE ON AUD_BUSINESS_RULE_FLAGS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_BUSINESS_RULE_FLAGS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_schedule_cursors_insert
BEFORE INSERT ON SYS_SCHEDULE_CURSORS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'SYS_SCHEDULE_CURSORS is written only by etl-craft; its controller records the schedule ticks it skips'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_schedule_cursors_update
BEFORE UPDATE ON SYS_SCHEDULE_CURSORS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'SYS_SCHEDULE_CURSORS is written only by etl-craft; its controller records the schedule ticks it skips'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_schedule_cursors_delete
BEFORE DELETE ON SYS_SCHEDULE_CURSORS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'SYS_SCHEDULE_CURSORS is written only by etl-craft; its controller records the schedule ticks it skips'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_task_offsets_insert
BEFORE INSERT
ON SYS_TASK_OFFSETS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'SYS_TASK_OFFSETS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_task_offsets_update
BEFORE UPDATE ON SYS_TASK_OFFSETS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'SYS_TASK_OFFSETS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_task_offsets_delete
BEFORE DELETE ON SYS_TASK_OFFSETS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'SYS_TASK_OFFSETS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_lineage_cache_insert BEFORE INSERT ON SYS_LINEAGE_CACHE
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'SYS_LINEAGE_CACHE is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_lineage_cache_update BEFORE UPDATE ON SYS_LINEAGE_CACHE
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'SYS_LINEAGE_CACHE is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_lineage_cache_delete BEFORE DELETE ON SYS_LINEAGE_CACHE
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'SYS_LINEAGE_CACHE is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

-- Safe API token lifecycle versions with creation/update attribution; credential hashes are
-- excluded.
CREATE TRIGGER trg_actor_guard_aud_lineage_versions_insert BEFORE INSERT ON AUD_LINEAGE_VERSIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LINEAGE_VERSIONS is written only by etl-craft'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_lineage_versions_update BEFORE UPDATE ON AUD_LINEAGE_VERSIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LINEAGE_VERSIONS is written only by etl-craft'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_lineage_versions_delete BEFORE DELETE ON AUD_LINEAGE_VERSIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LINEAGE_VERSIONS is written only by etl-craft'
            ) END;
END;

CREATE TRIGGER trg_lineage_versions_immutable BEFORE UPDATE ON AUD_LINEAGE_VERSIONS
WHEN NOT (OLD.CURRENT_FLAG='Y'
    AND NEW.CURRENT_FLAG='N'
    AND NEW.VALID_TO >= OLD.VALID_FROM
    AND NEW.LINEAGE_VERSION_ID IS OLD.LINEAGE_VERSION_ID
    AND NEW.TARGET_CATALOG_NAME IS OLD.TARGET_CATALOG_NAME
    AND NEW.TARGET_SCHEMA_NAME IS OLD.TARGET_SCHEMA_NAME
    AND NEW.TARGET_TABLE_NAME IS OLD.TARGET_TABLE_NAME
    AND NEW.VERSION_NUMBER IS OLD.VERSION_NUMBER
    AND NEW.EDGES_HASH IS OLD.EDGES_HASH
    AND NEW.VALID_FROM IS OLD.VALID_FROM)
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LINEAGE_VERSIONS is written only by etl-craft; record lineage with etl-craft lineage'
            ) END;
    SELECT RAISE(ABORT,
        'AUD_LINEAGE_VERSIONS rejects UPDATE: lineage history is append-only; only closing a current version is allowed; recompute with etl-craft lineage'
        );
END;

CREATE TRIGGER trg_aud_lineage_versions_immutable_delete BEFORE DELETE ON AUD_LINEAGE_VERSIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LINEAGE_VERSIONS is written only by etl-craft; record lineage with etl-craft lineage'
            ) END;
    SELECT RAISE(ABORT,
        'AUD_LINEAGE_VERSIONS rejects DELETE: lineage history is append-only; only closing a current version is allowed; recompute with etl-craft lineage'
        );
END;

CREATE TRIGGER trg_actor_guard_aud_lineage_version_edges_insert
BEFORE INSERT
ON AUD_LINEAGE_VERSION_EDGES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LINEAGE_VERSION_EDGES is written only by etl-craft'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_lineage_version_edges_update
BEFORE UPDATE ON AUD_LINEAGE_VERSION_EDGES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LINEAGE_VERSION_EDGES is written only by etl-craft'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_lineage_version_edges_delete
BEFORE DELETE ON AUD_LINEAGE_VERSION_EDGES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LINEAGE_VERSION_EDGES is written only by etl-craft'
            ) END;
END;

CREATE TRIGGER trg_aud_lineage_version_edges_immutable_update
BEFORE UPDATE ON AUD_LINEAGE_VERSION_EDGES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LINEAGE_VERSION_EDGES is written only by etl-craft; record lineage with etl-craft lineage'
            ) END;
    SELECT RAISE(ABORT,
        'AUD_LINEAGE_VERSION_EDGES rejects UPDATE: lineage history is append-only; only closing a current version is allowed; recompute with etl-craft lineage'
        );
END;

CREATE TRIGGER trg_aud_lineage_version_edges_immutable_delete
BEFORE DELETE ON AUD_LINEAGE_VERSION_EDGES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LINEAGE_VERSION_EDGES is written only by etl-craft; record lineage with etl-craft lineage'
            ) END;
    SELECT RAISE(ABORT,
        'AUD_LINEAGE_VERSION_EDGES rejects DELETE: lineage history is append-only; only closing a current version is allowed; recompute with etl-craft lineage'
        );
END;

CREATE TRIGGER trg_actor_guard_aud_docs_publications_insert BEFORE INSERT ON AUD_DOCS_PUBLICATIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_DOCS_PUBLICATIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_docs_publications_update BEFORE UPDATE ON AUD_DOCS_PUBLICATIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_DOCS_PUBLICATIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_docs_publications_delete BEFORE DELETE ON AUD_DOCS_PUBLICATIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_DOCS_PUBLICATIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_documentation_versions_insert
    BEFORE INSERT ON AUD_TASK_DOCUMENTATION_VERSIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_DOCUMENTATION_VERSIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_documentation_versions_update
    BEFORE UPDATE ON AUD_TASK_DOCUMENTATION_VERSIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_DOCUMENTATION_VERSIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_documentation_versions_delete
    BEFORE DELETE ON AUD_TASK_DOCUMENTATION_VERSIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_DOCUMENTATION_VERSIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_consumed_runs_insert
BEFORE INSERT
ON AUD_CONSUMED_RUNS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_CONSUMED_RUNS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_consumed_runs_update
BEFORE UPDATE ON AUD_CONSUMED_RUNS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_CONSUMED_RUNS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_CONSUMED_RUNS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_consumed_runs_delete
BEFORE DELETE ON AUD_CONSUMED_RUNS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_CONSUMED_RUNS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_CONSUMED_RUNS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_attempts_insert BEFORE INSERT ON AUD_TASK_ATTEMPTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_ATTEMPTS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_attempts_delete BEFORE DELETE ON AUD_TASK_ATTEMPTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_ATTEMPTS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' AND OLD.STATUS NOT IN ('QUEUED',
            'CLAIMED',
            'RUNNING') THEN RAISE(ABORT,
            'AUD_TASK_ATTEMPTS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_attempts_update BEFORE UPDATE ON AUD_TASK_ATTEMPTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_ATTEMPTS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' AND OLD.STATUS NOT IN ('QUEUED',
            'CLAIMED',
            'RUNNING') AND NOT (
        (
            (OLD.LOG_PATH IS NULL AND NEW.LOG_PATH IS NOT NULL
             AND NEW.PEAK_MEMORY_BYTES IS OLD.PEAK_MEMORY_BYTES
                 AND NEW.CPU_SECONDS IS OLD.CPU_SECONDS
             AND NEW.FIRST_ERROR_OFFSET IS OLD.FIRST_ERROR_OFFSET
             AND NEW.FIRST_ERROR_LINE IS OLD.FIRST_ERROR_LINE
             AND NEW.LAST_ERROR_OFFSET IS OLD.LAST_ERROR_OFFSET
             AND NEW.LAST_ERROR_LINE IS OLD.LAST_ERROR_LINE)
            OR (NEW.LOG_PATH IS OLD.LOG_PATH
                AND ((OLD.PEAK_MEMORY_BYTES IS NULL AND OLD.CPU_SECONDS IS NULL)
                  OR (NEW.PEAK_MEMORY_BYTES IS OLD.PEAK_MEMORY_BYTES
                      AND NEW.CPU_SECONDS IS OLD.CPU_SECONDS))
                AND ((OLD.FIRST_ERROR_OFFSET IS NULL AND OLD.FIRST_ERROR_LINE IS NULL
                      AND NEW.FIRST_ERROR_OFFSET IS NOT NULL AND NEW.FIRST_ERROR_LINE IS NOT NULL
                      AND OLD.FIRST_ERROR_SEQUENCE IS NOT NULL)
                  OR (NEW.FIRST_ERROR_OFFSET IS OLD.FIRST_ERROR_OFFSET
                      AND NEW.FIRST_ERROR_LINE IS OLD.FIRST_ERROR_LINE))
                AND ((OLD.LAST_ERROR_OFFSET IS NULL AND OLD.LAST_ERROR_LINE IS NULL
                      AND NEW.LAST_ERROR_OFFSET IS NOT NULL AND NEW.LAST_ERROR_LINE IS NOT NULL
                      AND OLD.LAST_ERROR_SEQUENCE IS NOT NULL)
                  OR (NEW.LAST_ERROR_OFFSET IS OLD.LAST_ERROR_OFFSET
                      AND NEW.LAST_ERROR_LINE IS OLD.LAST_ERROR_LINE))
                AND (NEW.PEAK_MEMORY_BYTES IS NOT OLD.PEAK_MEMORY_BYTES
                  OR NEW.CPU_SECONDS IS NOT OLD.CPU_SECONDS
                  OR NEW.FIRST_ERROR_OFFSET IS NOT OLD.FIRST_ERROR_OFFSET
                  OR NEW.LAST_ERROR_OFFSET IS NOT OLD.LAST_ERROR_OFFSET))
        )
        AND NEW.ATTEMPT_ID IS OLD.ATTEMPT_ID
        AND NEW.TASK_RUN_ID IS OLD.TASK_RUN_ID
        AND NEW.ATTEMPT_NUMBER IS OLD.ATTEMPT_NUMBER
        AND NEW.STATUS IS OLD.STATUS
        AND NEW.LEASE_OWNER_ID IS OLD.LEASE_OWNER_ID
        AND NEW.LEASE_EXPIRES_AT IS OLD.LEASE_EXPIRES_AT
        AND NEW.HEARTBEAT_AT IS OLD.HEARTBEAT_AT
        AND NEW.QUEUED_AT IS OLD.QUEUED_AT
        AND NEW.CLAIMED_AT IS OLD.CLAIMED_AT
        AND NEW.STARTED_AT IS OLD.STARTED_AT
        AND NEW.ENDED_AT IS OLD.ENDED_AT
        AND NEW.HOST IS OLD.HOST
        AND NEW.PROCESS_ID IS OLD.PROCESS_ID
        AND NEW.PROCESS_BIRTH IS OLD.PROCESS_BIRTH
        AND NEW.EXIT_CODE IS OLD.EXIT_CODE
        AND NEW.SOURCE_COUNT IS OLD.SOURCE_COUNT
        AND NEW.INSERT_COUNT IS OLD.INSERT_COUNT
        AND NEW.UPDATE_COUNT IS OLD.UPDATE_COUNT
        AND NEW.DELETE_COUNT IS OLD.DELETE_COUNT
        AND NEW.ROWS_WRITTEN IS OLD.ROWS_WRITTEN
        AND NEW.ERROR_MESSAGE IS OLD.ERROR_MESSAGE
        AND NEW.LOG_SUMMARY IS OLD.LOG_SUMMARY
        AND NEW.REQUESTED_BY IS OLD.REQUESTED_BY
        AND NEW.REQUESTED_BY_TYPE IS OLD.REQUESTED_BY_TYPE
        AND NEW.RETRY_NOT_BEFORE IS OLD.RETRY_NOT_BEFORE
        AND NEW.RETRYABLE_FLAG IS OLD.RETRYABLE_FLAG
        AND NEW.REJECT_COUNT IS OLD.REJECT_COUNT
        AND NEW.DUPLICATE_COUNT IS OLD.DUPLICATE_COUNT
        AND NEW.WATERMARK_FROM IS OLD.WATERMARK_FROM
        AND NEW.WATERMARK_TO IS OLD.WATERMARK_TO
        AND NEW.FAILURE_CLASS IS OLD.FAILURE_CLASS
        AND NEW.FAILURE_SOURCE IS OLD.FAILURE_SOURCE
        AND NEW.FAILURE_CODE IS OLD.FAILURE_CODE
        AND NEW.FIRST_ERROR_SEQUENCE IS OLD.FIRST_ERROR_SEQUENCE
        AND NEW.FIRST_ERROR_STEP IS OLD.FIRST_ERROR_STEP
        AND NEW.FIRST_ERROR_CLASS IS OLD.FIRST_ERROR_CLASS
        AND NEW.FIRST_ERROR_EXIT_CODE IS OLD.FIRST_ERROR_EXIT_CODE
        AND NEW.FIRST_ERROR_FAILURE_CLASS IS OLD.FIRST_ERROR_FAILURE_CLASS
        AND NEW.LAST_ERROR_SEQUENCE IS OLD.LAST_ERROR_SEQUENCE
        AND NEW.LAST_ERROR_STEP IS OLD.LAST_ERROR_STEP
        AND NEW.LAST_ERROR_CLASS IS OLD.LAST_ERROR_CLASS
        AND NEW.LAST_ERROR_EXIT_CODE IS OLD.LAST_ERROR_EXIT_CODE
        AND NEW.LAST_ERROR_FAILURE_CLASS IS OLD.LAST_ERROR_FAILURE_CLASS
        AND NEW.RETRY_ON IS OLD.RETRY_ON
        AND NEW.POOL IS OLD.POOL
        AND NEW.SLOT_TYPE IS OLD.SLOT_TYPE
        AND NEW.PRIORITY IS OLD.PRIORITY
        AND NEW.CANCEL_REQUESTED_AT IS OLD.CANCEL_REQUESTED_AT
        AND NEW.CANCEL_ACKNOWLEDGED_AT IS OLD.CANCEL_ACKNOWLEDGED_AT
        AND NEW.FORCE_FLAG IS OLD.FORCE_FLAG
        AND NEW.RERUN_FLAG IS OLD.RERUN_FLAG
        AND NEW.RESERVED_CPU IS OLD.RESERVED_CPU
        AND NEW.RESERVED_MEMORY_MB IS OLD.RESERVED_MEMORY_MB
        AND NEW.LOG_REMOVED_AT IS OLD.LOG_REMOVED_AT
    ) THEN RAISE(ABORT,
        'AUD_TASK_ATTEMPTS immutable history; use a new action or etl-craft retention'
        ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_gate_decisions_insert BEFORE INSERT ON AUD_GATE_DECISIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_GATE_DECISIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_gate_decisions_update BEFORE UPDATE ON AUD_GATE_DECISIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_GATE_DECISIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_GATE_DECISIONS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_gate_decisions_delete BEFORE DELETE ON AUD_GATE_DECISIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_GATE_DECISIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_GATE_DECISIONS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_actions_insert BEFORE INSERT ON AUD_ACTIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_ACTIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_actions_delete BEFORE DELETE ON AUD_ACTIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_ACTIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_ACTIONS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_actions_update BEFORE UPDATE ON AUD_ACTIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_ACTIONS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_ACTIONS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_controllers_insert BEFORE INSERT ON SYS_CONTROLLERS
WHEN etl_craft_actor() IS NULL OR etl_craft_actor() = ''
BEGIN
    SELECT RAISE(ABORT, 'SYS_CONTROLLERS is written only by etl-craft');
END;

CREATE TRIGGER trg_actor_guard_sys_controllers_update BEFORE UPDATE ON SYS_CONTROLLERS
WHEN etl_craft_actor() IS NULL OR etl_craft_actor() = ''
BEGIN
    SELECT RAISE(ABORT, 'SYS_CONTROLLERS is written only by etl-craft');
END;

CREATE TRIGGER trg_actor_guard_sys_controllers_delete BEFORE DELETE ON SYS_CONTROLLERS
WHEN etl_craft_actor() IS NULL OR etl_craft_actor() = ''
BEGIN
    SELECT RAISE(ABORT, 'SYS_CONTROLLERS is written only by etl-craft');
END;

CREATE TRIGGER trg_actor_guard_sys_gate_waits_insert BEFORE INSERT ON SYS_GATE_WAITS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'audit rows are written only by etl-craft; use etl-craft run, mark or cancel'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_gate_waits_update BEFORE UPDATE ON SYS_GATE_WAITS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'audit rows are written only by etl-craft; use etl-craft run, mark or cancel'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_gate_waits_delete BEFORE DELETE ON SYS_GATE_WAITS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'audit rows are written only by etl-craft; use etl-craft run, mark or cancel'
            ) END;
END;

CREATE TRIGGER trg_accounts_no_delete BEFORE DELETE ON CFG_ACCOUNTS
BEGIN
    SELECT RAISE(ABORT, 'CFG_ACCOUNTS cannot be deleted; disable the account with ACTIVE_FLAG=N');
END;

CREATE TRIGGER trg_actor_guard_aud_task_events_insert BEFORE INSERT ON AUD_TASK_EVENTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_EVENTS is written only by etl-craft') END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_events_update BEFORE UPDATE ON AUD_TASK_EVENTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_EVENTS is written only by etl-craft') END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_TASK_EVENTS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_events_delete BEFORE DELETE ON AUD_TASK_EVENTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_EVENTS is written only by etl-craft') END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_TASK_EVENTS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_consumed_files_insert BEFORE INSERT ON AUD_CONSUMED_FILES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_CONSUMED_FILES is written only by etl-craft') END;
END;

CREATE TRIGGER trg_actor_guard_aud_consumed_files_update BEFORE UPDATE ON AUD_CONSUMED_FILES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_CONSUMED_FILES is written only by etl-craft') END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_CONSUMED_FILES immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_consumed_files_delete BEFORE DELETE ON AUD_CONSUMED_FILES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_CONSUMED_FILES is written only by etl-craft') END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_CONSUMED_FILES immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_event_file_decisions_insert
BEFORE INSERT
ON AUD_EVENT_FILE_DECISIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_EVENT_FILE_DECISIONS is written only by etl-craft'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_event_file_decisions_update
BEFORE UPDATE ON AUD_EVENT_FILE_DECISIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_EVENT_FILE_DECISIONS is written only by etl-craft'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_EVENT_FILE_DECISIONS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_event_file_decisions_delete
BEFORE DELETE ON AUD_EVENT_FILE_DECISIONS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_EVENT_FILE_DECISIONS is written only by etl-craft'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_EVENT_FILE_DECISIONS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_project_scope_cfg_columns_insert BEFORE INSERT ON CFG_COLUMNS
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT t.PROJECT_ID
FROM CFG_TABLES t
WHERE t.TABLE_ID=NEW.TABLE_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_COLUMNS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_columns_update BEFORE UPDATE ON CFG_COLUMNS
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT t.PROJECT_ID
FROM CFG_TABLES t
WHERE t.TABLE_ID=NEW.TABLE_ID) IS NOT etl_craft_migration_project() OR (SELECT t.PROJECT_ID
FROM CFG_TABLES t
WHERE t.TABLE_ID=OLD.TABLE_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_COLUMNS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_columns_delete BEFORE DELETE ON CFG_COLUMNS
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT t.PROJECT_ID
FROM CFG_TABLES t
WHERE t.TABLE_ID=OLD.TABLE_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_COLUMNS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_attempt_ack_update BEFORE UPDATE ON AUD_ATTEMPT_END_CHECKS
BEGIN SELECT RAISE(ABORT, 'attempt acknowledgement is immutable; record new evidence'); END;

CREATE TRIGGER trg_attempt_ack_delete BEFORE DELETE ON AUD_ATTEMPT_END_CHECKS
WHEN etl_craft_purpose() <> 'retention'
BEGIN SELECT RAISE(ABORT, 'attempt acknowledgement is immutable; use etl-craft retention'); END;

CREATE TRIGGER trg_control_identity_update BEFORE UPDATE ON AUD_CONTROL_REQUESTS
WHEN OLD.STATUS='COMPLETED' OR NEW.CONTROL_ID IS NOT OLD.CONTROL_ID
OR NEW.REQUEST_KEY IS NOT OLD.REQUEST_KEY
OR NEW.PIPELINE_RUN_ID IS NOT OLD.PIPELINE_RUN_ID
OR NEW.TASK_ID IS NOT OLD.TASK_ID
OR NEW.ACTION IS NOT OLD.ACTION
OR NEW.ATTEMPT_IDS IS NOT OLD.ATTEMPT_IDS
OR NEW.REQUESTED_BY IS NOT OLD.REQUESTED_BY
OR NEW.REQUESTED_BY_TYPE IS NOT OLD.REQUESTED_BY_TYPE
OR NEW.REASON IS NOT OLD.REASON
OR NEW.REQUESTED_AT IS NOT OLD.REQUESTED_AT
BEGIN
SELECT RAISE(ABORT,
    'control request identity and completed outcome are immutable; submit a new control'
    ); END;

CREATE TRIGGER trg_control_identity_delete BEFORE DELETE ON AUD_CONTROL_REQUESTS
WHEN etl_craft_purpose() <> 'retention'
BEGIN SELECT RAISE(ABORT, 'control request is immutable; use etl-craft retention'); END;

CREATE TRIGGER trg_cfg_groups_no_delete BEFORE DELETE ON CFG_GROUPS
BEGIN SELECT RAISE(ABORT, 'CFG_GROUPS: use ACTIVE_FLAG=N instead of deleting'); END;

CREATE TRIGGER trg_cfg_group_members_no_delete BEFORE DELETE ON CFG_GROUP_MEMBERS
BEGIN SELECT RAISE(ABORT, 'CFG_GROUP_MEMBERS: use ACTIVE_FLAG=N instead of deleting'); END;

CREATE TRIGGER trg_actor_guard_aud_consumed_keys_insert BEFORE INSERT ON AUD_CONSUMED_KEYS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_CONSUMED_KEYS is written only by etl-craft') END;
END;

CREATE TRIGGER trg_actor_guard_aud_consumed_keys_update BEFORE UPDATE ON AUD_CONSUMED_KEYS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_CONSUMED_KEYS is written only by etl-craft') END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_CONSUMED_KEYS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_consumed_keys_delete BEFORE DELETE ON AUD_CONSUMED_KEYS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_CONSUMED_KEYS is written only by etl-craft') END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_CONSUMED_KEYS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_items_insert BEFORE INSERT ON AUD_TASK_ITEMS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_ITEMS is written only by etl-craft') END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_items_update BEFORE UPDATE ON AUD_TASK_ITEMS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_ITEMS is written only by etl-craft') END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_TASK_ITEMS is append-only; use etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_items_delete BEFORE DELETE ON AUD_TASK_ITEMS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_ITEMS is written only by etl-craft') END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_TASK_ITEMS is append-only; use etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_connection_reservations_insert
BEFORE INSERT
ON SYS_CONNECTION_RESERVATIONS
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_CONNECTION_RESERVATIONS is written only by etl-craft'
        ) END; END;

CREATE TRIGGER trg_actor_guard_sys_connection_reservations_update
BEFORE UPDATE ON SYS_CONNECTION_RESERVATIONS
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_CONNECTION_RESERVATIONS is written only by etl-craft'
        ) END; END;

CREATE TRIGGER trg_actor_guard_sys_connection_reservations_delete
BEFORE DELETE ON SYS_CONNECTION_RESERVATIONS
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_CONNECTION_RESERVATIONS is written only by etl-craft'
        ) END;
SELECT RAISE(ABORT, 'SYS_CONNECTION_RESERVATIONS retains process history' ); END;

CREATE TRIGGER trg_actor_guard_sys_pending_log_deletions_insert
    BEFORE INSERT ON SYS_PENDING_LOG_DELETIONS
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_PENDING_LOG_DELETIONS is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_sys_pending_log_deletions_update
    BEFORE UPDATE ON SYS_PENDING_LOG_DELETIONS
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_PENDING_LOG_DELETIONS is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_sys_pending_log_deletions_delete
    BEFORE DELETE ON SYS_PENDING_LOG_DELETIONS
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_PENDING_LOG_DELETIONS is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_sys_last_purges_insert BEFORE INSERT ON SYS_LAST_PURGES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_LAST_PURGES is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_sys_last_purges_update BEFORE UPDATE ON SYS_LAST_PURGES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_LAST_PURGES is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_sys_last_purges_delete BEFORE DELETE ON SYS_LAST_PURGES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_LAST_PURGES is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_sys_engine_identity_insert BEFORE INSERT ON SYS_ENGINE_IDENTITY
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_ENGINE_IDENTITY is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_sys_engine_identity_update BEFORE UPDATE ON SYS_ENGINE_IDENTITY
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_ENGINE_IDENTITY is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_sys_engine_identity_delete BEFORE DELETE ON SYS_ENGINE_IDENTITY
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_ENGINE_IDENTITY is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_sys_pending_archives_insert BEFORE INSERT ON SYS_PENDING_ARCHIVES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_PENDING_ARCHIVES is written only by etl-craft'
        ) END; END;

CREATE TRIGGER trg_actor_guard_sys_pending_archives_update BEFORE UPDATE ON SYS_PENDING_ARCHIVES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_PENDING_ARCHIVES is written only by etl-craft'
        ) END; END;

CREATE TRIGGER trg_actor_guard_sys_pending_archives_delete BEFORE DELETE ON SYS_PENDING_ARCHIVES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'SYS_PENDING_ARCHIVES is written only by etl-craft'
        ) END; END;

CREATE TRIGGER trg_actor_guard_aud_pipeline_reparses_insert BEFORE INSERT ON AUD_PIPELINE_REPARSES
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_PIPELINE_REPARSES is written only by etl-craft'
         ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_pipeline_reparses_update BEFORE UPDATE ON AUD_PIPELINE_REPARSES
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_PIPELINE_REPARSES is written only by etl-craft'
         ) END;
 SELECT CASE
     WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
         'AUD_PIPELINE_REPARSES is append-only; use etl-craft retention'
         ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_pipeline_reparses_delete BEFORE DELETE ON AUD_PIPELINE_REPARSES
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_PIPELINE_REPARSES is written only by etl-craft'
         ) END;
 SELECT CASE
     WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
         'AUD_PIPELINE_REPARSES is append-only; use etl-craft retention'
         ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_team_tables_insert BEFORE INSERT ON SYS_TEAM_TABLES
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'SYS_TEAM_TABLES is written only by etl-craft migrate'
         ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_team_tables_update BEFORE UPDATE ON SYS_TEAM_TABLES
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'SYS_TEAM_TABLES is written only by etl-craft migrate'
         ) END;
 SELECT CASE
     WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
         'SYS_TEAM_TABLES is append-only: a team table keeps the project that claimed it'
         ) END;
END;

CREATE TRIGGER trg_actor_guard_sys_team_tables_delete BEFORE DELETE ON SYS_TEAM_TABLES
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'SYS_TEAM_TABLES is written only by etl-craft migrate'
         ) END;
 SELECT CASE
     WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
         'SYS_TEAM_TABLES is append-only: a team table keeps the project that claimed it'
         ) END;
END;

CREATE TRIGGER trg_project_scope_cfg_calendar_holidays_insert BEFORE INSERT ON CFG_CALENDAR_HOLIDAYS
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT c.PROJECT_ID
FROM CFG_CALENDARS c
WHERE c.CALENDAR_ID=NEW.CALENDAR_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_CALENDAR_HOLIDAYS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_calendar_holidays_update BEFORE UPDATE ON CFG_CALENDAR_HOLIDAYS
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT c.PROJECT_ID
FROM CFG_CALENDARS c
WHERE c.CALENDAR_ID=NEW.CALENDAR_ID) IS NOT etl_craft_migration_project() OR (SELECT c.PROJECT_ID
FROM CFG_CALENDARS c
WHERE c.CALENDAR_ID=OLD.CALENDAR_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_CALENDAR_HOLIDAYS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_calendar_holidays_delete BEFORE DELETE ON CFG_CALENDAR_HOLIDAYS
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT c.PROJECT_ID
FROM CFG_CALENDARS c
WHERE c.CALENDAR_ID=OLD.CALENDAR_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_CALENDAR_HOLIDAYS: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_load_rules_insert BEFORE INSERT ON CFG_LOAD_RULES
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=NEW.PIPELINE_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_LOAD_RULES: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_load_rules_update BEFORE UPDATE ON CFG_LOAD_RULES
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=NEW.PIPELINE_ID) IS NOT etl_craft_migration_project() OR (SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=OLD.PIPELINE_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_LOAD_RULES: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_load_rules_delete BEFORE DELETE ON CFG_LOAD_RULES
WHEN etl_craft_migration_project() IS NOT NULL AND ((SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=OLD.PIPELINE_ID) IS NOT etl_craft_migration_project())
BEGIN
 SELECT RAISE(ABORT,
     'CFG_LOAD_RULES: a project migration writes only its own project''s rows; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
     );
END;

CREATE TRIGGER trg_actor_guard_aud_load_rule_counts_insert BEFORE INSERT ON AUD_LOAD_RULE_COUNTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LOAD_RULE_COUNTS is written only by etl-craft; run the task instead'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_load_rule_counts_update BEFORE UPDATE ON AUD_LOAD_RULE_COUNTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LOAD_RULE_COUNTS is written only by etl-craft; run the task instead'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_load_rule_counts_delete BEFORE DELETE ON AUD_LOAD_RULE_COUNTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_LOAD_RULE_COUNTS is written only by etl-craft; run the task instead'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_announcements_insert BEFORE INSERT ON AUD_ANNOUNCEMENTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_ANNOUNCEMENTS is written only by etl-craft; use etl-craft announce'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_announcements_update BEFORE UPDATE ON AUD_ANNOUNCEMENTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_ANNOUNCEMENTS is written only by etl-craft; use etl-craft announce'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_announcements_delete BEFORE DELETE ON AUD_ANNOUNCEMENTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_ANNOUNCEMENTS is written only by etl-craft; use etl-craft announce'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_uploads_insert BEFORE INSERT ON AUD_UPLOADS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'audit rows are written only by etl-craft; use etl-craft run, mark or cancel'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_uploads_update BEFORE UPDATE ON AUD_UPLOADS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'audit rows are written only by etl-craft; use etl-craft run, mark or cancel'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_uploads_delete BEFORE DELETE ON AUD_UPLOADS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'audit rows are written only by etl-craft; use etl-craft run, mark or cancel'
            ) END;
END;

CREATE TRIGGER trg_upload_stored_name BEFORE UPDATE OF STORED_NAME ON AUD_UPLOADS
WHEN NEW.STORED_NAME IS NOT OLD.STORED_NAME
BEGIN
 SELECT RAISE(ABORT,'AUD_UPLOADS.STORED_NAME is immutable; receive a new upload');
END;

CREATE TRIGGER trg_actor_guard_aud_seed_loads_insert BEFORE INSERT ON AUD_SEED_LOADS
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_SEED_LOADS is written only by etl-craft') END;
END;

CREATE TRIGGER trg_actor_guard_aud_seed_loads_update BEFORE UPDATE ON AUD_SEED_LOADS
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_SEED_LOADS is written only by etl-craft') END;
 SELECT RAISE(ABORT,'AUD_SEED_LOADS is append-only');
END;

CREATE TRIGGER trg_actor_guard_aud_seed_loads_delete BEFORE DELETE ON AUD_SEED_LOADS
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_SEED_LOADS is written only by etl-craft') END;
 SELECT RAISE(ABORT,'AUD_SEED_LOADS is append-only');
END;

CREATE TRIGGER trg_actor_guard_aud_erasure_subjects_insert BEFORE INSERT ON AUD_ERASURE_SUBJECTS
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_ERASURE_SUBJECTS is written only by etl-craft'
         ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_erasure_subjects_update BEFORE UPDATE ON AUD_ERASURE_SUBJECTS
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_ERASURE_SUBJECTS is written only by etl-craft'
         ) END;
 SELECT CASE
     WHEN NOT (OLD.ACTIVE_FLAG='Y'
         AND NEW.ACTIVE_FLAG='N'
         AND NEW.PROJECT_ID IS OLD.PROJECT_ID
         AND NEW.TABLE_NAME IS OLD.TABLE_NAME
         AND NEW.COLUMN_NAME IS OLD.COLUMN_NAME
         AND NEW.SUBJECT_KEY IS OLD.SUBJECT_KEY
         AND NEW.KEY_HMAC IS OLD.KEY_HMAC
         AND NEW.ERASURE_ACTION IS OLD.ERASURE_ACTION
         AND NEW.PRIVACY_KEY_CHECK IS OLD.PRIVACY_KEY_CHECK
         AND NEW.REASON IS OLD.REASON
         AND NEW.CREATED_BY IS OLD.CREATED_BY
         AND NEW.CREATED_AT IS OLD.CREATED_AT) THEN RAISE(ABORT,
         'AUD_ERASURE_SUBJECTS permits only one lift; re-register a new entry'
         ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_erasure_subjects_delete BEFORE DELETE ON AUD_ERASURE_SUBJECTS
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_ERASURE_SUBJECTS is written only by etl-craft'
         ) END;
 SELECT RAISE(ABORT,'AUD_ERASURE_SUBJECTS rows cannot be deleted; use erase --lift');
END;

CREATE TRIGGER trg_privacy_check_aud_erasure_subjects BEFORE INSERT ON AUD_ERASURE_SUBJECTS
BEGIN
 SELECT CASE WHEN (COALESCE((SELECT MIN(PRIVACY_KEY_CHECK)
 FROM AUD_PROTECTION_EVENTS
 WHERE PROJECT_ID=NEW.PROJECT_ID)<>NEW.PRIVACY_KEY_CHECK, FALSE)
 OR COALESCE((SELECT MIN(PRIVACY_KEY_CHECK)
 FROM AUD_ERASURE_SUBJECTS
 WHERE PROJECT_ID=NEW.PROJECT_ID)<>NEW.PRIVACY_KEY_CHECK, FALSE)) THEN RAISE(ABORT,
     'Privacy.Hmac_secret differs from project history; restore the original secret'
     ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_protection_events_insert BEFORE INSERT ON AUD_PROTECTION_EVENTS
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_PROTECTION_EVENTS is written only by etl-craft'
         ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_protection_events_update BEFORE UPDATE ON AUD_PROTECTION_EVENTS
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_PROTECTION_EVENTS is written only by etl-craft'
         ) END;
 SELECT RAISE(ABORT,'AUD_PROTECTION_EVENTS is append-only');
END;

CREATE TRIGGER trg_actor_guard_aud_protection_events_delete BEFORE DELETE ON AUD_PROTECTION_EVENTS
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_PROTECTION_EVENTS is written only by etl-craft'
         ) END;
 SELECT RAISE(ABORT,'AUD_PROTECTION_EVENTS is append-only');
END;

CREATE TRIGGER trg_privacy_check_aud_protection_events BEFORE INSERT ON AUD_PROTECTION_EVENTS
BEGIN
 SELECT CASE WHEN (COALESCE((SELECT MIN(PRIVACY_KEY_CHECK)
 FROM AUD_PROTECTION_EVENTS
 WHERE PROJECT_ID=NEW.PROJECT_ID)<>NEW.PRIVACY_KEY_CHECK, FALSE)
 OR COALESCE((SELECT MIN(PRIVACY_KEY_CHECK)
 FROM AUD_ERASURE_SUBJECTS
 WHERE PROJECT_ID=NEW.PROJECT_ID)<>NEW.PRIVACY_KEY_CHECK, FALSE)) THEN RAISE(ABORT,
     'Privacy.Hmac_secret differs from project history; restore the original secret'
     ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_run_parameter_overrides_insert
BEFORE INSERT
ON AUD_RUN_PARAMETER_OVERRIDES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_RUN_PARAMETER_OVERRIDES is written only by etl-craft; use etl-craft run'
        ) END; END;

CREATE TRIGGER trg_actor_guard_aud_run_parameter_overrides_update
BEFORE UPDATE ON AUD_RUN_PARAMETER_OVERRIDES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_RUN_PARAMETER_OVERRIDES is written only by etl-craft; use etl-craft run'
        ) END; END;

CREATE TRIGGER trg_actor_guard_aud_run_parameter_overrides_delete
BEFORE DELETE ON AUD_RUN_PARAMETER_OVERRIDES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_RUN_PARAMETER_OVERRIDES is written only by etl-craft; use etl-craft run'
        ) END; END;

CREATE TRIGGER trg_run_overrides_update BEFORE UPDATE ON AUD_RUN_PARAMETER_OVERRIDES
BEGIN SELECT RAISE(ABORT, 'run parameter overrides are immutable; start a new run'); END;

CREATE TRIGGER trg_run_overrides_delete BEFORE DELETE ON AUD_RUN_PARAMETER_OVERRIDES
WHEN etl_craft_purpose() <> 'retention'
BEGIN SELECT RAISE(ABORT, 'run parameter overrides are immutable; start a new run'); END;

CREATE TRIGGER trg_cfg_roles_no_delete BEFORE DELETE ON CFG_ROLES
BEGIN SELECT RAISE(ABORT, 'CFG_ROLES: use ACTIVE_FLAG=N instead of deleting'); END;

CREATE TRIGGER trg_cfg_role_actions_no_delete BEFORE DELETE ON CFG_ROLE_ACTIONS
BEGIN SELECT RAISE(ABORT, 'CFG_ROLE_ACTIONS: use ACTIVE_FLAG=N instead of deleting'); END;

CREATE TRIGGER trg_cfg_access_grants_no_delete BEFORE DELETE ON CFG_ACCESS_GRANTS
BEGIN SELECT RAISE(ABORT, 'CFG_ACCESS_GRANTS: use ACTIVE_FLAG=N instead of deleting'); END;
