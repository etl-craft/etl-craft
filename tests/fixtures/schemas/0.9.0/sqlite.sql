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
--     AFTER UPDATE triggers keep CREATED_BY and CREATE_DATE unchanged and stamp UPDATED_DATE,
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

-- Named task-routing pools, with the same actor guards and history as other configuration.
CREATE TABLE CFG_POOLS (
    POOL_NAME    VARCHAR(128) NOT NULL PRIMARY KEY,
    DESCRIPTION  VARCHAR,
    ACTIVE_FLAG  VARCHAR(1) NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY   VARCHAR NOT NULL DEFAULT (etl_craft_actor()),
    CREATE_DATE  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00'),
    UPDATED_BY   VARCHAR NOT NULL DEFAULT (etl_craft_actor()),
    UPDATED_DATE TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00')
);

-- Projects own pipeline namespaces and approved warehouse connections.
CREATE TABLE CFG_PROJECTS (
    PROJECT_ID             INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_CODE           VARCHAR NOT NULL,
    PROJECT_NAME           VARCHAR NOT NULL,
    TIMEZONE               VARCHAR NOT NULL DEFAULT 'UTC',
    DEFAULT_POOL           VARCHAR(128) NOT NULL REFERENCES CFG_POOLS(POOL_NAME),
    MAX_RUNNING_TASKS      INTEGER NOT NULL DEFAULT 8 CHECK (MAX_RUNNING_TASKS > 0),
    ACTIVE_FLAG            VARCHAR(1) NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY             VARCHAR NOT NULL DEFAULT (etl_craft_actor()),
    CREATE_DATE            TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY             VARCHAR NOT NULL DEFAULT (etl_craft_actor()),
    UPDATED_DATE           TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    ENVIRONMENT_TYPE       VARCHAR(16) NOT NULL DEFAULT 'CUSTOM'
        CHECK (ENVIRONMENT_TYPE IN ('DEV', 'SIT', 'UAT', 'PROD', 'SANDBOX', 'CUSTOM')),
    ENVIRONMENT_NAME       VARCHAR,
    GOVERNANCE             VARCHAR(16) NOT NULL DEFAULT 'STRICT'
        CHECK (GOVERNANCE IN ('STRICT',
            'RELAXED') AND NOT (ENVIRONMENT_TYPE='PROD' AND GOVERNANCE='RELAXED')),
    SCHEMA_CHECK_SCHEDULE  VARCHAR,
    SCHEMA_CHECK_ON_DEMAND VARCHAR(1) NOT NULL DEFAULT 'Y'
        CHECK (SCHEMA_CHECK_ON_DEMAND IN ('Y', 'N')),
    ALLOWED_AUTO_RESTARTS  VARCHAR NOT NULL DEFAULT 'SCHEDULE|ALWAYS'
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
    CREATE_DATE   TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00'),
    UPDATED_BY    VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00'),
    CONSTRAINT ck_calendars_active CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_calendars_code CHECK (length(CALENDAR_CODE) > 0)
);

CREATE UNIQUE INDEX ux_calendars_code ON CFG_CALENDARS (PROJECT_ID, CALENDAR_CODE);

-- One row per pipeline: its code, schedule, SLA, refresh type and generated-DAG settings.
CREATE TABLE CFG_PIPELINES (
    PIPELINE_ID            INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_CODE          VARCHAR NOT NULL,
    PIPELINE_NAME          VARCHAR NOT NULL,
    DESCRIPTION            VARCHAR,
    RUN_SCHEDULE           VARCHAR,
    SLA_IN_HOURS           NUMERIC,
    REFRESH_TYPE           VARCHAR NOT NULL,
    ACTIVE_FLAG            VARCHAR NOT NULL DEFAULT 'Y',
    PIPELINE_PARAMETERS    TEXT,
    CREATED_BY             VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE            TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY             VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE           TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    SCHEDULE_TIMEZONE      VARCHAR,
    CATCHUP                VARCHAR(1) NOT NULL DEFAULT 'N'
        CONSTRAINT ck_schedule_catchup
        CHECK (CATCHUP IN ('Y', 'N')),
    MAX_CATCHUP_RUNS       INT NOT NULL DEFAULT 1
        CONSTRAINT ck_schedule_catchup_runs
        CHECK (MAX_CATCHUP_RUNS > 0 AND typeof(MAX_CATCHUP_RUNS) = 'integer'),
    OVERLAP_POLICY         VARCHAR NOT NULL DEFAULT 'SKIP'
        CONSTRAINT ck_schedule_overlap
        CHECK (OVERLAP_POLICY IN ('SKIP', 'QUEUE')),
    SCHEDULE_START_DATE    DATE,
    MAX_PARALLEL_TASKS     INTEGER NOT NULL DEFAULT 8 CHECK (MAX_PARALLEL_TASKS > 0),
    PRIORITY               INTEGER NOT NULL DEFAULT 0,
    PROJECT_ID             BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    BLOCK_ON_REPARSE_ERROR VARCHAR(1) NOT NULL DEFAULT 'N'
        CONSTRAINT ck_pipeline_block_reparse
        CHECK (BLOCK_ON_REPARSE_ERROR IN ('Y', 'N')),
    START_CONDITION        TEXT,
    CONSUME_REPAIRS        VARCHAR(1) NOT NULL DEFAULT 'Y'
        CONSTRAINT ck_pipelines_consume_repairs
        CHECK (CONSUME_REPAIRS IN ('Y', 'N')),
    CALENDAR_ID            BIGINT REFERENCES CFG_CALENDARS(CALENDAR_ID),
    NON_BUSINESS_DAY       VARCHAR(17) NOT NULL DEFAULT 'SKIP'
        CHECK (NON_BUSINESS_DAY IN ('SKIP', 'NEXT_BUSINESS_DAY')),
    STEWARDABLE_FLAG       VARCHAR(1) NOT NULL DEFAULT 'N' CHECK (STEWARDABLE_FLAG IN ('Y','N')),
    -- What may start a pipeline on its own: SCHEDULE (its RUN_SCHEDULE, the default), run endings,
    -- or NONE.
    AUTO_RESTART_CONDITION VARCHAR NOT NULL DEFAULT 'SCHEDULE'
        CHECK (length(AUTO_RESTART_CONDITION) > 0 AND AUTO_RESTART_CONDITION NOT GLOB '*[^A-Z|]*'),
    -- TASK (or NULL) commits each source position when its task succeeds; RUN holds them until
    -- the run ends SUCCESS or SKIPPED. validate refuses any other value.
    COMMIT_POSITIONS       VARCHAR(4) NOT NULL DEFAULT 'TASK'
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

-- A pipeline named by a start condition.
CREATE TABLE CFG_PIPELINE_DEPENDENCY (
    PIPELINE_DEPENDENCY_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID            BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    DEPENDS_ON_PIPELINE_ID BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    ACTIVE_FLAG            VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY             VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE            TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY             VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE           TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT ck_pipedep_active_flag CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_pipedep_no_self_dep CHECK (PIPELINE_ID <> DEPENDS_ON_PIPELINE_ID)
);

CREATE UNIQUE INDEX ux_pipedep_edge_identity
ON CFG_PIPELINE_DEPENDENCY (PIPELINE_ID, DEPENDS_ON_PIPELINE_ID);
CREATE INDEX ix_pipedep_depends_on ON CFG_PIPELINE_DEPENDENCY (DEPENDS_ON_PIPELINE_ID);

-- Project-scoped object contracts; deployed warehouse structure remains authoritative.
CREATE TABLE CFG_TABLES (
    TABLE_ID                INTEGER PRIMARY KEY AUTOINCREMENT,
    CATALOG_NAME            VARCHAR,
    SCHEMA_NAME             VARCHAR NOT NULL,
    TABLE_NAME              VARCHAR NOT NULL,
    OBJECT_KIND             VARCHAR,
    ACTIVE_FLAG             VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY              VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE             TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY              VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE            TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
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
    CONSTRAINT ck_tables_kind CHECK (OBJECT_KIND IS NULL OR OBJECT_KIND IN ('TABLE','VIEW'))
);

CREATE UNIQUE INDEX ux_tables_catalog_identity
ON CFG_TABLES (PROJECT_ID, CATALOG_NAME, SCHEMA_NAME, TABLE_NAME)
WHERE CATALOG_NAME IS NOT NULL;
CREATE UNIQUE INDEX ux_tables_no_catalog_identity
ON CFG_TABLES (PROJECT_ID, SCHEMA_NAME, TABLE_NAME)
WHERE CATALOG_NAME IS NULL;
CREATE INDEX ix_cfg_tables_warehouse_object
ON CFG_TABLES(lower(SCHEMA_NAME), lower(TABLE_NAME), lower(CATALOG_NAME));

-- One row per task: its pipeline, handler and run condition (a condition over the tasks it names).
CREATE TABLE CFG_TASKS (
    TASK_ID             INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_CODE           VARCHAR NOT NULL,
    TASK_TYPE           VARCHAR NOT NULL,
    PIPELINE_ID         BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    HANDLER             VARCHAR NOT NULL,
    RUN_CONDITION       VARCHAR,
    ACTIVE_FLAG         VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY          VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE         TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY          VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE        TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    TARGET_TABLE_ID     BIGINT REFERENCES CFG_TABLES(TABLE_ID),
    TARGET_ACTIVE_FLAG  VARCHAR(1) NOT NULL DEFAULT 'Y'
        CONSTRAINT ck_tasks_target_active
        CHECK (TARGET_ACTIVE_FLAG IN ('Y', 'N')),
    CONSTRAINT ck_tasks_code
        CHECK (TASK_CODE GLOB '[A-Za-z]*'
            AND TASK_CODE NOT GLOB '*[^A-Za-z0-9_]*'
            AND length(TASK_CODE) <= 128
            AND instr(TASK_CODE,
            char(0)) = 0),
    CONSTRAINT ck_tasks_task_type CHECK (TASK_TYPE IN ('INGESTION','ETL')),
    CONSTRAINT ck_tasks_handler
        CHECK (HANDLER IN ('PYTHON',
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

-- The tasks each task's RUN_CONDITION names, derived by deploy and re-parse; teams do not write it.
CREATE TABLE CFG_TASK_DEPENDENCY (
    TASK_DEPENDENCY_ID     INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID            BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    TASK_ID                BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    DEPENDS_ON_PIPELINE_ID BIGINT REFERENCES CFG_PIPELINES(PIPELINE_ID),
    DEPENDS_ON_TASK_ID     BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    ACTIVE_FLAG            VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY             VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE            TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY             VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE           TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT ck_taskdep_active_flag CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_taskdep_no_self_dep
        CHECK (NOT (TASK_ID = DEPENDS_ON_TASK_ID AND PIPELINE_ID = DEPENDS_ON_PIPELINE_ID))
);

CREATE UNIQUE INDEX ux_taskdep_edge_identity ON CFG_TASK_DEPENDENCY (TASK_ID, DEPENDS_ON_TASK_ID);
CREATE INDEX ix_taskdep_depends_on ON CFG_TASK_DEPENDENCY (DEPENDS_ON_TASK_ID);

-- A task's settings, as name and value rows; each handler reads its own names.
CREATE TABLE CFG_TASK_PARAMETERS (
    TASK_PARAMETER_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_ID           BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    PARAMETER_NAME    VARCHAR NOT NULL,
    PARAMETER_VALUE   VARCHAR,
    ACTIVE_FLAG       VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY        VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE       TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY        VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE      TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT ck_taskparameters_target CHECK (upper(trim(PARAMETER_NAME)) <> 'TARGET_OBJECT'),
    CONSTRAINT ck_taskparameters_active_flag CHECK (ACTIVE_FLAG IN ('Y','N'))
);

CREATE UNIQUE INDEX ux_taskparameters_name_identity
ON CFG_TASK_PARAMETERS (TASK_ID, PARAMETER_NAME);

-- A BUSINESS_RULES task's rules: a correlated SELECT that finds rows of the referenced target that
-- break it, and what a failing row gets flagged as.
CREATE TABLE CFG_BUSINESS_RULES (
    BUSINESS_RULE_ID         INTEGER PRIMARY KEY AUTOINCREMENT,
    BUSINESS_RULE_NAME       VARCHAR NOT NULL,
    PIPELINE_ID              BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    TASK_ID                  BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    BUSINESS_RULE_SQL        VARCHAR NOT NULL,
    BUSINESS_RULE_TYPE       VARCHAR NOT NULL,
    BUSINESS_RULE_KEY_COLUMN VARCHAR,
    SEQUENCE_NUMBER          BIGINT NOT NULL,
    ACTIVE_FLAG              VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY               VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE              TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY               VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE             TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    TARGET_TABLE_ID          BIGINT NOT NULL REFERENCES CFG_TABLES(TABLE_ID),
    BUSINESS_RULE_LEVEL      VARCHAR(8) NOT NULL DEFAULT 'ROW',
    CONSTRAINT ck_br_level CHECK (BUSINESS_RULE_LEVEL IN ('ROW','TABLE')),
    CONSTRAINT ck_br_level_key
        CHECK ((BUSINESS_RULE_LEVEL='ROW' AND NULLIF(trim(BUSINESS_RULE_KEY_COLUMN),
            '') IS NOT NULL)
                OR (BUSINESS_RULE_LEVEL='TABLE'
                    AND (BUSINESS_RULE_KEY_COLUMN IS NULL OR BUSINESS_RULE_KEY_COLUMN='')
                    AND BUSINESS_RULE_TYPE<>'INCOMPLETE')),
    CONSTRAINT ck_br_type CHECK (BUSINESS_RULE_TYPE IN ('INCOMPLETE','REJECT','REPORT')),
    CONSTRAINT ck_br_active_flag CHECK (ACTIVE_FLAG IN ('Y','N'))
);

CREATE UNIQUE INDEX ux_br_name_identity ON CFG_BUSINESS_RULES (TASK_ID, BUSINESS_RULE_NAME);
CREATE INDEX ix_br_pipeline ON CFG_BUSINESS_RULES (PIPELINE_ID);

-- Immutable reviewed project manifests and their content-addressed artifact locations.
CREATE TABLE AUD_PROJECT_BUNDLES (
    BUNDLE_ID                 VARCHAR(64) PRIMARY KEY,
    MANIFEST                  TEXT NOT NULL,
    CREATED_BY                VARCHAR NOT NULL,
    CREATED_AT                TIMESTAMP NOT NULL,
    PROJECT_ID                BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    CONNECTIONS_SHA256        VARCHAR(64) NOT NULL DEFAULT
        '0000000000000000000000000000000000000000000000000000000000000000'
        ,
    CONNECTIONS_APPROVED_FLAG VARCHAR(1) NOT NULL DEFAULT 'N'
        CHECK (CONNECTIONS_APPROVED_FLAG IN ('Y', 'N')),
    MAX_WAREHOUSE_QUERIES     INTEGER
        CHECK (MAX_WAREHOUSE_QUERIES IS NULL OR MAX_WAREHOUSE_QUERIES > 0),
    PUBLISHED_PART            VARCHAR(16) NOT NULL DEFAULT 'BOTH'
        CHECK (PUBLISHED_PART IN ('BOTH', 'CODE', 'CONNECTOR'))
);

CREATE INDEX ix_project_bundles_latest
ON AUD_PROJECT_BUNDLES (PROJECT_ID, CREATED_AT DESC, BUNDLE_ID DESC);
CREATE INDEX ix_project_bundle_age ON AUD_PROJECT_BUNDLES(PROJECT_ID,CREATED_AT,BUNDLE_ID);

-- One row per task per run, updated by each attempt: the latest attempt's status, counts,
-- message and log tail.
CREATE TABLE AUD_TASK_RUN_LOG (
    TASK_RUN_ID        INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_ID            BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    PIPELINE_RUN_ID    BIGINT NOT NULL REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    START_DATE         TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    END_DATE           TIMESTAMP,
    STATUS             VARCHAR NOT NULL,
    SOURCE_COUNT       BIGINT,
    INSERT_COUNT       BIGINT,
    UPDATE_COUNT       BIGINT,
    DELETE_COUNT       BIGINT,
    ERROR_MESSAGE      VARCHAR,
    TASK_LOG           VARCHAR,
    ATTEMPT_COUNT      INT NOT NULL DEFAULT 1,
    ROWS_WRITTEN       BIGINT,
    REJECT_COUNT       BIGINT,
    WATERMARK_FROM     TEXT,
    WATERMARK_TO       TEXT,
    TRIGGER_GENERATION INT NOT NULL DEFAULT 0 CHECK (TRIGGER_GENERATION >= 0),
    UPDATED_AT         TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    DUPLICATE_COUNT    BIGINT,
    TASK_RUN_LABEL     VARCHAR NOT NULL DEFAULT '',
    CONSTRAINT ck_task_run_status
        CHECK (STATUS IN ('IN-PROGRESS', 'SUCCESS', 'FAILED', 'SKIPPED', 'CANCELLED'))
);

CREATE UNIQUE INDEX ux_task_run_one_per_pipeline_run ON AUD_TASK_RUN_LOG (TASK_ID, PIPELINE_RUN_ID);
CREATE INDEX ix_task_run_pipeline_run ON AUD_TASK_RUN_LOG (PIPELINE_RUN_ID);
CREATE INDEX ix_catalog_task_runs ON AUD_TASK_RUN_LOG (TASK_ID, TASK_RUN_ID DESC);

-- One row per pipeline run: its status, when it ran, whether it met its SLA, the date it ran
-- as of (RUN_DATE, the SQL tasks' $$run_date), and whether it was part of a backfill.
CREATE TABLE AUD_PIPELINES_RUN_LOG (
    PIPELINE_RUN_ID          INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID              BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    START_DATE               TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    END_DATE                 TIMESTAMP,
    STATUS                   VARCHAR NOT NULL,
    SLA_STATUS               VARCHAR(8),
    RUN_DATE                 DATE,
    BACKFILL                 VARCHAR(1) NOT NULL DEFAULT 'N',
    RUN_KEY                  VARCHAR NOT NULL DEFAULT ('manual:' || lower(hex(randomblob(16)))),
    TRIGGER_KIND             VARCHAR NOT NULL DEFAULT 'MANUAL',
    OWNER_ID                 VARCHAR,
    LEASE_EXPIRES_AT         TIMESTAMP,
    OUTPUT_REVISION          INT NOT NULL DEFAULT 1,
    CONFIG_SHA256            VARCHAR(64),
    STARTED_BY               VARCHAR DEFAULT (etl_craft_actor()),
    STARTED_BY_KIND          VARCHAR DEFAULT (etl_craft_actor_kind())
        CONSTRAINT ck_aud_pipelines_run_log_started_by_kind
        CHECK (STARTED_BY_KIND IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    ENDED_BY                 VARCHAR,
    ENDED_BY_KIND            VARCHAR
        CONSTRAINT ck_aud_pipelines_run_log_ended_by_kind
        CHECK (ENDED_BY_KIND IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    REPAIR_PENDING           VARCHAR NOT NULL DEFAULT 'N'
        CONSTRAINT ck_run_repair_pending
        CHECK (REPAIR_PENDING IN ('Y', 'N')),
    WRITER                   VARCHAR(128) NOT NULL DEFAULT 'etl-craft'
        CONSTRAINT ck_run_writer
        CHECK (length(trim(WRITER)) BETWEEN 1 AND 128),
    TASK_SELECTION           TEXT,
    EXCLUSIVE_RUN            VARCHAR(1) NOT NULL DEFAULT 'Y'
        CONSTRAINT ck_run_exclusive
        CHECK (EXCLUSIVE_RUN IN ('Y', 'N') AND (EXCLUSIVE_RUN='Y' OR TASK_SELECTION IS NOT NULL)),
    TRIGGERED_BY_TASK_RUN_ID BIGINT REFERENCES AUD_TASK_RUN_LOG(TASK_RUN_ID),
    SSO_GROUP_IDS            TEXT NOT NULL DEFAULT '[]',
    BUNDLE_ID                VARCHAR(64) REFERENCES AUD_PROJECT_BUNDLES(BUNDLE_ID),
    METADATA_VERSION         VARCHAR(64),
    METADATA_SNAPSHOT        TEXT,
    UPDATED_AT               TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    SLA_BREACHED_AT          TIMESTAMP,
    RUN_LABEL                VARCHAR NOT NULL DEFAULT '',
    FULL_REFRESH             VARCHAR(1) NOT NULL DEFAULT 'N'
        CONSTRAINT ck_run_full_refresh
        CHECK (FULL_REFRESH IN ('Y', 'N')),
    FULL_REFRESH_PLAN        TEXT
        CONSTRAINT ck_run_full_refresh_plan
        CHECK ((FULL_REFRESH = 'Y') = (FULL_REFRESH_PLAN IS NOT NULL)),
    CONSTRAINT ck_pipeline_run_trigger_kind
        CHECK (TRIGGER_KIND IN ('SCHEDULE',
            'MANUAL',
            'BACKFILL',
            'ORCHESTRATOR',
            'STAND_IN',
            'PIPELINE_TASK',
            'RESTART')),
    CONSTRAINT ck_pipeline_run_backfill CHECK (BACKFILL IN ('Y','N')),
    CONSTRAINT ck_pipeline_run_status
        CHECK (STATUS IN ('QUEUED', 'IN-PROGRESS', 'SUCCESS', 'FAILED', 'SKIPPED', 'CANCELLED')),
    CONSTRAINT ck_pipeline_run_sla_status CHECK (SLA_STATUS IN ('MET','BREACHED'))
);

CREATE UNIQUE INDEX ux_pipeline_run_one_active
ON AUD_PIPELINES_RUN_LOG (PIPELINE_ID)
WHERE STATUS = 'IN-PROGRESS' AND EXCLUSIVE_RUN='Y';
CREATE INDEX ix_catalog_pipeline_runs ON AUD_PIPELINES_RUN_LOG (PIPELINE_ID, PIPELINE_RUN_ID DESC);
CREATE UNIQUE INDEX ux_pipeline_run_key ON AUD_PIPELINES_RUN_LOG (PIPELINE_ID, RUN_KEY);
CREATE INDEX ix_run_trigger_task ON AUD_PIPELINES_RUN_LOG (TRIGGERED_BY_TASK_RUN_ID);
CREATE INDEX ix_pipeline_schedule_key
ON AUD_PIPELINES_RUN_LOG (PIPELINE_ID, RUN_KEY)
WHERE TRIGGER_KIND = 'SCHEDULE';
-- Scheduled keys sort by their UTC instant, byte-wise: Monitor reads a window across pipelines.
CREATE INDEX ix_schedule_run_keys
ON AUD_PIPELINES_RUN_LOG (RUN_KEY)
WHERE TRIGGER_KIND = 'SCHEDULE';
CREATE INDEX ix_pipeline_runs_pending
ON AUD_PIPELINES_RUN_LOG (PIPELINE_ID, PIPELINE_RUN_ID)
WHERE STATUS IN ('QUEUED', 'IN-PROGRESS');
CREATE INDEX ix_pipeline_runs_retention ON AUD_PIPELINES_RUN_LOG (PIPELINE_ID, START_DATE);
CREATE INDEX ix_metrics_runs
ON AUD_PIPELINES_RUN_LOG (STATUS, PIPELINE_ID, PIPELINE_RUN_ID)
WHERE STATUS IN ('QUEUED', 'IN-PROGRESS');
CREATE INDEX ix_pipeline_run_bundle ON AUD_PIPELINES_RUN_LOG(BUNDLE_ID);
CREATE INDEX ix_project_health_runs_end
ON AUD_PIPELINES_RUN_LOG (END_DATE, PIPELINE_ID)
WHERE END_DATE IS NOT NULL;
CREATE INDEX ix_project_health_running
ON AUD_PIPELINES_RUN_LOG (PIPELINE_ID)
WHERE STATUS='IN-PROGRESS';
CREATE INDEX ix_seed_successful_runs
ON AUD_PIPELINES_RUN_LOG(END_DATE, PIPELINE_RUN_ID)
WHERE STATUS='SUCCESS' AND END_DATE IS NOT NULL;
CREATE INDEX ix_alert_source_failure
ON AUD_PIPELINES_RUN_LOG(PIPELINE_ID, PIPELINE_RUN_ID)
WHERE STATUS='FAILED';
CREATE INDEX ix_alert_source_sla
ON AUD_PIPELINES_RUN_LOG(PIPELINE_ID, PIPELINE_RUN_ID)
WHERE SLA_STATUS='BREACHED';

-- Every change an operator made to a run: a task or a run marked, a stand-in run recorded, a run
-- cancelled or reopened, a task reset to run again or run again, a task run without its
-- dependencies, and a dependency gate bypassed. TASK_ID is NULL for a change to the run.
-- FROM_STATUS and PREVIOUS_MESSAGE keep what the row held before, so nothing is erased;
-- TO_STATUS is NULL for a task reset to not run yet.
CREATE TABLE AUD_RUN_INTERVENTIONS (
    INTERVENTION_ID   INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID       BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    PIPELINE_RUN_ID   BIGINT NOT NULL REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    TASK_ID           BIGINT REFERENCES CFG_TASKS(TASK_ID),
    ACTION            VARCHAR(24) NOT NULL,
    FROM_STATUS       VARCHAR(16),
    TO_STATUS         VARCHAR(16),
    ROWS_WRITTEN       BIGINT,
    PREVIOUS_MESSAGE  VARCHAR,
    REASON            VARCHAR NOT NULL,
    REQUESTED_BY      VARCHAR NOT NULL,
    REQUESTED_AT      TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    REQUESTED_BY_KIND VARCHAR DEFAULT (etl_craft_actor_kind())
        CONSTRAINT ck_aud_run_interventions_requested_by_kind
        CHECK (REQUESTED_BY_KIND IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    ITEM_KEY          VARCHAR(512),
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
CREATE TABLE AUD_PIPELINE_PAUSES (
    PIPELINE_PAUSE_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID       BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    PAUSED_AT         TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    PAUSED_BY         VARCHAR NOT NULL,
    REASON            VARCHAR NOT NULL,
    RESUMED_AT        TIMESTAMP,
    RESUMED_BY        VARCHAR,
    RESUME_REASON     VARCHAR,
    PAUSED_BY_KIND    VARCHAR DEFAULT (etl_craft_actor_kind())
        CONSTRAINT ck_aud_pipeline_pauses_paused_by_kind
        CHECK (PAUSED_BY_KIND IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    RESUMED_BY_KIND   VARCHAR
        CONSTRAINT ck_aud_pipeline_pauses_resumed_by_kind
        CHECK (RESUMED_BY_KIND IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    UPDATED_AT        TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    TASK_ID           BIGINT REFERENCES CFG_TASKS(TASK_ID),
    OUTCOME           VARCHAR(16),
    EXPIRES_AT        TIMESTAMP,
    ACTIVE_RUNS       VARCHAR(8),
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
ON AUD_PIPELINE_PAUSES (PIPELINE_ID)
WHERE RESUMED_AT IS NULL AND TASK_ID IS NULL;
CREATE UNIQUE INDEX ux_task_pauses_open
ON AUD_PIPELINE_PAUSES (TASK_ID)
WHERE RESUMED_AT IS NULL AND TASK_ID IS NOT NULL;
CREATE INDEX ix_task_pauses_versions ON AUD_PIPELINE_PAUSES (TASK_ID,PIPELINE_PAUSE_ID);
CREATE INDEX ix_pause_identity_text ON AUD_PIPELINE_PAUSES ((CAST(PIPELINE_PAUSE_ID AS varchar)));
CREATE INDEX ix_pause_history ON AUD_PIPELINE_PAUSES (PIPELINE_ID,RESUMED_AT DESC);
CREATE INDEX ix_pipeline_pause_resume
ON AUD_PIPELINE_PAUSES (PIPELINE_ID, RESUMED_AT DESC)
WHERE TASK_ID IS NULL AND RESUMED_AT IS NOT NULL;
CREATE INDEX ix_pause_retention
ON AUD_PIPELINE_PAUSES (COALESCE(RESUMED_AT, EXPIRES_AT), PIPELINE_PAUSE_ID);

-- One row per business rule per task run: whether the rule ran, and how long it took.
CREATE TABLE AUD_BUSINESS_RULES_RUN_LOG (
    BUSINESS_RULE_RUN_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    BUSINESS_RULE_ID     BIGINT NOT NULL REFERENCES CFG_BUSINESS_RULES(BUSINESS_RULE_ID),
    TASK_RUN_ID          BIGINT NOT NULL REFERENCES AUD_TASK_RUN_LOG(TASK_RUN_ID),
    START_DATE           TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    END_DATE             TIMESTAMP,
    STATUS               VARCHAR NOT NULL,
    UPDATED_AT           TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    PASSED               VARCHAR(1) CHECK (PASSED IN ('Y','N')),
    OBSERVED             VARCHAR(4096) CHECK (length(OBSERVED)<=4096),
    DETAIL               VARCHAR(4096) CHECK (length(DETAIL)<=4096),
    CONSTRAINT ck_br_run_status CHECK (STATUS IN ('IN-PROGRESS','SUCCESS','FAILED','SKIPPED'))
);

CREATE UNIQUE INDEX ux_br_run_one_per_task_run
ON AUD_BUSINESS_RULES_RUN_LOG (BUSINESS_RULE_ID, TASK_RUN_ID);
CREATE INDEX ix_rule_runs_task_run ON AUD_BUSINESS_RULES_RUN_LOG (TASK_RUN_ID);
CREATE INDEX ix_rule_runs_in_progress
ON AUD_BUSINESS_RULES_RUN_LOG (TASK_RUN_ID)
WHERE STATUS='IN-PROGRESS';

-- The rows each rule flagged, by key; a flag is cleared (ACTIVE_FLAG 'N') once its row passes.
CREATE TABLE AUD_BUSINESS_RULES_RESULTS (
    BUSINESS_RULE_RESULT_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    BUSINESS_RULE_RUN_ID    BIGINT NOT NULL
        REFERENCES AUD_BUSINESS_RULES_RUN_LOG(BUSINESS_RULE_RUN_ID),
    BUSINESS_RULE_ID        BIGINT NOT NULL REFERENCES CFG_BUSINESS_RULES(BUSINESS_RULE_ID),
    BUSINESS_RULE_KEY       VARCHAR NOT NULL,
    STATUS                  VARCHAR NOT NULL,
    ACTIVE_FLAG             VARCHAR NOT NULL DEFAULT 'Y',
    START_DATE              TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    END_DATE                TIMESTAMP,
    TARGET_CATALOG_NAME     VARCHAR,
    TARGET_SCHEMA_NAME      VARCHAR NOT NULL,
    TARGET_TABLE_NAME       VARCHAR NOT NULL,
    UPDATED_AT              TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CONSTRAINT ck_brresults_status CHECK (STATUS IN ('INCOMPLETE','REJECT','REPORT')),
    CONSTRAINT ck_brresults_active_flag CHECK (ACTIVE_FLAG IN ('Y','N'))
);

CREATE INDEX ix_brresults_run ON AUD_BUSINESS_RULES_RESULTS (BUSINESS_RULE_RUN_ID);
CREATE INDEX ix_brresults_rule ON AUD_BUSINESS_RULES_RESULTS (BUSINESS_RULE_ID);
CREATE UNIQUE INDEX ux_brresults_active_key
ON AUD_BUSINESS_RULES_RESULTS (BUSINESS_RULE_ID, BUSINESS_RULE_KEY)
WHERE ACTIVE_FLAG = 'Y';

-- Where each incremental Python script got to: the offset it reads from next.
CREATE TABLE AUD_TASK_OFFSET_TRACKER (
    TASK_ID                BIGINT PRIMARY KEY REFERENCES CFG_TASKS(TASK_ID),
    OFFSET_TYPE            VARCHAR NOT NULL,
    OFFSET_VALUE           VARCHAR,
    LAST_UPDATED_TIMESTAMP TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_AT             TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    PENDING_TASK_RUN_ID    BIGINT REFERENCES AUD_TASK_RUN_LOG(TASK_RUN_ID),
    PENDING_UPPER_BOUND    TIMESTAMP
        CONSTRAINT ck_offset_pending
        CHECK ( (PENDING_TASK_RUN_ID IS NULL AND PENDING_UPPER_BOUND IS NULL)
            OR (PENDING_TASK_RUN_ID IS NOT NULL
                AND PENDING_UPPER_BOUND IS NOT NULL
                AND OFFSET_TYPE='TIMESTAMP') ),
    CONSTRAINT ck_offset_type CHECK (OFFSET_TYPE IN ('NUMBER','TEXT','TIMESTAMP','PARTITIONS'))
);

CREATE INDEX ix_offset_pending_owner
ON AUD_TASK_OFFSET_TRACKER (PENDING_TASK_RUN_ID)
WHERE PENDING_TASK_RUN_ID IS NOT NULL;
CREATE INDEX ix_offset_clock ON AUD_TASK_OFFSET_TRACKER (LAST_UPDATED_TIMESTAMP);
CREATE INDEX ix_offset_pending_clock ON AUD_TASK_OFFSET_TRACKER (PENDING_UPPER_BOUND);

-- The last schedule tick a pipeline skipped because its run was still active: no run row is kept.
CREATE TABLE AUD_SCHEDULE_CURSORS (
    PIPELINE_ID   BIGINT PRIMARY KEY REFERENCES CFG_PIPELINES(PIPELINE_ID),
    LAST_TICK_KEY VARCHAR NOT NULL,
    UPDATED_AT    TIMESTAMP NOT NULL
);

-- Column lineage traced from each SQL task's SELECT, stored by a hash of what it depends on.
CREATE TABLE AUD_COLUMN_LINEAGE (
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

CREATE INDEX ix_column_lineage_task ON AUD_COLUMN_LINEAGE (TASK_ID, SOURCE_SQL_HASH);
CREATE INDEX ix_column_lineage_target
ON AUD_COLUMN_LINEAGE (TARGET_CATALOG_NAME, TARGET_SCHEMA_NAME, TARGET_TABLE_NAME, TARGET_COLUMN);
CREATE INDEX ix_column_lineage_source
ON AUD_COLUMN_LINEAGE (SOURCE_CATALOG_NAME, SOURCE_SCHEMA_NAME, SOURCE_TABLE_NAME, SOURCE_COLUMN);

-- Table lineage fingerprints and validity intervals, retained when edges change.
CREATE TABLE AUD_LINEAGE_VERSIONS (
    LINEAGE_VERSION_ID  INTEGER PRIMARY KEY AUTOINCREMENT,
    TARGET_CATALOG_NAME VARCHAR,
    TARGET_SCHEMA_NAME  VARCHAR NOT NULL,
    TARGET_TABLE_NAME   VARCHAR NOT NULL,
    VERSION_NUMBER      INTEGER NOT NULL CHECK (VERSION_NUMBER > 0),
    EDGES_HASH          VARCHAR(64) NOT NULL,
    VALID_FROM          TIMESTAMP NOT NULL,
    VALID_TO            TIMESTAMP NOT NULL,
    CURRENT_FLAG        VARCHAR(1) NOT NULL CHECK (CURRENT_FLAG IN ('Y','N')),
    PROJECT_ID          BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    UPDATED_AT          TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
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

-- Recorded column sources and writing tasks belonging to a table lineage version.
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
CREATE TABLE AUD_DOCS_PUBLICATION (
    DOCS_PUBLICATION_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    PUBLISHED_URL       VARCHAR NOT NULL,
    FIRST_PUBLISHED     TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    LAST_PUBLISHED      TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    PROJECT_ID          BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    UPDATED_AT          TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- The versions of each task's DOCUMENTATION, one row per change.
CREATE TABLE AUD_TASK_DOCUMENTATION (
    TASK_DOCUMENTATION_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_ID               BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    VERSION               INT NOT NULL,
    DOCUMENTATION_HASH    VARCHAR NOT NULL,
    DOCUMENTATION         VARCHAR NOT NULL,
    RECORDED_AT           TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT ux_task_documentation_version UNIQUE (TASK_ID, VERSION)
);

CREATE INDEX ix_task_documentation_task ON AUD_TASK_DOCUMENTATION (TASK_ID, VERSION DESC);

-- Every upstream run a downstream consumed, one row each, never updated: for a dependency on a
-- pipeline, the downstream run and the upstream run; for a dependency on another pipeline's task,
-- the downstream task and the upstream task run. A dependency's latest row is what it last
-- consumed: an upstream run satisfies it only when it is newer than that one. PIPELINE_RUN_ID is
-- NULL on the rows carried over from the trackers this table replaced.
CREATE TABLE AUD_DEPENDENCY_CONSUMPTION (
    CONSUMPTION_ID           INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_DEPENDENCY_ID   BIGINT REFERENCES CFG_PIPELINE_DEPENDENCY(PIPELINE_DEPENDENCY_ID),
    TASK_DEPENDENCY_ID       BIGINT REFERENCES CFG_TASK_DEPENDENCY(TASK_DEPENDENCY_ID),
    PIPELINE_ID              BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    PIPELINE_RUN_ID          BIGINT REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    TASK_ID                  BIGINT REFERENCES CFG_TASKS(TASK_ID),
    DEPENDS_ON_PIPELINE_ID   BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    CONSUMED_PIPELINE_RUN_ID BIGINT NOT NULL REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    CONSUMED_TASK_RUN_ID     BIGINT REFERENCES AUD_TASK_RUN_LOG(TASK_RUN_ID),
    CONSUMED_AT              TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSUMED_REVISION        INT NOT NULL DEFAULT 1,
    CONSTRAINT ck_consumption_one_dependency
        CHECK ( (PIPELINE_DEPENDENCY_ID IS NULL) <> (TASK_DEPENDENCY_ID IS NULL) )
);

CREATE INDEX ix_consumption_pipeline_dependency
ON AUD_DEPENDENCY_CONSUMPTION (PIPELINE_DEPENDENCY_ID, CONSUMPTION_ID);
CREATE INDEX ix_consumption_task_dependency
ON AUD_DEPENDENCY_CONSUMPTION (TASK_DEPENDENCY_ID, CONSUMPTION_ID);
CREATE INDEX ix_consumption_run ON AUD_DEPENDENCY_CONSUMPTION (PIPELINE_RUN_ID);
CREATE INDEX ix_consumption_upstream_run ON AUD_DEPENDENCY_CONSUMPTION (CONSUMED_PIPELINE_RUN_ID);
CREATE INDEX ix_consumption_upstream_task
ON AUD_DEPENDENCY_CONSUMPTION (CONSUMED_TASK_RUN_ID)
WHERE CONSUMED_TASK_RUN_ID IS NOT NULL;
CREATE INDEX ix_consumption_retention ON AUD_DEPENDENCY_CONSUMPTION (CONSUMED_AT);
CREATE INDEX ix_consumed_task_retention ON AUD_DEPENDENCY_CONSUMPTION (CONSUMED_TASK_RUN_ID);
CREATE INDEX ix_consumed_run_retention ON AUD_DEPENDENCY_CONSUMPTION (CONSUMED_PIPELINE_RUN_ID);

-- Every migration applied, from etl-craft (ENGINE) and from the project (PROJECT), with its
-- checksum.
CREATE TABLE SCHEMA_MIGRATIONS (
    SOURCE     VARCHAR NOT NULL,
    VERSION    VARCHAR NOT NULL,
    CHECKSUM   VARCHAR(64) NOT NULL,
    APPLIED_AT TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00'),
    PROJECT_ID BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    CONSTRAINT pk_schema_migrations PRIMARY KEY (SOURCE,PROJECT_ID,VERSION),
    CONSTRAINT ck_schema_migrations_source CHECK (SOURCE IN ('ENGINE','PROJECT')),
    CONSTRAINT ck_schema_migrations_checksum
        CHECK (length(CHECKSUM)=64 AND CHECKSUM NOT GLOB '*[^0-9a-f]*'),
    CONSTRAINT ck_schema_migrations_engine_scope CHECK (SOURCE='PROJECT' OR PROJECT_ID=1)
);

-- Attempt history and the dependencies judged at admission.
CREATE TABLE AUD_TASK_ATTEMPTS (
    ATTEMPT_ID             INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_RUN_ID            BIGINT NOT NULL REFERENCES AUD_TASK_RUN_LOG(TASK_RUN_ID),
    ATTEMPT_NUMBER         INT NOT NULL,
    STATUS                 VARCHAR NOT NULL,
    OWNER_ID               VARCHAR,
    LEASE_EXPIRES_AT       TIMESTAMP,
    HEARTBEAT_AT           TIMESTAMP,
    QUEUED_AT              TIMESTAMP,
    CLAIMED_AT             TIMESTAMP,
    STARTED_AT             TIMESTAMP,
    ENDED_AT               TIMESTAMP,
    HOST                   VARCHAR,
    PID                    INT,
    PROCESS_START          VARCHAR,
    EXIT_CODE              INT,
    SOURCE_COUNT           BIGINT,
    INSERT_COUNT           BIGINT,
    UPDATE_COUNT           BIGINT,
    DELETE_COUNT           BIGINT,
    ROWS_WRITTEN           BIGINT,
    ERROR_MESSAGE          VARCHAR,
    TASK_LOG               VARCHAR,
    LOG_PATH               VARCHAR,
    REQUESTED_BY           VARCHAR DEFAULT (etl_craft_actor()),
    REQUESTED_BY_KIND      VARCHAR DEFAULT (etl_craft_actor_kind())
        CONSTRAINT ck_aud_task_attempts_requested_by_kind
        CHECK (REQUESTED_BY_KIND IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    NOT_BEFORE             TIMESTAMP,
    RETRYABLE              BOOLEAN NOT NULL DEFAULT TRUE CHECK (RETRYABLE IN (TRUE, FALSE)),
    REJECT_COUNT           BIGINT,
    WATERMARK_FROM         TEXT,
    WATERMARK_TO           TEXT,
    FAILURE_CLASS          VARCHAR
        CHECK (FAILURE_CLASS IN ('TRANSIENT', 'PERMANENT', 'UNKNOWN')),
    FAILURE_SOURCE         VARCHAR,
    FAILURE_CODE           VARCHAR,
    FIRST_ERROR_SEQUENCE BIGINT,
    FIRST_ERROR_OFFSET BIGINT,
    FIRST_ERROR_LINE BIGINT,
    FIRST_ERROR_STEP VARCHAR,
    FIRST_ERROR_ERROR_CLASS VARCHAR,
    FIRST_ERROR_EXIT_CODE VARCHAR,
    FIRST_ERROR_FAILURE_CLASS VARCHAR,
    LAST_ERROR_SEQUENCE BIGINT,
    LAST_ERROR_OFFSET BIGINT,
    LAST_ERROR_LINE BIGINT,
    LAST_ERROR_STEP VARCHAR,
    LAST_ERROR_ERROR_CLASS VARCHAR,
    LAST_ERROR_EXIT_CODE VARCHAR,
    LAST_ERROR_FAILURE_CLASS VARCHAR,
    PEAK_RSS_BYTES         BIGINT,
    CPU_SECONDS            REAL,
    RETRY_ON               VARCHAR
        CHECK (RETRY_ON IN ('NONE', 'TRANSIENT', 'TRANSIENT_AND_UNKNOWN', 'ANY')),
    POOL                   VARCHAR NOT NULL DEFAULT 'default',
    SLOT_KIND              VARCHAR NOT NULL DEFAULT 'warehouse'
        CHECK (SLOT_KIND IN ('python', 'warehouse')),
    PRIORITY               INTEGER NOT NULL DEFAULT 0,
    CANCEL_REQUESTED_AT    TIMESTAMP,
    CANCEL_ACKNOWLEDGED_AT TIMESTAMP,
    -- Admission flags remain typed across queue delivery and controller restarts.
    FORCE_FLAG             VARCHAR(1) NOT NULL DEFAULT 'N' CHECK (FORCE_FLAG IN ('Y','N')),
    RERUN_FLAG             VARCHAR(1) NOT NULL DEFAULT 'N' CHECK (RERUN_FLAG IN ('Y','N')),
    RESERVED_CPU           REAL NOT NULL DEFAULT 0 CHECK (RESERVED_CPU >= 0),
    RESERVED_MEMORY_MB     BIGINT NOT NULL DEFAULT 0 CHECK (RESERVED_MEMORY_MB >= 0),
    -- Bounded history deletion and recoverable local log cleanup.
    LOG_REMOVED_AT         TIMESTAMP,
    UPDATED_AT             TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    DUPLICATE_COUNT        BIGINT,
    AGENT_INSTANCE_ID      TEXT,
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
ON AUD_TASK_ATTEMPTS (POOL, SLOT_KIND, PRIORITY DESC, QUEUED_AT)
WHERE STATUS = 'QUEUED';
CREATE INDEX ix_attempt_live_host
ON AUD_TASK_ATTEMPTS (HOST, SLOT_KIND)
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

-- Each dependency judged at admission, with the selected upstream revision and reason.
CREATE TABLE AUD_GATE_DECISIONS (
    DECISION_ID              INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_RUN_ID          BIGINT NOT NULL REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    ATTEMPT_ID               BIGINT REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    PIPELINE_DEPENDENCY_ID   BIGINT REFERENCES CFG_PIPELINE_DEPENDENCY(PIPELINE_DEPENDENCY_ID),
    TASK_DEPENDENCY_ID       BIGINT REFERENCES CFG_TASK_DEPENDENCY(TASK_DEPENDENCY_ID),
    TASK_ID                  BIGINT REFERENCES CFG_TASKS(TASK_ID),
    CONDITION_TEXT           TEXT,
    CONDITION_VALUES         TEXT,
    SELECTED_PIPELINE_RUN_ID BIGINT REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    SELECTED_TASK_RUN_ID     BIGINT REFERENCES AUD_TASK_RUN_LOG(TASK_RUN_ID),
    SELECTED_REVISION        INT,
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

CREATE INDEX ix_gate_decisions_run ON AUD_GATE_DECISIONS (PIPELINE_RUN_ID, DECISION_ID);
CREATE INDEX ix_gate_attempt_retention ON AUD_GATE_DECISIONS (ATTEMPT_ID);
CREATE INDEX ix_gate_selected_task_retention ON AUD_GATE_DECISIONS (SELECTED_TASK_RUN_ID);
CREATE INDEX ix_gate_selected_run_retention ON AUD_GATE_DECISIONS (SELECTED_PIPELINE_RUN_ID);

-- An immutable record of a command request; run and attempt outcomes live in their own logs.
CREATE TABLE AUD_ACTIONS (
    ACTION_ID       INTEGER PRIMARY KEY AUTOINCREMENT,
    STARTED_AT      TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    ENDED_AT        TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    ACTOR           VARCHAR NOT NULL,
    ACTOR_KIND      VARCHAR NOT NULL,
    HOST            VARCHAR NOT NULL,
    COMMAND         VARCHAR NOT NULL,
    ARGUMENTS       TEXT NOT NULL,
    PIPELINE_ID     BIGINT REFERENCES CFG_PIPELINES(PIPELINE_ID),
    PIPELINE_RUN_ID BIGINT REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    TASK_ID         BIGINT REFERENCES CFG_TASKS(TASK_ID),
    OUTCOME         VARCHAR NOT NULL,
    EXIT_CODE       INT,
    PROJECT_ID      BIGINT REFERENCES CFG_PROJECTS(PROJECT_ID),
    CONSTRAINT ck_actions_actor_kind
        CHECK (ACTOR_KIND IN ('USER',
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
ON AUD_ACTIONS (ACTOR, ACTION_ID DESC)
WHERE COMMAND='login' AND OUTCOME='SUCCESS';

-- Every version of a CFG_PIPELINES row, valid from VALID_FROM until VALID_TO (the far future while
-- it
-- is the current one, CURRENT_FLAG 'Y'): its values after each insert and update, and its
-- values when deleted, with who changed it and the project migration that did.
CREATE TABLE AUD_CFG_PIPELINES_HISTORY (
    CHANGE_ID              BIGINT PRIMARY KEY,
    VALID_FROM             TIMESTAMP NOT NULL,
    VALID_TO               TIMESTAMP NOT NULL,
    CURRENT_FLAG           VARCHAR(1) NOT NULL,
    OPERATION              VARCHAR NOT NULL,
    ACTOR                  VARCHAR NOT NULL,
    ACTOR_KIND             VARCHAR NOT NULL,
    MIGRATION              VARCHAR,
    PIPELINE_ID            BIGINT,
    PIPELINE_CODE          VARCHAR,
    PIPELINE_NAME          VARCHAR,
    DESCRIPTION            VARCHAR,
    RUN_SCHEDULE           VARCHAR,
    SLA_IN_HOURS           NUMERIC,
    REFRESH_TYPE           VARCHAR,
    ACTIVE_FLAG            VARCHAR,
    PIPELINE_PARAMETERS    TEXT,
    CREATED_BY             VARCHAR,
    CREATE_DATE            TIMESTAMP,
    UPDATED_BY             VARCHAR,
    UPDATED_DATE           TIMESTAMP,
    SCHEDULE_TIMEZONE      VARCHAR,
    CATCHUP                VARCHAR(1),
    MAX_CATCHUP_RUNS       INT,
    OVERLAP_POLICY         VARCHAR,
    SCHEDULE_START_DATE    DATE,
    MAX_PARALLEL_TASKS     BIGINT,
    PRIORITY               BIGINT,
    PROJECT_ID             BIGINT DEFAULT 1,
    UPDATED_AT             TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    BLOCK_ON_REPARSE_ERROR VARCHAR(1) DEFAULT 'N',
    START_CONDITION        TEXT,
    CONSUME_REPAIRS        VARCHAR(1),
    CALENDAR_ID            BIGINT,
    NON_BUSINESS_DAY       VARCHAR(17),
    STEWARDABLE_FLAG       VARCHAR(1) DEFAULT 'N',
    AUTO_RESTART_CONDITION VARCHAR DEFAULT 'SCHEDULE',
    COMMIT_POSITIONS       VARCHAR(4),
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
WHERE substr(ACTOR, 1, 4)='sql:';
CREATE INDEX ix_pipeline_rename_history
ON AUD_CFG_PIPELINES_HISTORY (PROJECT_ID, PIPELINE_ID, CHANGE_ID)
WHERE MIGRATION='rename';

-- Every version of a CFG_PIPELINE_DEPENDENCY row, valid from VALID_FROM until VALID_TO (the far
-- future while it
-- is the current one, CURRENT_FLAG 'Y'): its values after each insert and update, and its
-- values when deleted, with who changed it and the project migration that did.
CREATE TABLE AUD_CFG_PIPELINE_DEPENDENCY_HISTORY (
    CHANGE_ID              BIGINT PRIMARY KEY,
    VALID_FROM             TIMESTAMP NOT NULL,
    VALID_TO               TIMESTAMP NOT NULL,
    CURRENT_FLAG           VARCHAR(1) NOT NULL,
    OPERATION              VARCHAR NOT NULL,
    ACTOR                  VARCHAR NOT NULL,
    ACTOR_KIND             VARCHAR NOT NULL,
    MIGRATION              VARCHAR,
    PIPELINE_DEPENDENCY_ID BIGINT,
    PIPELINE_ID            BIGINT,
    DEPENDS_ON_PIPELINE_ID BIGINT,
    ACTIVE_FLAG            VARCHAR,
    CREATED_BY             VARCHAR,
    CREATE_DATE            TIMESTAMP,
    UPDATED_BY             VARCHAR,
    UPDATED_DATE           TIMESTAMP,
    UPDATED_AT             TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CONSTRAINT ck_aud_cfg_pipeline_dependency_history_operation
        CHECK (OPERATION IN ('INSERT', 'UPDATE', 'DELETE')),
    CONSTRAINT ck_aud_cfg_pipeline_dependency_history_current CHECK (CURRENT_FLAG IN ('Y','N'))
);

CREATE INDEX ix_aud_cfg_pipeline_dependency_history_row
ON AUD_CFG_PIPELINE_DEPENDENCY_HISTORY (PIPELINE_DEPENDENCY_ID, CHANGE_ID);
CREATE INDEX ix_aud_cfg_pipeline_dependency_history_current
ON AUD_CFG_PIPELINE_DEPENDENCY_HISTORY (PIPELINE_DEPENDENCY_ID)
WHERE CURRENT_FLAG = 'Y';

-- Every version of a CFG_TASKS row, valid from VALID_FROM until VALID_TO (the far future while it
-- is the current one, CURRENT_FLAG 'Y'): its values after each insert and update, and its
-- values when deleted, with who changed it and the project migration that did.
CREATE TABLE AUD_CFG_TASKS_HISTORY (
    CHANGE_ID           BIGINT PRIMARY KEY,
    VALID_FROM          TIMESTAMP NOT NULL,
    VALID_TO            TIMESTAMP NOT NULL,
    CURRENT_FLAG        VARCHAR(1) NOT NULL,
    OPERATION           VARCHAR NOT NULL,
    ACTOR               VARCHAR NOT NULL,
    ACTOR_KIND          VARCHAR NOT NULL,
    MIGRATION           VARCHAR,
    TASK_ID             BIGINT,
    TASK_CODE           VARCHAR,
    TASK_TYPE           VARCHAR,
    PIPELINE_ID         BIGINT,
    HANDLER             VARCHAR,
    RUN_CONDITION       VARCHAR,
    ACTIVE_FLAG         VARCHAR,
    CREATED_BY          VARCHAR,
    CREATE_DATE         TIMESTAMP,
    UPDATED_BY          VARCHAR,
    UPDATED_DATE        TIMESTAMP,
    TARGET_TABLE_ID     BIGINT,
    TARGET_ACTIVE_FLAG  VARCHAR(1),
    UPDATED_AT          TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CONSTRAINT ck_aud_cfg_tasks_history_operation CHECK (OPERATION IN ('INSERT','UPDATE','DELETE')),
    CONSTRAINT ck_aud_cfg_tasks_history_current CHECK (CURRENT_FLAG IN ('Y','N'))
);

CREATE INDEX ix_aud_cfg_tasks_history_row ON AUD_CFG_TASKS_HISTORY (TASK_ID, CHANGE_ID);
CREATE INDEX ix_aud_cfg_tasks_history_current
ON AUD_CFG_TASKS_HISTORY (TASK_ID)
WHERE CURRENT_FLAG = 'Y';
CREATE INDEX ix_sql_edits_tasks
ON AUD_CFG_TASKS_HISTORY(PIPELINE_ID)
WHERE substr(ACTOR, 1, 4)='sql:';
CREATE INDEX ix_task_rename_history
ON AUD_CFG_TASKS_HISTORY (PIPELINE_ID, TASK_ID, CHANGE_ID)
WHERE MIGRATION='rename';

-- Every version of a CFG_TASK_DEPENDENCY row, valid from VALID_FROM until VALID_TO (the far future
-- while it
-- is the current one, CURRENT_FLAG 'Y'): its values after each insert and update, and its
-- values when deleted, with who changed it and the project migration that did.
CREATE TABLE AUD_CFG_TASK_DEPENDENCY_HISTORY (
    CHANGE_ID              BIGINT PRIMARY KEY,
    VALID_FROM             TIMESTAMP NOT NULL,
    VALID_TO               TIMESTAMP NOT NULL,
    CURRENT_FLAG           VARCHAR(1) NOT NULL,
    OPERATION              VARCHAR NOT NULL,
    ACTOR                  VARCHAR NOT NULL,
    ACTOR_KIND             VARCHAR NOT NULL,
    MIGRATION              VARCHAR,
    TASK_DEPENDENCY_ID     BIGINT,
    PIPELINE_ID            BIGINT,
    TASK_ID                BIGINT,
    DEPENDS_ON_PIPELINE_ID BIGINT,
    DEPENDS_ON_TASK_ID     BIGINT,
    ACTIVE_FLAG            VARCHAR,
    CREATED_BY             VARCHAR,
    CREATE_DATE            TIMESTAMP,
    UPDATED_BY             VARCHAR,
    UPDATED_DATE           TIMESTAMP,
    UPDATED_AT             TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CONSTRAINT ck_aud_cfg_task_dependency_history_operation
        CHECK (OPERATION IN ('INSERT', 'UPDATE', 'DELETE')),
    CONSTRAINT ck_aud_cfg_task_dependency_history_current CHECK (CURRENT_FLAG IN ('Y','N'))
);

CREATE INDEX ix_aud_cfg_task_dependency_history_row
ON AUD_CFG_TASK_DEPENDENCY_HISTORY (TASK_DEPENDENCY_ID, CHANGE_ID);
CREATE INDEX ix_aud_cfg_task_dependency_history_current
ON AUD_CFG_TASK_DEPENDENCY_HISTORY (TASK_DEPENDENCY_ID)
WHERE CURRENT_FLAG = 'Y';
CREATE INDEX ix_sql_edits_task_dependency
ON AUD_CFG_TASK_DEPENDENCY_HISTORY(PIPELINE_ID)
WHERE substr(ACTOR, 1, 4)='sql:';

-- Every version of a CFG_TASK_PARAMETERS row, valid from VALID_FROM until VALID_TO (the far future
-- while it
-- is the current one, CURRENT_FLAG 'Y'): its values after each insert and update, and its
-- values when deleted, with who changed it and the project migration that did.
CREATE TABLE AUD_CFG_TASK_PARAMETERS_HISTORY (
    CHANGE_ID         BIGINT PRIMARY KEY,
    VALID_FROM        TIMESTAMP NOT NULL,
    VALID_TO          TIMESTAMP NOT NULL,
    CURRENT_FLAG      VARCHAR(1) NOT NULL,
    OPERATION         VARCHAR NOT NULL,
    ACTOR             VARCHAR NOT NULL,
    ACTOR_KIND        VARCHAR NOT NULL,
    MIGRATION         VARCHAR,
    TASK_PARAMETER_ID BIGINT,
    TASK_ID           BIGINT,
    PARAMETER_NAME    VARCHAR,
    PARAMETER_VALUE   VARCHAR,
    ACTIVE_FLAG       VARCHAR,
    CREATED_BY        VARCHAR,
    CREATE_DATE       TIMESTAMP,
    UPDATED_BY        VARCHAR,
    UPDATED_DATE      TIMESTAMP,
    UPDATED_AT        TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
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
WHERE substr(ACTOR, 1, 4)='sql:';

-- Every version of a CFG_BUSINESS_RULES row, valid from VALID_FROM until VALID_TO (the far future
-- while it
-- is the current one, CURRENT_FLAG 'Y'): its values after each insert and update, and its
-- values when deleted, with who changed it and the project migration that did.
CREATE TABLE AUD_CFG_BUSINESS_RULES_HISTORY (
    CHANGE_ID                BIGINT PRIMARY KEY,
    VALID_FROM               TIMESTAMP NOT NULL,
    VALID_TO                 TIMESTAMP NOT NULL,
    CURRENT_FLAG             VARCHAR(1) NOT NULL,
    OPERATION                VARCHAR NOT NULL,
    ACTOR                    VARCHAR NOT NULL,
    ACTOR_KIND               VARCHAR NOT NULL,
    MIGRATION                VARCHAR,
    BUSINESS_RULE_ID         BIGINT,
    BUSINESS_RULE_NAME       VARCHAR,
    PIPELINE_ID              BIGINT,
    TASK_ID                  BIGINT,
    BUSINESS_RULE_SQL        VARCHAR,
    BUSINESS_RULE_TYPE       VARCHAR,
    BUSINESS_RULE_KEY_COLUMN VARCHAR,
    TARGET_TABLE             VARCHAR,
    SEQUENCE_NUMBER          BIGINT,
    ACTIVE_FLAG              VARCHAR,
    CREATED_BY               VARCHAR,
    CREATE_DATE              TIMESTAMP,
    UPDATED_BY               VARCHAR,
    UPDATED_DATE             TIMESTAMP,
    TARGET_TABLE_ID          BIGINT,
    UPDATED_AT               TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    BUSINESS_RULE_LEVEL      VARCHAR(8) DEFAULT 'ROW',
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
WHERE substr(ACTOR, 1, 4)='sql:';

-- Highest reserved computed ROW_ID for a warehouse target.
-- The canonical hash version published after a target warehouse update commits.
CREATE TABLE AUD_TARGET_HASH_VERSION (
    HASH_VERSION        INTEGER NOT NULL CHECK (HASH_VERSION IN (1,2)),
    RECOMPUTED_AT       TIMESTAMP NOT NULL,
    TARGET_CATALOG_NAME VARCHAR NOT NULL,
    TARGET_SCHEMA_NAME  VARCHAR NOT NULL,
    TARGET_TABLE_NAME   VARCHAR NOT NULL,
    PROJECT_ID          BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    UPDATED_AT          TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    PRIMARY KEY (PROJECT_ID,TARGET_CATALOG_NAME,TARGET_SCHEMA_NAME,TARGET_TABLE_NAME)
);

-- The statement that made each CREATE_VIEW target, published after the warehouse committed it.
CREATE TABLE AUD_TARGET_VIEW_STATEMENT (
    STATEMENT_SHA256    VARCHAR(64) NOT NULL,
    RECORDED_AT         TIMESTAMP NOT NULL,
    TARGET_CATALOG_NAME VARCHAR NOT NULL,
    TARGET_SCHEMA_NAME  VARCHAR NOT NULL,
    TARGET_TABLE_NAME   VARCHAR NOT NULL,
    PROJECT_ID          BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    UPDATED_AT          TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    PRIMARY KEY (PROJECT_ID,TARGET_CATALOG_NAME,TARGET_SCHEMA_NAME,TARGET_TABLE_NAME)
);

-- Controller process history; the session lock is the source of leadership.
CREATE TABLE AUD_CONTROLLERS (
    CONTROLLER_ID         INTEGER PRIMARY KEY AUTOINCREMENT,
    HOST                  VARCHAR NOT NULL,
    PID                   INTEGER NOT NULL CHECK (PID > 0),
    VERSION               VARCHAR NOT NULL,
    STARTED_AT            TIMESTAMP NOT NULL,
    HEARTBEAT_AT          TIMESTAMP NOT NULL,
    STOPPED_AT            TIMESTAMP,
    STARTED_BY            VARCHAR NOT NULL,
    STARTED_BY_KIND       VARCHAR NOT NULL,
    STOPPED_BY            VARCHAR,
    STOPPED_BY_KIND       VARCHAR,
    UPDATED_AT            TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    ALLOWED_AUTO_RESTARTS VARCHAR NOT NULL DEFAULT 'SCHEDULE|ALWAYS'
);

CREATE INDEX ix_controller_unclosed ON AUD_CONTROLLERS (CONTROLLER_ID) WHERE STOPPED_AT IS NULL;

-- Durable gate polling budget; TASK_ID is NULL for pipeline admission and NEXT_CHECK_AT is NULL
-- when settled.
CREATE TABLE AUD_GATE_WAITS (
    PIPELINE_RUN_ID    BIGINT NOT NULL REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    TASK_ID            BIGINT REFERENCES CFG_TASKS(TASK_ID),
    FIRST_CHECK_AT     TIMESTAMP NOT NULL,
    NEXT_CHECK_AT      TIMESTAMP,
    LOOKS              INT NOT NULL,
    WAIT_UNTIL         TIMESTAMP,
    WAIT_KIND          VARCHAR NOT NULL DEFAULT 'DEPENDENCY'
        CHECK (WAIT_KIND IN ('DEPENDENCY', 'EVENT', 'PIPELINE_RUN')),
    EVENT_OBSERVATIONS TEXT,
    UPDATED_AT         TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CONSTRAINT ck_gate_wait_deadline
        CHECK (WAIT_KIND IN ('EVENT', 'PIPELINE_RUN') OR WAIT_UNTIL IS NOT NULL),
    CONSTRAINT ck_gate_wait_task CHECK (TASK_ID IS NULL OR TASK_ID > 0),
    CONSTRAINT ck_gate_wait_looks CHECK (LOOKS >= 0 AND (WAIT_KIND <> 'DEPENDENCY' OR LOOKS <= 30))
);

CREATE UNIQUE INDEX ux_gate_wait
ON AUD_GATE_WAITS (PIPELINE_RUN_ID, COALESCE(TASK_ID, 0), WAIT_KIND);
CREATE INDEX ix_trigger_wait_active
ON AUD_GATE_WAITS (PIPELINE_RUN_ID, TASK_ID)
WHERE WAIT_KIND='PIPELINE_RUN' AND NEXT_CHECK_AT IS NOT NULL;
CREATE INDEX ix_metrics_gates ON AUD_GATE_WAITS (PIPELINE_RUN_ID) WHERE NEXT_CHECK_AT IS NOT NULL;
CREATE INDEX ix_alert_gate_waits
ON AUD_GATE_WAITS(PIPELINE_RUN_ID, FIRST_CHECK_AT)
WHERE NEXT_CHECK_AT IS NOT NULL;

-- Deployment identities, current roles and user credentials; accounts are retired rather than
-- deleted.
CREATE TABLE CFG_ACCOUNTS (
    ACCOUNT_ID           INTEGER PRIMARY KEY AUTOINCREMENT,
    ACCOUNT_NAME         VARCHAR(128) NOT NULL UNIQUE
        CHECK (length(trim(ACCOUNT_NAME)) BETWEEN 1 AND 128),
    ACCOUNT_KIND         VARCHAR(16) NOT NULL CHECK (ACCOUNT_KIND IN ('USER','SERVICE')),
    ROLE                 VARCHAR(16) NOT NULL
        CHECK (ROLE IN ('viewer', 'operator', 'developer', 'admin')),
    EMAIL                VARCHAR(320),
    PASSWORD_HASH        TEXT,
    OIDC_SUBJECT         TEXT UNIQUE,
    ACTIVE_FLAG          VARCHAR(1) NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY           VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE          TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY           VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE         TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    FAILED_SIGNINS       BIGINT NOT NULL DEFAULT 0 CHECK (FAILED_SIGNINS>=0),
    LOCKED_DATE          TIMESTAMP,
    MUST_CHANGE_PASSWORD VARCHAR(1) NOT NULL DEFAULT 'N' CHECK (MUST_CHANGE_PASSWORD IN ('Y','N')),
    UI_SETTINGS          TEXT NOT NULL DEFAULT '{}'
        CHECK (json_valid(UI_SETTINGS) AND json_type(UI_SETTINGS)='object'),
    FIRST_NAME           VARCHAR(128),
    LAST_NAME            VARCHAR(128),
    CHECK (ACCOUNT_KIND = 'USER' OR PASSWORD_HASH IS NULL)
);

-- Opaque API credentials owned by accounts; only credential hashes are retained.
CREATE TABLE CFG_API_TOKENS (
    TOKEN_ID         INTEGER PRIMARY KEY AUTOINCREMENT,
    NAME             VARCHAR(128) NOT NULL,
    TOKEN_SHA256     VARCHAR(64) NOT NULL UNIQUE,
    PROJECT_ID       BIGINT,
    CREATED_BY       VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE      TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    EXPIRES_AT       TIMESTAMP,
    REVOKED_AT       TIMESTAMP,
    ACTIVE_FLAG      VARCHAR(1) NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    UPDATED_BY       VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE     TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    ACCOUNT_ID       BIGINT NOT NULL REFERENCES CFG_ACCOUNTS(ACCOUNT_ID),
    TOKEN_KIND       VARCHAR(8) NOT NULL DEFAULT 'SERVICE'
        CONSTRAINT ck_api_token_kind
        CHECK (TOKEN_KIND IN ('SERVICE', 'ACCESS', 'REFRESH', 'AGENT', 'ATTEMPT')),
    REFRESH_TOKEN_ID BIGINT
        REFERENCES CFG_API_TOKENS(TOKEN_ID)
        CONSTRAINT ck_api_token_refresh
        CHECK (REFRESH_TOKEN_ID IS NULL OR TOKEN_KIND='ACCESS'),
    SSO_GROUP_IDS    TEXT NOT NULL DEFAULT '[]',
    POOL             VARCHAR(128) REFERENCES CFG_POOLS(POOL_NAME),
    ATTEMPT_ID       BIGINT REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID) ON DELETE CASCADE,
    LAST_USED_AT     TIMESTAMP,
    CONSTRAINT ck_api_token_attempt CHECK ((TOKEN_KIND='ATTEMPT') = (ATTEMPT_ID IS NOT NULL)),
    CONSTRAINT ck_api_token_pool CHECK (POOL IS NULL OR TOKEN_KIND='AGENT')
);

-- Immutable triggering evidence for one successful event task run.
CREATE TABLE AUD_TASK_EVENTS (
    TASK_RUN_ID BIGINT PRIMARY KEY REFERENCES AUD_TASK_RUN_LOG(TASK_RUN_ID),
    EVIDENCE    TEXT NOT NULL
);

-- Canonical paths already consumed by an event task, preventing repeat delivery.
CREATE TABLE AUD_EVENT_FILES (
    TASK_ID     BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    FILE_PATH   TEXT NOT NULL,
    TASK_RUN_ID BIGINT NOT NULL REFERENCES AUD_TASK_EVENTS(TASK_RUN_ID),
    CONSTRAINT pk_event_files PRIMARY KEY (TASK_ID, FILE_PATH)
);

-- Each validation decision on a file an event wait admitted, with the digest it was read at.
CREATE TABLE AUD_EVENT_FILE_DECISIONS (
    DECISION_ID            INTEGER PRIMARY KEY AUTOINCREMENT,
    TASK_ID                BIGINT NOT NULL,
    FILE_PATH              TEXT NOT NULL,
    VALIDATION_TASK_RUN_ID BIGINT NOT NULL REFERENCES AUD_TASK_RUN_LOG(TASK_RUN_ID),
    SHA256                 VARCHAR(64) NOT NULL,
    SIZE_BYTES             BIGINT NOT NULL,
    STATUS                 VARCHAR(8) NOT NULL CHECK (STATUS IN ('ACCEPTED','REFUSED')),
    REASON                 TEXT,
    DECIDED_AT             TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT fk_event_file_decision_file
        FOREIGN KEY (TASK_ID, FILE_PATH)
        REFERENCES AUD_EVENT_FILES(TASK_ID, FILE_PATH),
    CONSTRAINT ck_event_file_decision_reason CHECK ((STATUS = 'REFUSED') = (REASON IS NOT NULL))
);

CREATE INDEX ix_event_file_decisions_file
ON AUD_EVENT_FILE_DECISIONS (TASK_ID, FILE_PATH, DECISION_ID);
CREATE INDEX ix_event_file_decisions_run ON AUD_EVENT_FILE_DECISIONS (VALIDATION_TASK_RUN_ID);

-- Declared columns of project object contracts, with stable identities across retirement.
CREATE TABLE CFG_COLUMNS (
    COLUMN_ID       INTEGER PRIMARY KEY AUTOINCREMENT,
    TABLE_ID        BIGINT NOT NULL REFERENCES CFG_TABLES(TABLE_ID),
    COLUMN_NAME     VARCHAR NOT NULL,
    DATA_TYPE       VARCHAR NOT NULL,
    COLUMN_POSITION INTEGER NOT NULL,
    IS_NULLABLE     VARCHAR,
    DOCUMENTATION   VARCHAR,
    ACTIVE_FLAG     VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY      VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE     TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY      VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE    TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    CONSTRAINT ck_columns_active CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_columns_name CHECK (length(COLUMN_NAME) > 0),
    CONSTRAINT ck_columns_type CHECK (length(DATA_TYPE) > 0),
    CONSTRAINT ck_columns_position
        CHECK (COLUMN_POSITION > 0 AND typeof(COLUMN_POSITION) = 'integer'),
    CONSTRAINT ck_columns_nullable CHECK (IS_NULLABLE IS NULL OR IS_NULLABLE IN ('Y','N'))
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
    CURRENT_FLAG            VARCHAR(1) NOT NULL,
    OPERATION               VARCHAR NOT NULL,
    ACTOR                   VARCHAR NOT NULL,
    ACTOR_KIND              VARCHAR NOT NULL,
    MIGRATION               VARCHAR,
    TABLE_ID                BIGINT,
    CATALOG_NAME            VARCHAR,
    SCHEMA_NAME             VARCHAR,
    TABLE_NAME              VARCHAR,
    OBJECT_KIND             VARCHAR,
    ACTIVE_FLAG             VARCHAR,
    CREATED_BY              VARCHAR,
    CREATE_DATE             TIMESTAMP,
    UPDATED_BY              VARCHAR,
    UPDATED_DATE            TIMESTAMP,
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
    UPDATED_AT              TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_sql_edits_tables
ON AUD_CFG_TABLES_HISTORY(PROJECT_ID)
WHERE substr(ACTOR, 1, 4)='sql:';

-- Immutable versions of the CFG_COLUMNS contract.
CREATE TABLE AUD_CFG_COLUMNS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMP NOT NULL,
    VALID_TO        TIMESTAMP NOT NULL,
    CURRENT_FLAG    VARCHAR(1) NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    ACTOR           VARCHAR NOT NULL,
    ACTOR_KIND      VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    COLUMN_ID       BIGINT,
    TABLE_ID        BIGINT,
    COLUMN_NAME     VARCHAR,
    DATA_TYPE       VARCHAR,
    COLUMN_POSITION BIGINT,
    IS_NULLABLE     VARCHAR,
    DOCUMENTATION   VARCHAR,
    ACTIVE_FLAG     VARCHAR,
    CREATED_BY      VARCHAR,
    CREATE_DATE     TIMESTAMP,
    UPDATED_BY      VARCHAR,
    UPDATED_DATE    TIMESTAMP,
    UPDATED_AT      TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_sql_edits_columns
ON AUD_CFG_COLUMNS_HISTORY(TABLE_ID)
WHERE substr(ACTOR, 1, 4)='sql:';

-- Account history excludes password hashes.
CREATE TABLE AUD_CFG_ACCOUNTS_HISTORY (
    CHANGE_ID    BIGINT PRIMARY KEY,
    VALID_FROM   TIMESTAMP NOT NULL,
    VALID_TO     TIMESTAMP NOT NULL,
    CURRENT_FLAG VARCHAR(1) NOT NULL,
    OPERATION    VARCHAR NOT NULL,
    ACTOR        VARCHAR NOT NULL,
    ACTOR_KIND   VARCHAR NOT NULL,
    MIGRATION    VARCHAR,
    ACCOUNT_ID   BIGINT,
    ACCOUNT_NAME VARCHAR(128),
    ACCOUNT_KIND VARCHAR(16),
    ROLE         VARCHAR(16),
    EMAIL        VARCHAR(320),
    OIDC_SUBJECT TEXT,
    ACTIVE_FLAG  VARCHAR(1),
    CREATED_BY   VARCHAR(128),
    CREATE_DATE  TIMESTAMP,
    UPDATED_BY   VARCHAR(128),
    UPDATED_DATE TIMESTAMP,
    UPDATED_AT   TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- Durable scoped requests and append-only observations of agent/query endings.
CREATE TABLE AUD_ATTEMPT_ACKNOWLEDGEMENTS (
    ATTEMPT_ID      BIGINT NOT NULL REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    KIND            VARCHAR(8) NOT NULL CHECK (KIND IN ('PROCESS','QUERIES')),
    OBSERVED_AT     TIMESTAMP NOT NULL,
    EVIDENCE_KIND   TEXT CHECK (EVIDENCE_KIND IN ('VERIFIED','ATTESTED')),
    ACTOR           TEXT,
    REASON          TEXT,
    VERIFIED_CHECKS TEXT,
    CONSTRAINT pk_attempt_acknowledgements PRIMARY KEY (ATTEMPT_ID, KIND)
);

-- Scoped operator requests retain their identity, progress and physical completion evidence.
CREATE TABLE AUD_CONTROL_REQUESTS (
    CONTROL_ID        INTEGER PRIMARY KEY AUTOINCREMENT,
    REQUEST_KEY       VARCHAR(128) NOT NULL UNIQUE,
    PIPELINE_RUN_ID   BIGINT NOT NULL REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    TASK_ID           BIGINT REFERENCES CFG_TASKS(TASK_ID),
    ACTION            VARCHAR(16) NOT NULL
        CONSTRAINT ck_control_action
        CHECK (ACTION IN ('STOP', 'ABORT', 'RECOVER', 'RESTART', 'RUN_PAUSED')),
    STATUS            VARCHAR(16) NOT NULL
        CHECK (STATUS IN ('REQUESTED', 'ACKNOWLEDGED', 'COMPLETED')),
    ATTEMPT_IDS       TEXT NOT NULL,
    REQUESTED_BY      VARCHAR(128) NOT NULL,
    REQUESTED_BY_KIND VARCHAR(8) NOT NULL CHECK (REQUESTED_BY_KIND IN ('USER','SERVICE','SYSTEM')),
    REASON            TEXT NOT NULL,
    REQUESTED_AT      TIMESTAMP NOT NULL,
    ACKNOWLEDGED_AT   TIMESTAMP,
    COMPLETED_AT      TIMESTAMP,
    MESSAGE           TEXT NOT NULL,
    UPDATED_AT        TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_control_scope ON AUD_CONTROL_REQUESTS (PIPELINE_RUN_ID,TASK_ID,CONTROL_ID);
CREATE INDEX ix_control_pending
ON AUD_CONTROL_REQUESTS (PIPELINE_RUN_ID)
WHERE STATUS <> 'COMPLETED';

-- Administrator-managed permission group identities; inactive names stay reserved.
CREATE TABLE CFG_GROUPS (
    GROUP_ID     INTEGER PRIMARY KEY AUTOINCREMENT,
    GROUP_NAME   VARCHAR(128) NOT NULL UNIQUE CHECK (length(trim(GROUP_NAME)) BETWEEN 1 AND 128),
    DESCRIPTION  TEXT,
    ACTIVE_FLAG  VARCHAR(1) NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY   VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY   VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Explicit account memberships; ACTIVE_FLAG retires a membership without deleting it.
CREATE TABLE CFG_GROUP_MEMBERS (
    GROUP_MEMBER_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    GROUP_ID        BIGINT NOT NULL REFERENCES CFG_GROUPS(GROUP_ID),
    ACCOUNT_ID      BIGINT NOT NULL REFERENCES CFG_ACCOUNTS(ACCOUNT_ID),
    ACTIVE_FLAG     VARCHAR(1) NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY      VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY      VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ux_group_member_identity UNIQUE (GROUP_ID, ACCOUNT_ID)
);

-- Typed, actor-attributed versions of permission group identities.
CREATE TABLE AUD_CFG_GROUPS_HISTORY (
    CHANGE_ID    BIGINT PRIMARY KEY,
    VALID_FROM   TIMESTAMP NOT NULL,
    VALID_TO     TIMESTAMP NOT NULL,
    CURRENT_FLAG VARCHAR(1) NOT NULL,
    OPERATION    VARCHAR NOT NULL,
    ACTOR        VARCHAR NOT NULL,
    ACTOR_KIND   VARCHAR NOT NULL,
    MIGRATION    VARCHAR,
    GROUP_ID     BIGINT,
    GROUP_NAME   VARCHAR(128),
    DESCRIPTION  TEXT,
    ACTIVE_FLAG  VARCHAR(1),
    CREATED_BY   VARCHAR(128),
    CREATE_DATE  TIMESTAMP,
    UPDATED_BY   VARCHAR(128),
    UPDATED_DATE TIMESTAMP,
    UPDATED_AT   TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- Typed, actor-attributed versions of explicit group memberships.
CREATE TABLE AUD_CFG_GROUP_MEMBERS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMP NOT NULL,
    VALID_TO        TIMESTAMP NOT NULL,
    CURRENT_FLAG    VARCHAR(1) NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    ACTOR           VARCHAR NOT NULL,
    ACTOR_KIND      VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    GROUP_MEMBER_ID BIGINT,
    GROUP_ID        BIGINT,
    ACCOUNT_ID      BIGINT,
    ACTIVE_FLAG     VARCHAR(1),
    CREATED_BY      VARCHAR(128),
    CREATE_DATE     TIMESTAMP,
    UPDATED_BY      VARCHAR(128),
    UPDATED_DATE    TIMESTAMP,
    UPDATED_AT      TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- Durable ownership of resources shared by task attempts and standalone actions.
CREATE TABLE AUD_RESOURCE_LOCKS (
    LOCK_KEY         BIGINT PRIMARY KEY,
    RESOURCE_NAME    VARCHAR NOT NULL,
    HOLDER_ID        VARCHAR NOT NULL,
    ATTEMPT_ID       BIGINT REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    OWNER_ID         VARCHAR NOT NULL,
    ACTOR            VARCHAR NOT NULL,
    ACTOR_KIND       VARCHAR NOT NULL,
    ACQUIRED_AT      TIMESTAMP NOT NULL,
    LEASE_EXPIRES_AT TIMESTAMP NOT NULL,
    UPDATED_AT       TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_resource_locks_attempt
ON AUD_RESOURCE_LOCKS (ATTEMPT_ID)
WHERE ATTEMPT_ID IS NOT NULL;

-- Registry identities are derived from agent tokens, never supplied by a request.
CREATE TABLE AUD_AGENTS (
    AGENT_ID           BIGINT PRIMARY KEY REFERENCES CFG_API_TOKENS(TOKEN_ID),
    POOL               VARCHAR NOT NULL,
    HOST               VARCHAR NOT NULL,
    VERSION            VARCHAR NOT NULL,
    PYTHON_SLOTS       INTEGER NOT NULL CHECK (PYTHON_SLOTS >= 0),
    WAREHOUSE_SLOTS    INTEGER NOT NULL CHECK (WAREHOUSE_SLOTS >= 0),
    STARTED_AT         TIMESTAMP NOT NULL,
    HEARTBEAT_AT       TIMESTAMP NOT NULL,
    STATUS             VARCHAR NOT NULL CHECK (STATUS IN ('ACTIVE','DRAINING','GONE')),
    RESOURCE_REPORT    TEXT NOT NULL,
    CPU_CAPACITY       REAL NOT NULL DEFAULT 0 CHECK (CPU_CAPACITY >= 0),
    MEMORY_CAPACITY_MB BIGINT NOT NULL DEFAULT 0 CHECK (MEMORY_CAPACITY_MB >= 0),
    CAPACITY_SOURCE    VARCHAR NOT NULL DEFAULT 'MEASURED'
        CHECK (CAPACITY_SOURCE IN ('MEASURED', 'DECLARED')),
    UPDATED_AT         TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    INSTANCE_ID        TEXT
);

CREATE INDEX ix_agents_placement
ON AUD_AGENTS (POOL, STATUS, MEMORY_CAPACITY_MB DESC, CPU_CAPACITY DESC, HEARTBEAT_AT);
CREATE INDEX ix_agents_status ON AUD_AGENTS (STATUS,AGENT_ID);
CREATE INDEX ix_agent_owner_identity ON AUD_AGENTS ((CAST(AGENT_ID AS varchar)));

-- Operator commands to one agent (drain, resume, stop), each acknowledged by that agent.
CREATE TABLE AUD_AGENT_COMMANDS (
    COMMAND_ID      INTEGER PRIMARY KEY,
    AGENT_ID        BIGINT NOT NULL REFERENCES AUD_AGENTS(AGENT_ID),
    COMMAND         VARCHAR NOT NULL CHECK (COMMAND IN ('DRAIN','RESUME','STOP')),
    ACTOR           VARCHAR NOT NULL,
    ACTOR_KIND      VARCHAR NOT NULL,
    REQUESTED_AT    TIMESTAMP NOT NULL,
    ACKNOWLEDGED_AT TIMESTAMP,
    UPDATED_AT      TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_agent_commands_pending
ON AUD_AGENT_COMMANDS (AGENT_ID, COMMAND_ID)
WHERE ACKNOWLEDGED_AT IS NULL;

-- Shared live logs are readable from every API copy before external log storage is configured.
CREATE TABLE AUD_ATTEMPT_LOG_CHUNKS (
    ATTEMPT_ID      BIGINT NOT NULL REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    SEQUENCE_NUMBER INTEGER NOT NULL CHECK (SEQUENCE_NUMBER >= 0),
    CONTENT_SHA256  VARCHAR(64) NOT NULL,
    CONTENT         TEXT NOT NULL CHECK (length(CAST(CONTENT AS BLOB)) <= 65536),
    BYTE_OFFSET     BIGINT NOT NULL CHECK (BYTE_OFFSET >= 0),
    BYTE_LENGTH     INTEGER NOT NULL CHECK (BYTE_LENGTH BETWEEN 0 AND 65536),
    CREATED_AT      TIMESTAMP NOT NULL,
    CONSTRAINT pk_attempt_log_chunk PRIMARY KEY (ATTEMPT_ID, SEQUENCE_NUMBER)
);

-- Signal ids consumed once per event task, committed with immutable successful evidence.
CREATE TABLE AUD_EVENT_KEYS (
    TASK_ID     BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    EVENT_KEY   TEXT NOT NULL,
    TASK_RUN_ID BIGINT NOT NULL REFERENCES AUD_TASK_EVENTS(TASK_RUN_ID),
    CREATED_BY  VARCHAR NOT NULL,
    CREATED_AT  TEXT NOT NULL,
    CONSTRAINT pk_event_keys PRIMARY KEY (TASK_ID, EVENT_KEY)
);

-- Every pool version, with its actor and validity interval.
CREATE TABLE AUD_CFG_POOLS_HISTORY (
    CHANGE_ID    BIGINT PRIMARY KEY,
    VALID_FROM   TIMESTAMP NOT NULL,
    VALID_TO     TIMESTAMP NOT NULL,
    CURRENT_FLAG VARCHAR(1) NOT NULL CHECK (CURRENT_FLAG IN ('Y','N')),
    OPERATION    VARCHAR NOT NULL CHECK (OPERATION IN ('INSERT','UPDATE','DELETE')),
    ACTOR        VARCHAR NOT NULL,
    ACTOR_KIND   VARCHAR NOT NULL,
    MIGRATION    VARCHAR,
    POOL_NAME    VARCHAR(128),
    DESCRIPTION  VARCHAR,
    ACTIVE_FLAG  VARCHAR(1),
    CREATED_BY   VARCHAR,
    CREATE_DATE  TIMESTAMP,
    UPDATED_BY   VARCHAR,
    UPDATED_DATE TIMESTAMP,
    UPDATED_AT   TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_aud_cfg_pools_history_row ON AUD_CFG_POOLS_HISTORY (POOL_NAME, CHANGE_ID);
CREATE INDEX ix_aud_cfg_pools_history_current
ON AUD_CFG_POOLS_HISTORY (POOL_NAME)
WHERE CURRENT_FLAG='Y';

-- Immutable item starts, results and operator decisions, scoped to an exact task run.
CREATE TABLE AUD_TASK_ITEMS (
    ITEM_RECORD_ID      INTEGER PRIMARY KEY AUTOINCREMENT,
    REPORT_ID           VARCHAR(36) NOT NULL UNIQUE,
    TASK_RUN_ID         BIGINT NOT NULL REFERENCES AUD_TASK_RUN_LOG(TASK_RUN_ID),
    ATTEMPT_ID          BIGINT NOT NULL REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    ITEM_KEY            VARCHAR(512) NOT NULL CHECK (length(ITEM_KEY) BETWEEN 1 AND 512),
    ITEM_ATTEMPT_NUMBER INTEGER NOT NULL CHECK (ITEM_ATTEMPT_NUMBER >= 0),
    STATUS              VARCHAR(24) NOT NULL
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

CREATE INDEX ix_task_items_latest ON AUD_TASK_ITEMS (TASK_RUN_ID, ITEM_KEY, ITEM_RECORD_ID DESC);
CREATE INDEX ix_task_items_attempt ON AUD_TASK_ITEMS (ATTEMPT_ID, ITEM_KEY, ITEM_RECORD_ID DESC);

-- Immutable versions of project settings.
CREATE TABLE AUD_CFG_PROJECTS_HISTORY (
    CHANGE_ID         BIGINT PRIMARY KEY,
    VALID_FROM        TIMESTAMP NOT NULL,
    VALID_TO          TIMESTAMP NOT NULL,
    CURRENT_FLAG      VARCHAR(1) NOT NULL CHECK (CURRENT_FLAG IN ('Y','N')),
    OPERATION         VARCHAR NOT NULL CHECK (OPERATION IN ('INSERT','UPDATE','DELETE')),
    ACTOR             VARCHAR NOT NULL,
    ACTOR_KIND        VARCHAR NOT NULL,
    MIGRATION         VARCHAR,
    PROJECT_ID        BIGINT,
    PROJECT_CODE      VARCHAR,
    PROJECT_NAME      VARCHAR,
    TIMEZONE          VARCHAR,
    DEFAULT_POOL      VARCHAR,
    MAX_RUNNING_TASKS INTEGER,
    ACTIVE_FLAG       VARCHAR,
    CREATED_BY        VARCHAR,
    CREATE_DATE       TIMESTAMP,
    UPDATED_BY        VARCHAR,
    UPDATED_DATE      TIMESTAMP,
    UPDATED_AT        TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_aud_cfg_projects_history_row ON AUD_CFG_PROJECTS_HISTORY (PROJECT_ID,CHANGE_ID);
CREATE INDEX ix_aud_cfg_projects_history_current
ON AUD_CFG_PROJECTS_HISTORY (PROJECT_ID)
WHERE CURRENT_FLAG='Y';

-- Live process connection reservations, retained after clean or expired ownership ends.
CREATE TABLE AUD_CONNECTION_RESERVATIONS (
    RESERVATION_ID         VARCHAR(64) PRIMARY KEY,
    ROLE                   VARCHAR(16) NOT NULL CHECK (ROLE IN ('CONTROLLER','UI','RUN')),
    HOST                   VARCHAR NOT NULL,
    PID                    BIGINT NOT NULL,
    BIRTH_TIME             DOUBLE PRECISION NOT NULL,
    POOL_CONNECTIONS       INTEGER NOT NULL CHECK (POOL_CONNECTIONS > 0),
    SESSION_CONNECTIONS    INTEGER NOT NULL CHECK (SESSION_CONNECTIONS >= 0),
    LOCAL_TASK_CONNECTIONS INTEGER NOT NULL CHECK (LOCAL_TASK_CONNECTIONS >= 0),
    BACKEND_PID            INTEGER NOT NULL,
    BACKEND_STARTED_AT     TIMESTAMP NOT NULL,
    STARTED_AT             TIMESTAMP NOT NULL,
    HEARTBEAT_AT           TIMESTAMP NOT NULL,
    EXPIRES_AT             TIMESTAMP NOT NULL,
    STOPPED_AT             TIMESTAMP,
    ACTOR                  VARCHAR NOT NULL,
    ACTOR_KIND             VARCHAR NOT NULL,
    UPDATED_AT             TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_connection_reservations_active
ON AUD_CONNECTION_RESERVATIONS (EXPIRES_AT)
WHERE STOPPED_AT IS NULL;

-- Pending canonical log deletions, committed before the filesystem is touched.
CREATE TABLE AUD_RETENTION_FILES (
    ATTEMPT_ID  BIGINT PRIMARY KEY,
    PROJECT_ID  BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    LOG_PATH    VARCHAR NOT NULL,
    RECORDED_AT TIMESTAMP NOT NULL
);

CREATE INDEX ix_retention_files_project ON AUD_RETENTION_FILES (PROJECT_ID, ATTEMPT_ID);

-- Latest completed purge day per project, in its configured time zone.
CREATE TABLE AUD_RETENTION_TICKS (
    PROJECT_ID BIGINT PRIMARY KEY REFERENCES CFG_PROJECTS(PROJECT_ID),
    PURGED_ON  DATE NOT NULL,
    UPDATED_AT TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- Stable deployment identity namespaces archive rows across Engine DBs.
CREATE TABLE AUD_ENGINE_IDENTITY (
    IDENTITY_ID INTEGER PRIMARY KEY CHECK (IDENTITY_ID=1),
    ENGINE_ID   VARCHAR(32) NOT NULL
);

-- One admitted archive snapshot per project survives remote commit acknowledgement loss.
CREATE TABLE AUD_RETENTION_ARCHIVES (
    PROJECT_ID  BIGINT PRIMARY KEY REFERENCES CFG_PROJECTS(PROJECT_ID),
    BATCH_ID    VARCHAR(32) NOT NULL,
    DESTINATION VARCHAR(64) NOT NULL,
    SCHEMA_NAME VARCHAR NOT NULL,
    BODY        TEXT NOT NULL,
    CREATED_AT  TIMESTAMP NOT NULL
);

-- Durable baseline and schema signature for each warehouse mirror and audit table.
CREATE TABLE AUD_CLONE_STATE (
    MIRROR_ID     VARCHAR(64) NOT NULL,
    TABLE_NAME    VARCHAR(128) NOT NULL,
    SCHEMA_SHA256 VARCHAR(64) NOT NULL DEFAULT '',
    INITIALIZED   INTEGER NOT NULL DEFAULT 0 CHECK (INITIALIZED IN (0,1)),
    COPIED_AT     TIMESTAMP,
    PRIMARY KEY (MIRROR_ID, TABLE_NAME)
);

CREATE INDEX ix_clone_state_table ON AUD_CLONE_STATE(TABLE_NAME,MIRROR_ID);

-- Latest unacknowledged change version per source identity and registered mirror.
CREATE TABLE AUD_CLONE_CHANGES (
    MIRROR_ID  VARCHAR(64) NOT NULL,
    TABLE_NAME VARCHAR(128) NOT NULL,
    ROW_KEY    TEXT NOT NULL,
    VERSION    VARCHAR(64) NOT NULL,
    PRIMARY KEY (MIRROR_ID, TABLE_NAME, ROW_KEY),
    FOREIGN KEY (MIRROR_ID, TABLE_NAME) REFERENCES AUD_CLONE_STATE(MIRROR_ID, TABLE_NAME)
);

-- Pipeline re-parse findings and immutable last-good definitions used for admission.
CREATE TABLE AUD_PIPELINE_REPARSES (
    REPARSE_ID          INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_ID          BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    PIPELINE_ID         BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    REPARSED_AT        TIMESTAMP NOT NULL,
    ACTOR               VARCHAR NOT NULL,
    ACTOR_KIND          VARCHAR NOT NULL,
    STATUS              VARCHAR NOT NULL CHECK (STATUS IN ('SUCCESS','FAILED')),
    METADATA_VERSION    VARCHAR(64) NOT NULL,
    METADATA_SNAPSHOT   TEXT,
    SNAPSHOT_REPARSE_ID BIGINT,
    BUNDLE_ID           VARCHAR(64) REFERENCES AUD_PROJECT_BUNDLES(BUNDLE_ID),
    FINDINGS            TEXT NOT NULL,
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
CREATE TABLE AUD_TEAM_TABLES (
    TABLE_NAME VARCHAR(128) PRIMARY KEY CHECK (TABLE_NAME = upper(TABLE_NAME)),
    PROJECT_ID BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    MIGRATION  VARCHAR NOT NULL,
    CLAIMED_BY VARCHAR NOT NULL,
    CLAIMED_AT TIMESTAMP NOT NULL
);

CREATE INDEX ix_team_tables_project ON AUD_TEAM_TABLES (PROJECT_ID);

-- One holiday of a business calendar.
CREATE TABLE CFG_CALENDAR_HOLIDAYS (
    HOLIDAY_ID   INTEGER PRIMARY KEY AUTOINCREMENT,
    CALENDAR_ID  BIGINT NOT NULL REFERENCES CFG_CALENDARS(CALENDAR_ID),
    HOLIDAY_DATE DATE NOT NULL,
    HOLIDAY_NAME VARCHAR,
    ACTIVE_FLAG  VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY   VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00'),
    UPDATED_BY   VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f', 'now') || '000+00:00'),
    CONSTRAINT ck_holidays_active CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_holidays_date CHECK (HOLIDAY_DATE = date(HOLIDAY_DATE))
);

CREATE UNIQUE INDEX ux_holidays_date ON CFG_CALENDAR_HOLIDAYS (CALENDAR_ID, HOLIDAY_DATE);

-- Immutable versions of CFG_CALENDARS rows.
CREATE TABLE AUD_CFG_CALENDARS_HISTORY (
    CHANGE_ID     BIGINT PRIMARY KEY,
    VALID_FROM    TIMESTAMP NOT NULL,
    VALID_TO      TIMESTAMP NOT NULL,
    CURRENT_FLAG  VARCHAR(1) NOT NULL,
    OPERATION     VARCHAR NOT NULL,
    ACTOR         VARCHAR NOT NULL,
    ACTOR_KIND    VARCHAR NOT NULL,
    MIGRATION     VARCHAR,
    CALENDAR_ID   BIGINT,
    PROJECT_ID    BIGINT,
    CALENDAR_CODE VARCHAR,
    CALENDAR_NAME VARCHAR,
    WEEKEND_DAYS  VARCHAR,
    ACTIVE_FLAG   VARCHAR,
    CREATED_BY    VARCHAR,
    CREATE_DATE   TIMESTAMP,
    UPDATED_BY    VARCHAR,
    UPDATED_DATE  TIMESTAMP,
    UPDATED_AT    TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_sql_edits_calendars
ON AUD_CFG_CALENDARS_HISTORY(PROJECT_ID)
WHERE substr(ACTOR, 1, 4)='sql:';

-- Immutable versions of CFG_CALENDAR_HOLIDAYS rows.
CREATE TABLE AUD_CFG_CALENDAR_HOLIDAYS_HISTORY (
    CHANGE_ID    BIGINT PRIMARY KEY,
    VALID_FROM   TIMESTAMP NOT NULL,
    VALID_TO     TIMESTAMP NOT NULL,
    CURRENT_FLAG VARCHAR(1) NOT NULL,
    OPERATION    VARCHAR NOT NULL,
    ACTOR        VARCHAR NOT NULL,
    ACTOR_KIND   VARCHAR NOT NULL,
    MIGRATION    VARCHAR,
    HOLIDAY_ID   BIGINT,
    CALENDAR_ID  BIGINT,
    HOLIDAY_DATE DATE,
    HOLIDAY_NAME VARCHAR,
    ACTIVE_FLAG  VARCHAR,
    CREATED_BY   VARCHAR,
    CREATE_DATE  TIMESTAMP,
    UPDATED_BY   VARCHAR,
    UPDATED_DATE TIMESTAMP,
    UPDATED_AT   TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_sql_edits_calendar_holidays
ON AUD_CFG_CALENDAR_HOLIDAYS_HISTORY(CALENDAR_ID)
WHERE substr(ACTOR, 1, 4)='sql:';

-- Per-task, per-column, per-problem load rules (config/load_rules.csv).
CREATE TABLE CFG_LOAD_RULES (
    LOAD_RULE_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID  BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    TASK_ID      BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    COLUMN_NAME  VARCHAR,
    PROBLEM      VARCHAR(40) NOT NULL,
    ACTION       VARCHAR(20) NOT NULL,
    ROW_LIMIT    VARCHAR(40),
    DATE_FORMAT  VARCHAR(100),
    TIME_ZONE    VARCHAR(100),
    ACTIVE_FLAG  VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY   VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE  TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY   VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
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
    CHANGE_ID    INTEGER PRIMARY KEY,
    VALID_FROM   TIMESTAMP NOT NULL,
    VALID_TO     TIMESTAMP NOT NULL,
    CURRENT_FLAG VARCHAR(1) NOT NULL,
    OPERATION    VARCHAR NOT NULL,
    ACTOR        VARCHAR NOT NULL,
    ACTOR_KIND   VARCHAR NOT NULL,
    MIGRATION    VARCHAR,
    LOAD_RULE_ID INTEGER,
    PIPELINE_ID  BIGINT,
    TASK_ID      BIGINT,
    COLUMN_NAME  VARCHAR,
    PROBLEM      VARCHAR(40),
    ACTION       VARCHAR(20),
    ROW_LIMIT    VARCHAR(40),
    DATE_FORMAT  VARCHAR(100),
    TIME_ZONE    VARCHAR(100),
    ACTIVE_FLAG  VARCHAR,
    CREATED_BY   VARCHAR,
    CREATE_DATE  TIMESTAMP,
    UPDATED_BY   VARCHAR,
    UPDATED_DATE TIMESTAMP,
    UPDATED_AT   TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00')
);

CREATE INDEX ix_history_load_rules
ON AUD_CFG_LOAD_RULES_HISTORY (LOAD_RULE_ID, CHANGE_ID);
CREATE UNIQUE INDEX ux_history_load_rules_current
ON AUD_CFG_LOAD_RULES_HISTORY (LOAD_RULE_ID)
WHERE CURRENT_FLAG = 'Y';
CREATE INDEX ix_sql_edits_load_rules
ON AUD_CFG_LOAD_RULES_HISTORY(PIPELINE_ID)
WHERE substr(ACTOR, 1, 4)='sql:';

-- Administrator announcements, shown as a banner on every page from their start until their
-- end, or until an administrator ends them.
CREATE TABLE AUD_ANNOUNCEMENTS (
    ANNOUNCEMENT_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    LEVEL           VARCHAR(8) NOT NULL CHECK (LEVEL IN ('INFO','WARNING','CRITICAL')),
    MESSAGE         VARCHAR(500) NOT NULL,
    STARTS_AT       TIMESTAMP NOT NULL,
    ENDS_AT         TIMESTAMP,
    REASON          VARCHAR NOT NULL,
    CREATED_BY      VARCHAR NOT NULL,
    CREATED_BY_KIND VARCHAR NOT NULL,
    CREATED_AT      TIMESTAMP NOT NULL,
    ENDED_BY        VARCHAR,
    ENDED_BY_KIND   VARCHAR,
    ENDED_AT        TIMESTAMP,
    UPDATED_AT      TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00',
    CHECK (ENDS_AT IS NULL OR ENDS_AT > STARTS_AT)
);

CREATE INDEX ix_announcements_current ON AUD_ANNOUNCEMENTS (STARTS_AT) WHERE ENDED_AT IS NULL;

-- Durable stewardship file receipts, validation reasons and exact run admission.
CREATE TABLE AUD_UPLOADS (
    UPLOAD_ID        INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_ID      BIGINT REFERENCES CFG_PIPELINES(PIPELINE_ID),
    ACCOUNT          VARCHAR(128) NOT NULL,
    FILE_NAME        VARCHAR(255) NOT NULL,
    STORED_NAME      VARCHAR(300),
    ARCHIVE_LOCATION TEXT,
    ARCHIVED_AT      TIMESTAMP,
    SHA256           VARCHAR(64),
    SIZE_BYTES       BIGINT NOT NULL,
    PIPELINE_RUN_ID  BIGINT REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    STATUS           VARCHAR(16) NOT NULL CHECK (STATUS IN ('QUEUED','REFUSED','LOADED','FAILED')),
    REASON           TEXT,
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

-- Immutable per-table seed outcomes from pinned project bundles, including masked failures.
CREATE TABLE AUD_SEED_LOADS (
    PROJECT_ID     BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    CATALOG_NAME   VARCHAR NOT NULL,
    SCHEMA_NAME    VARCHAR NOT NULL,
    TABLE_NAME     VARCHAR NOT NULL,
    CONTENT_SHA256 VARCHAR(64) NOT NULL,
    SEED_LOAD_ID   VARCHAR(36) PRIMARY KEY,
    STATUS         VARCHAR(16) NOT NULL CHECK (STATUS IN ('UNCHANGED','LOADED','LOCKED','FAILED')),
    ERROR_MESSAGE  TEXT,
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

-- Standing, private erasure entries; only the one-way lift may change a row.
CREATE TABLE AUD_ERASURE_SUBJECTS (
    PROJECT_ID  BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    TABLE_NAME  VARCHAR(512) NOT NULL,
    COLUMN_NAME VARCHAR(128) NOT NULL,
    SUBJECT_KEY TEXT NOT NULL,
    WRITE_ACTION VARCHAR(9) NOT NULL DEFAULT 'DROP' CHECK (WRITE_ACTION IN ('DROP','ANONYMIZE')),
    KEY_HMAC    VARCHAR(64) NOT NULL CHECK (length(KEY_HMAC)=64),
    KEY_CHECK   VARCHAR(64) NOT NULL CHECK (length(KEY_CHECK)=64),
    ACTIVE_FLAG VARCHAR(1) NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    REASON      TEXT NOT NULL CHECK (length(trim(REASON))>0),
    CREATED_BY  VARCHAR NOT NULL,
    CREATED_AT  TIMESTAMP NOT NULL,
    LIFTED_BY   VARCHAR,
    LIFTED_AT   TIMESTAMP,
    LIFT_REASON TEXT,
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
CREATE INDEX ix_erasure_privacy ON AUD_ERASURE_SUBJECTS (PROJECT_ID,KEY_CHECK);

-- Hash-only write-ahead protection intents and immutable recovery outcomes.
CREATE TABLE AUD_PROTECTION_EVENTS (
    EVENT_ID              INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_ID            BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    TARGET_ID             VARCHAR(512) NOT NULL,
    REQUEST_ID            VARCHAR(36) NOT NULL,
    ATTEMPT_ID            BIGINT,
    KIND                  VARCHAR(16) NOT NULL
        CHECK (KIND IN ('ENABLE',
            'KEY',
            'VERSION',
            'SOFT_DELETE',
            'WRITE',
            'LOCK',
            'UNLOCK',
            'REHASH',
            'HARD_DELETE',
            'ERASURE')),
    KEY_CHECK             VARCHAR(64) NOT NULL CHECK (length(KEY_CHECK)=64),
    KEY_HASH              VARCHAR(64) CHECK (KEY_HASH IS NULL OR length(KEY_HASH)=64),
    COLUMN_NAMES          TEXT NOT NULL,
    VALUE_HASHES          TEXT NOT NULL,
    STATUS                VARCHAR(16) NOT NULL
        CHECK (STATUS IN ('PENDING', 'COMMITTED', 'ABANDONED')),
    CREATED_BY            VARCHAR(128) NOT NULL,
    CREATED_AT            TIMESTAMP NOT NULL,
    RECOVERING_ATTEMPT_ID BIGINT,
    RECOVERY_ACTOR        VARCHAR(128),
    UPLOAD_ID             BIGINT REFERENCES AUD_UPLOADS(UPLOAD_ID),
    CHECK (UPLOAD_ID IS NULL OR KIND IN ('ENABLE','KEY','VERSION','WRITE','LOCK','UNLOCK')),
    CHECK ((STATUS='PENDING'
        AND KEY_HASH IS NOT NULL
        AND RECOVERY_ACTOR IS NULL
        AND RECOVERING_ATTEMPT_ID IS NULL)
        OR (STATUS<>'PENDING' AND KEY_HASH IS NULL)),
    CHECK (RECOVERING_ATTEMPT_ID IS NULL OR RECOVERY_ACTOR IS NOT NULL)
);

CREATE INDEX ix_protection_privacy ON AUD_PROTECTION_EVENTS (PROJECT_ID,KEY_CHECK);
CREATE INDEX ix_protection_attempt
ON AUD_PROTECTION_EVENTS (ATTEMPT_ID, PROJECT_ID, REQUEST_ID)
WHERE STATUS='PENDING' AND ATTEMPT_ID IS NOT NULL;
CREATE INDEX ix_protection_request
ON AUD_PROTECTION_EVENTS (PROJECT_ID, TARGET_ID, REQUEST_ID, EVENT_ID);
CREATE INDEX ix_protection_recovery ON AUD_PROTECTION_EVENTS (PROJECT_ID,TARGET_ID,STATUS,EVENT_ID);
CREATE INDEX ix_protection_keys ON AUD_PROTECTION_EVENTS (PROJECT_ID,TARGET_ID,KEY_HASH,EVENT_ID);
CREATE INDEX ix_protection_final_target
ON AUD_PROTECTION_EVENTS (PROJECT_ID, TARGET_ID, EVENT_ID DESC, REQUEST_ID)
WHERE STATUS<>'PENDING';
CREATE UNIQUE INDEX ux_protection_final
ON AUD_PROTECTION_EVENTS (PROJECT_ID, REQUEST_ID)
WHERE STATUS<>'PENDING';

-- A run's immutable parameter overrides, read by every attempt of the run. A repeated start
-- with the same REQUEST_KEY returns that run; a different payload (REQUEST_DIGEST) is refused.
CREATE TABLE AUD_RUN_PARAMETER_OVERRIDES (
    PIPELINE_RUN_ID BIGINT PRIMARY KEY REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID)
    ON DELETE CASCADE,
    PROJECT_ID      BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    REQUEST_KEY     VARCHAR(128),
    REQUEST_DIGEST  VARCHAR(64) NOT NULL,
    OVERRIDES       TEXT NOT NULL,
    CREATED_BY      VARCHAR NOT NULL,
    CREATED_BY_KIND VARCHAR NOT NULL,
    CREATED_AT      TIMESTAMP NOT NULL,
    UNIQUE (PROJECT_ID, REQUEST_KEY)
);

-- Administrator-owned project routing: email recipients, or webhook and Slack secret variable
-- names.
CREATE TABLE CFG_ALERT_CHANNELS (
    CHANNEL_ID       INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_ID       BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    CHANNEL_NAME     VARCHAR NOT NULL,
    KIND             VARCHAR NOT NULL CHECK (KIND IN ('EMAIL','WEBHOOK','SLACK')),
    URL_SECRET       VARCHAR,
    SIGNING_SECRET   VARCHAR,
    RECIPIENTS       VARCHAR,
    DEFAULT_ALERT_ON VARCHAR,
    ACTIVE_FLAG      VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE      TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UPDATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE     TIMESTAMP NOT NULL DEFAULT (strftime('%Y-%m-%d %H:%M:%f',
        'now') || '000+00:00'),
    UNIQUE (PROJECT_ID, CHANNEL_NAME),
    CHECK (URL_SECRET GLOB '[A-Za-z_]*' AND URL_SECRET NOT GLOB '*[^A-Za-z0-9_]*'),
    CHECK (SIGNING_SECRET GLOB '[A-Za-z_]*' AND SIGNING_SECRET NOT GLOB '*[^A-Za-z0-9_]*'),
    CHECK ((KIND='EMAIL'
        AND RECIPIENTS IS NOT NULL
        AND URL_SECRET IS NULL
        AND SIGNING_SECRET IS NULL)
        OR (KIND IN ('WEBHOOK',
            'SLACK')
                AND RECIPIENTS IS NULL
                AND URL_SECRET IS NOT NULL
                AND SIGNING_SECRET IS NOT NULL))
);

-- Agent request receipts: one replayable result per request key, kept until retries end.
CREATE TABLE AUD_AGENT_REQUEST_RECEIPTS (
    CREDENTIAL_TOKEN_ID BIGINT NOT NULL,
    REQUEST_KEY         VARCHAR(128) NOT NULL,
    COMPLETED           BOOLEAN NOT NULL,
    ACTION              VARCHAR(128) NOT NULL,
    REQUEST_SHA256      VARCHAR(64) NOT NULL CHECK (length(REQUEST_SHA256)=64),
    ATTEMPT_ID          BIGINT,
    CREDENTIAL_SHA256   VARCHAR(64) CHECK (length(CREDENTIAL_SHA256)=64),
    RESULT              TEXT NOT NULL,
    CREATED_BY          VARCHAR NOT NULL,
    CREATED_BY_KIND     VARCHAR NOT NULL,
    CREATED_AT          TIMESTAMP NOT NULL,
    RETRY_UNTIL         TIMESTAMP NOT NULL,
    PRIMARY KEY (CREDENTIAL_TOKEN_ID, REQUEST_KEY, COMPLETED)
);

CREATE INDEX ix_agent_request_receipts_retention
ON AUD_AGENT_REQUEST_RECEIPTS(RETRY_UNTIL, CREDENTIAL_TOKEN_ID, REQUEST_KEY);

-- Source positions a COMMIT_POSITIONS=RUN task reached, held until its run ends SUCCESS.
CREATE TABLE AUD_HELD_POSITIONS (
    HELD_ID         INTEGER PRIMARY KEY AUTOINCREMENT,
    PIPELINE_RUN_ID BIGINT NOT NULL REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    TASK_ID         BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    TASK_RUN_ID     BIGINT NOT NULL REFERENCES AUD_TASK_RUN_LOG(TASK_RUN_ID),
    KIND            VARCHAR(10) NOT NULL CHECK (KIND IN ('OFFSET', 'EVENT_KEY', 'EVENT_FILE')),
    OFFSET_TYPE     VARCHAR(10)
        CHECK (OFFSET_TYPE IN ('NUMBER', 'TEXT', 'TIMESTAMP', 'PARTITIONS')),
    VALUE           TEXT,
    CREATED_BY      VARCHAR NOT NULL,
    CREATED_BY_KIND VARCHAR NOT NULL,
    CREATED_AT      TIMESTAMP NOT NULL,
    CHECK ((KIND = 'OFFSET' AND OFFSET_TYPE IS NOT NULL)
        OR (KIND <> 'OFFSET' AND OFFSET_TYPE IS NULL AND VALUE IS NOT NULL))
);

CREATE INDEX ix_held_positions_run ON AUD_HELD_POSITIONS(PIPELINE_RUN_ID, HELD_ID);
CREATE INDEX ix_held_positions_task_run ON AUD_HELD_POSITIONS(TASK_RUN_ID);
CREATE INDEX ix_held_positions_task ON AUD_HELD_POSITIONS(TASK_ID, CREATED_AT);
CREATE INDEX ix_held_positions_created ON AUD_HELD_POSITIONS(CREATED_AT, HELD_ID);

-- Append-only ledger of warehouse scratch tables that failed cleanup and their later drop.
CREATE TABLE AUD_SCRATCH_LEFTOVERS (
    EVENT_ID        INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_ID      BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    TARGET_KEY      VARCHAR NOT NULL,
    TARGET_ID       VARCHAR NOT NULL,
    SCRATCH_OBJECT  VARCHAR NOT NULL,
    EVENT_KIND      VARCHAR(16) NOT NULL CHECK (EVENT_KIND IN ('LEFT_BEHIND', 'DROPPED')),
    ATTEMPT_ID      BIGINT,
    TASK_RUN_ID     BIGINT,
    ERROR_MESSAGE   TEXT,
    CREATED_BY      VARCHAR NOT NULL,
    CREATED_BY_KIND VARCHAR NOT NULL,
    CREATED_AT      TIMESTAMP NOT NULL
);

CREATE INDEX ix_scratch_leftovers_target
ON AUD_SCRATCH_LEFTOVERS(PROJECT_ID, TARGET_KEY, SCRATCH_OBJECT, EVENT_ID);
CREATE INDEX ix_scratch_leftovers_retention
ON AUD_SCRATCH_LEFTOVERS(PROJECT_ID, CREATED_AT, EVENT_ID);

-- Per-attempt row counts by column, problem and action for SQL and script load rules.
CREATE TABLE AUD_LOAD_RULE_COUNTS (
    LOAD_RULE_COUNT_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    PROJECT_ID         BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    PIPELINE_RUN_ID    BIGINT NOT NULL REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    TASK_RUN_ID        BIGINT NOT NULL REFERENCES AUD_TASK_RUN_LOG(TASK_RUN_ID),
    ATTEMPT_ID         BIGINT NOT NULL REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    COLUMN_NAME        VARCHAR(255) NOT NULL,
    PROBLEM            VARCHAR(40) NOT NULL CHECK (PROBLEM IN (
        'TEXT_TOO_LONG','BAD_DATE','BAD_NUMBER','BAD_VALUE',
        'EMPTY_TEXT','VALUE_CHANGES','NULL_VALUE','NULL_KEY','DUPLICATE_KEY'
    )),
    ACTION             VARCHAR(20) NOT NULL CHECK (ACTION IN (
        'FAIL','LOAD','REJECT','TRIM','SET_NULL'
    )),
    ROW_COUNT          BIGINT NOT NULL CHECK (ROW_COUNT >= 0),
    CREATED_BY         VARCHAR NOT NULL,
    CREATED_BY_KIND    VARCHAR NOT NULL,
    CREATED_AT         TIMESTAMP NOT NULL
);

CREATE INDEX ix_load_rule_counts_attempt ON AUD_LOAD_RULE_COUNTS(ATTEMPT_ID);
CREATE INDEX ix_load_rule_counts_task_run ON AUD_LOAD_RULE_COUNTS(TASK_RUN_ID);
CREATE INDEX ix_load_rule_counts_pipeline_run ON AUD_LOAD_RULE_COUNTS(PIPELINE_RUN_ID);
CREATE INDEX ix_load_rule_counts_retention
ON AUD_LOAD_RULE_COUNTS(PROJECT_ID, CREATED_AT, LOAD_RULE_COUNT_ID);

-- Append-only alert deliveries inside the run they report on, with each ending's snapshot.
CREATE TABLE AUD_ALERT_EVENT_DELIVERIES (
    DELIVERY_ID       INTEGER PRIMARY KEY AUTOINCREMENT,
    CHANNEL_ID        BIGINT NOT NULL REFERENCES CFG_ALERT_CHANNELS(CHANNEL_ID),
    PIPELINE_RUN_ID   BIGINT NOT NULL REFERENCES AUD_PIPELINES_RUN_LOG(PIPELINE_RUN_ID),
    SOURCE_RUN_ID     BIGINT NOT NULL,
    SOURCE_TASK_ID    BIGINT REFERENCES CFG_TASKS(TASK_ID),
    SOURCE_ATTEMPT_ID BIGINT,
    TASK_RUN_ID       BIGINT REFERENCES AUD_TASK_RUN_LOG(TASK_RUN_ID),
    EVENT_ID          VARCHAR NOT NULL,
    TRIGGER           VARCHAR NOT NULL,
    ATTEMPT_NUMBER    INTEGER NOT NULL CHECK (ATTEMPT_NUMBER BETWEEN 1 AND 4),
    STATUS            VARCHAR NOT NULL
        CHECK (STATUS IN ('ADMITTED', 'STARTED', 'SENDING', 'SENT', 'RETRY', 'FAILED')),
    STATUS_CODE       INTEGER,
    ERROR_CLASS       VARCHAR,
    CREATED_BY        VARCHAR NOT NULL,
    CREATED_BY_KIND   VARCHAR NOT NULL,
    CREATED_AT        TIMESTAMP NOT NULL,
    ENDING_SNAPSHOT   TEXT
);

CREATE INDEX ix_alert_event_delivery_run ON AUD_ALERT_EVENT_DELIVERIES(PIPELINE_RUN_ID,DELIVERY_ID);
CREATE INDEX ix_alert_event_delivery_source
ON AUD_ALERT_EVENT_DELIVERIES(SOURCE_RUN_ID,DELIVERY_ID);
CREATE INDEX ix_alert_event_delivery_task ON AUD_ALERT_EVENT_DELIVERIES(TASK_RUN_ID);
CREATE INDEX ix_alert_event_delivery_event
ON AUD_ALERT_EVENT_DELIVERIES(CHANNEL_ID, EVENT_ID, ATTEMPT_NUMBER, DELIVERY_ID);
CREATE UNIQUE INDEX ux_alert_event_delivery_admission
ON AUD_ALERT_EVENT_DELIVERIES(CHANNEL_ID, EVENT_ID)
WHERE STATUS='ADMITTED';

-- Actor-attributed versions of administrator-owned channel definitions.
CREATE TABLE AUD_CFG_ALERT_CHANNELS_HISTORY (
    CHANGE_ID        BIGINT PRIMARY KEY,
    VALID_FROM       TIMESTAMP NOT NULL,
    VALID_TO         TIMESTAMP NOT NULL,
    CURRENT_FLAG     VARCHAR(1) NOT NULL,
    OPERATION        VARCHAR NOT NULL,
    ACTOR            VARCHAR NOT NULL,
    ACTOR_KIND       VARCHAR NOT NULL,
    MIGRATION        VARCHAR,
    CHANNEL_ID       BIGINT,
    PROJECT_ID       BIGINT,
    CHANNEL_NAME     VARCHAR,
    KIND             VARCHAR,
    URL_SECRET       VARCHAR,
    SIGNING_SECRET   VARCHAR,
    RECIPIENTS       VARCHAR,
    DEFAULT_ALERT_ON VARCHAR,
    ACTIVE_FLAG      VARCHAR,
    CREATED_BY       VARCHAR,
    CREATE_DATE      TIMESTAMP,
    UPDATED_BY       VARCHAR,
    UPDATED_DATE     TIMESTAMP,
    UPDATED_AT       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_alert_channel_history_project
ON AUD_CFG_ALERT_CHANNELS_HISTORY(PROJECT_ID, VALID_TO)
WHERE CURRENT_FLAG='N';

-- Roles are named sets of actions. The four built-in roles keep the CAN_* meaning they had as
-- pipeline grant permissions; custom roles list their actions in CFG_ROLE_ACTIONS.
CREATE TABLE CFG_ROLES (
    ROLE_ID       INTEGER PRIMARY KEY AUTOINCREMENT,
    ROLE_NAME     VARCHAR(64) NOT NULL UNIQUE CHECK (length(trim(ROLE_NAME)) BETWEEN 1 AND 64),
    DESCRIPTION   TEXT,
    BUILT_IN_FLAG VARCHAR(1) NOT NULL DEFAULT 'N' CHECK (BUILT_IN_FLAG IN ('Y','N')),
    ACTIVE_FLAG   VARCHAR(1) NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY    VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY    VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- One action per row; ACTIVE_FLAG removes an action from a role without deleting history.
CREATE TABLE CFG_ROLE_ACTIONS (
    ROLE_ACTION_ID INTEGER PRIMARY KEY AUTOINCREMENT,
    ROLE_ID        BIGINT NOT NULL REFERENCES CFG_ROLES(ROLE_ID),
    ACTION_NAME    VARCHAR(64) NOT NULL,
    ACTIVE_FLAG    VARCHAR(1) NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY     VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY     VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE UNIQUE INDEX ux_role_action ON CFG_ROLE_ACTIONS (ROLE_ID, ACTION_NAME) WHERE ACTIVE_FLAG='Y';

-- A principal receives one role or action at an exact deployment, environment or project scope.
CREATE TABLE CFG_ACCESS_BINDINGS (
    BINDING_ID       INTEGER PRIMARY KEY AUTOINCREMENT,
    GROUP_ID         BIGINT REFERENCES CFG_GROUPS(GROUP_ID),
    ACCOUNT_ID       BIGINT REFERENCES CFG_ACCOUNTS(ACCOUNT_ID),
    GRANTEE_ROLE     VARCHAR(16) CHECK (GRANTEE_ROLE IN ('viewer','operator','developer')),
    ROLE_NAME        VARCHAR(64) REFERENCES CFG_ROLES(ROLE_NAME),
    ACTION_NAME      VARCHAR(64),
    ENVIRONMENT_TYPE VARCHAR(16)
        CHECK (ENVIRONMENT_TYPE IN ('DEV', 'SIT', 'UAT', 'PROD', 'SANDBOX', 'CUSTOM')),
    PROJECT_ID       BIGINT REFERENCES CFG_PROJECTS(PROJECT_ID),
    PIPELINE_CODE    VARCHAR,
    TAG              VARCHAR,
    ACTIVE_FLAG      VARCHAR(1) NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY       VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    CREATE_DATE      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY       VARCHAR(128) NOT NULL DEFAULT 'etl-craft',
    UPDATED_DATE     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (PROJECT_ID, PIPELINE_CODE)
        REFERENCES CFG_PIPELINES(PROJECT_ID, PIPELINE_CODE) DEFERRABLE INITIALLY DEFERRED,
    CHECK ((CASE
        WHEN GROUP_ID IS NULL THEN 0
        ELSE 1 END + CASE
        WHEN ACCOUNT_ID IS NULL THEN 0
        ELSE 1 END + CASE
        WHEN GRANTEE_ROLE IS NULL THEN 0
        ELSE 1 END)=1),
    CHECK ((ROLE_NAME IS NULL) <> (ACTION_NAME IS NULL)),
    CHECK (ENVIRONMENT_TYPE IS NULL OR PROJECT_ID IS NULL),
    CHECK (PROJECT_ID IS NOT NULL OR (PIPELINE_CODE IS NULL AND TAG IS NULL)),
    CHECK (PIPELINE_CODE IS NULL OR TAG IS NULL)
);

CREATE INDEX ix_access_binding_project ON CFG_ACCESS_BINDINGS (PROJECT_ID) WHERE ACTIVE_FLAG='Y';
CREATE UNIQUE INDEX ux_access_builtin_level
ON CFG_ACCESS_BINDINGS ( COALESCE(ENVIRONMENT_TYPE, ''),
    COALESCE(PROJECT_ID, 0),
    COALESCE(PIPELINE_CODE, ''),
    COALESCE(TAG, ''),
    COALESCE(GROUP_ID, 0),
    COALESCE(ACCOUNT_ID, 0),
    COALESCE(GRANTEE_ROLE, '') )
WHERE ACTIVE_FLAG='Y' AND ROLE_NAME IN ('CAN_VIEW', 'CAN_UPLOAD', 'CAN_RUN', 'CAN_MANAGE');
CREATE UNIQUE INDEX ux_access_custom_binding
ON CFG_ACCESS_BINDINGS ( COALESCE(ENVIRONMENT_TYPE, ''),
    COALESCE(PROJECT_ID, 0),
    COALESCE(PIPELINE_CODE, ''),
    COALESCE(TAG, ''),
    COALESCE(GROUP_ID, 0),
    COALESCE(ACCOUNT_ID, 0),
    COALESCE(GRANTEE_ROLE, ''),
    COALESCE(ROLE_NAME, ''),
    COALESCE(ACTION_NAME, '') )
WHERE ACTIVE_FLAG='Y' AND (ACTION_NAME IS NOT NULL OR ROLE_NAME NOT IN ('CAN_VIEW',
    'CAN_UPLOAD',
    'CAN_RUN',
    'CAN_MANAGE'));

-- Binding history keeps every pipeline grant version under its binding identity.
CREATE TABLE AUD_CFG_ACCESS_BINDINGS_HISTORY (
    CHANGE_ID        BIGINT PRIMARY KEY,
    VALID_FROM       TIMESTAMP NOT NULL,
    VALID_TO         TIMESTAMP NOT NULL,
    CURRENT_FLAG     VARCHAR(1) NOT NULL,
    OPERATION        VARCHAR NOT NULL,
    ACTOR            VARCHAR NOT NULL,
    ACTOR_KIND       VARCHAR NOT NULL,
    MIGRATION        VARCHAR,
    BINDING_ID       BIGINT,
    GROUP_ID         BIGINT,
    ACCOUNT_ID       BIGINT,
    GRANTEE_ROLE     VARCHAR,
    ROLE_NAME        VARCHAR,
    ACTION_NAME      VARCHAR,
    ENVIRONMENT_TYPE VARCHAR,
    PROJECT_ID       BIGINT,
    PIPELINE_CODE    VARCHAR,
    TAG              VARCHAR,
    ACTIVE_FLAG      VARCHAR,
    CREATED_BY       VARCHAR,
    CREATE_DATE      TIMESTAMP,
    UPDATED_BY       VARCHAR,
    UPDATED_DATE     TIMESTAMP,
    UPDATED_AT       TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

CREATE INDEX ix_access_bindings_history_retention
ON AUD_CFG_ACCESS_BINDINGS_HISTORY (PROJECT_ID, VALID_TO)
WHERE CURRENT_FLAG='N';

-- Actor-attributed versions of roles and their actions.
CREATE TABLE AUD_CFG_ROLES_HISTORY (
    CHANGE_ID     BIGINT PRIMARY KEY,
    VALID_FROM    TIMESTAMP NOT NULL,
    VALID_TO      TIMESTAMP NOT NULL,
    CURRENT_FLAG  VARCHAR(1) NOT NULL,
    OPERATION     VARCHAR NOT NULL,
    ACTOR         VARCHAR NOT NULL,
    ACTOR_KIND    VARCHAR NOT NULL,
    MIGRATION     VARCHAR,
    ROLE_ID       BIGINT,
    ROLE_NAME     VARCHAR,
    DESCRIPTION   TEXT,
    BUILT_IN_FLAG VARCHAR,
    ACTIVE_FLAG   VARCHAR,
    CREATED_BY    VARCHAR,
    CREATE_DATE   TIMESTAMP,
    UPDATED_BY    VARCHAR,
    UPDATED_DATE  TIMESTAMP,
    UPDATED_AT    TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
);

-- Actor-attributed versions of each action included in a custom role.
CREATE TABLE AUD_CFG_ROLE_ACTIONS_HISTORY (
    CHANGE_ID      BIGINT PRIMARY KEY,
    VALID_FROM     TIMESTAMP NOT NULL,
    VALID_TO       TIMESTAMP NOT NULL,
    CURRENT_FLAG   VARCHAR(1) NOT NULL,
    OPERATION      VARCHAR NOT NULL,
    ACTOR          VARCHAR NOT NULL,
    ACTOR_KIND     VARCHAR NOT NULL,
    MIGRATION      VARCHAR,
    ROLE_ACTION_ID BIGINT,
    ROLE_ID        BIGINT,
    ACTION_NAME    VARCHAR,
    ACTIVE_FLAG    VARCHAR,
    CREATED_BY     VARCHAR,
    CREATE_DATE    TIMESTAMP,
    UPDATED_BY     VARCHAR,
    UPDATED_DATE   TIMESTAMP,
    UPDATED_AT     TIMESTAMP NOT NULL DEFAULT '1970-01-01 00:00:00.000000+00:00'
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

INSERT INTO CFG_ACCESS_BINDINGS (PROJECT_ID, GRANTEE_ROLE, ROLE_NAME) VALUES
    (1, 'viewer', 'CAN_VIEW'),
    (1, 'operator', 'CAN_RUN');

INSERT INTO AUD_CFG_POOLS_HISTORY (
    CHANGE_ID, VALID_FROM, VALID_TO, CURRENT_FLAG, OPERATION, ACTOR, ACTOR_KIND, MIGRATION,
    POOL_NAME, DESCRIPTION, ACTIVE_FLAG, CREATED_BY, CREATE_DATE, UPDATED_BY, UPDATED_DATE
)
SELECT 1, CREATE_DATE, '9999-12-31 23:59:59+00:00', 'Y', 'INSERT', CREATED_BY,
    etl_craft_actor_kind(), 'baseline-0.9.0',
    POOL_NAME, DESCRIPTION, ACTIVE_FLAG, CREATED_BY, CREATE_DATE, UPDATED_BY, UPDATED_DATE
FROM CFG_POOLS;

INSERT INTO AUD_CFG_PROJECTS_HISTORY (
    CHANGE_ID, VALID_FROM, VALID_TO, CURRENT_FLAG, OPERATION, ACTOR, ACTOR_KIND, MIGRATION,
    PROJECT_ID, PROJECT_CODE, PROJECT_NAME, TIMEZONE, DEFAULT_POOL, MAX_RUNNING_TASKS,
    ACTIVE_FLAG, CREATED_BY, CREATE_DATE, UPDATED_BY, UPDATED_DATE
)
SELECT 2, CREATE_DATE, '9999-12-31 23:59:59+00:00', 'Y', 'INSERT', CREATED_BY,
    etl_craft_actor_kind(), 'baseline-0.9.0',
    PROJECT_ID, PROJECT_CODE, PROJECT_NAME, TIMEZONE, DEFAULT_POOL, MAX_RUNNING_TASKS,
    ACTIVE_FLAG, CREATED_BY, CREATE_DATE, UPDATED_BY, UPDATED_DATE
FROM CFG_PROJECTS;

INSERT INTO AUD_CFG_ACCESS_BINDINGS_HISTORY (
    CHANGE_ID, VALID_FROM, VALID_TO, CURRENT_FLAG, OPERATION, ACTOR, ACTOR_KIND, MIGRATION,
    BINDING_ID, GROUP_ID, ACCOUNT_ID, GRANTEE_ROLE, ROLE_NAME, ACTION_NAME, ENVIRONMENT_TYPE,
    PROJECT_ID, PIPELINE_CODE, TAG, ACTIVE_FLAG, CREATED_BY, CREATE_DATE, UPDATED_BY,
    UPDATED_DATE
)
SELECT 3, CREATE_DATE, '9999-12-31 23:59:59+00:00', 'Y', 'INSERT', CREATED_BY,
    etl_craft_actor_kind(), 'baseline-0.9.0',
    BINDING_ID, GROUP_ID, ACCOUNT_ID, GRANTEE_ROLE, ROLE_NAME, ACTION_NAME, ENVIRONMENT_TYPE,
    PROJECT_ID, PIPELINE_CODE, TAG, ACTIVE_FLAG, CREATED_BY, CREATE_DATE, UPDATED_BY,
    UPDATED_DATE
FROM CFG_ACCESS_BINDINGS WHERE BINDING_ID = 1;

INSERT INTO AUD_CFG_ACCESS_BINDINGS_HISTORY (
    CHANGE_ID, VALID_FROM, VALID_TO, CURRENT_FLAG, OPERATION, ACTOR, ACTOR_KIND, MIGRATION,
    BINDING_ID, GROUP_ID, ACCOUNT_ID, GRANTEE_ROLE, ROLE_NAME, ACTION_NAME, ENVIRONMENT_TYPE,
    PROJECT_ID, PIPELINE_CODE, TAG, ACTIVE_FLAG, CREATED_BY, CREATE_DATE, UPDATED_BY,
    UPDATED_DATE
)
SELECT 4, CREATE_DATE, '9999-12-31 23:59:59+00:00', 'Y', 'INSERT', CREATED_BY,
    etl_craft_actor_kind(), 'baseline-0.9.0',
    BINDING_ID, GROUP_ID, ACCOUNT_ID, GRANTEE_ROLE, ROLE_NAME, ACTION_NAME, ENVIRONMENT_TYPE,
    PROJECT_ID, PIPELINE_CODE, TAG, ACTIVE_FLAG, CREATED_BY, CREATE_DATE, UPDATED_BY,
    UPDATED_DATE
FROM CFG_ACCESS_BINDINGS WHERE BINDING_ID = 2;

INSERT INTO AUD_ENGINE_IDENTITY (IDENTITY_ID, ENGINE_ID) VALUES (1, lower(hex(randomblob(16))));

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

CREATE TRIGGER trg_actor_guard_cfg_pipeline_dependency_insert
BEFORE INSERT
ON CFG_PIPELINE_DEPENDENCY
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_PIPELINE_DEPENDENCY is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
            ) END;
    SELECT etl_craft_enter_insert('CFG_PIPELINE_DEPENDENCY');
END;

CREATE TRIGGER trg_actor_guard_cfg_pipeline_dependency_update
BEFORE UPDATE ON CFG_PIPELINE_DEPENDENCY
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_PIPELINE_DEPENDENCY is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_cfg_pipeline_dependency_delete
BEFORE DELETE ON CFG_PIPELINE_DEPENDENCY
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_PIPELINE_DEPENDENCY is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
            ) END;
END;

CREATE TRIGGER trg_project_scope_cfg_pipeline_dependency_insert
BEFORE INSERT
ON CFG_PIPELINE_DEPENDENCY
WHEN etl_craft_migration_project() IS NOT NULL
BEGIN
 SELECT RAISE(ABORT,
     'CFG_PIPELINE_DEPENDENCY is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_pipeline_dependency_update
BEFORE UPDATE ON CFG_PIPELINE_DEPENDENCY
WHEN etl_craft_migration_project() IS NOT NULL
BEGIN
 SELECT RAISE(ABORT,
     'CFG_PIPELINE_DEPENDENCY is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_pipeline_dependency_delete
BEFORE DELETE ON CFG_PIPELINE_DEPENDENCY
WHEN etl_craft_migration_project() IS NOT NULL
BEGIN
 SELECT RAISE(ABORT,
     'CFG_PIPELINE_DEPENDENCY is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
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

CREATE TRIGGER trg_default_taskdep_pipeline_insert AFTER INSERT ON CFG_TASK_DEPENDENCY
WHEN NEW.DEPENDS_ON_PIPELINE_ID IS NULL
BEGIN
    UPDATE CFG_TASK_DEPENDENCY SET DEPENDS_ON_PIPELINE_ID = NEW.PIPELINE_ID
    WHERE TASK_DEPENDENCY_ID = NEW.TASK_DEPENDENCY_ID;
END;

CREATE TRIGGER trg_actor_guard_cfg_task_dependency_insert BEFORE INSERT ON CFG_TASK_DEPENDENCY
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_TASK_DEPENDENCY is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
            ) END;
    SELECT etl_craft_enter_insert('CFG_TASK_DEPENDENCY');
END;

CREATE TRIGGER trg_actor_guard_cfg_task_dependency_update BEFORE UPDATE ON CFG_TASK_DEPENDENCY
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_TASK_DEPENDENCY is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_cfg_task_dependency_delete BEFORE DELETE ON CFG_TASK_DEPENDENCY
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'CFG_TASK_DEPENDENCY is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
            ) END;
END;

CREATE TRIGGER trg_project_scope_cfg_task_dependency_insert BEFORE INSERT ON CFG_TASK_DEPENDENCY
WHEN etl_craft_migration_project() IS NOT NULL
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TASK_DEPENDENCY is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_task_dependency_update BEFORE UPDATE ON CFG_TASK_DEPENDENCY
WHEN etl_craft_migration_project() IS NOT NULL
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TASK_DEPENDENCY is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
     );
END;

CREATE TRIGGER trg_project_scope_cfg_task_dependency_delete BEFORE DELETE ON CFG_TASK_DEPENDENCY
WHEN etl_craft_migration_project() IS NOT NULL
BEGIN
 SELECT RAISE(ABORT,
     'CFG_TASK_DEPENDENCY is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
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

CREATE TRIGGER trg_actor_guard_aud_task_run_log_insert BEFORE INSERT ON AUD_TASK_RUN_LOG
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_RUN_LOG is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_run_log_update BEFORE UPDATE ON AUD_TASK_RUN_LOG
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_RUN_LOG is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_run_log_delete BEFORE DELETE ON AUD_TASK_RUN_LOG
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_RUN_LOG is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_run_label_aud_task_run_log AFTER INSERT ON AUD_TASK_RUN_LOG
BEGIN
    UPDATE AUD_TASK_RUN_LOG SET TASK_RUN_LABEL =
        (SELECT p.PIPELINE_CODE || '-' || t.TASK_CODE
        FROM CFG_TASKS t
        JOIN CFG_PIPELINES p
        ON p.PIPELINE_ID = t.PIPELINE_ID
         WHERE t.TASK_ID = NEW.TASK_ID)
        || '-' || substr(NEW.START_DATE, 1, 19) || '-' || NEW.TASK_RUN_ID
    WHERE TASK_RUN_ID = NEW.TASK_RUN_ID;
END;

CREATE TRIGGER trg_actor_guard_aud_pipelines_run_log_insert BEFORE INSERT ON AUD_PIPELINES_RUN_LOG
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_PIPELINES_RUN_LOG is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_pipelines_run_log_update BEFORE UPDATE ON AUD_PIPELINES_RUN_LOG
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_PIPELINES_RUN_LOG is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_pipelines_run_log_delete BEFORE DELETE ON AUD_PIPELINES_RUN_LOG
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_PIPELINES_RUN_LOG is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

-- The run log is mutable; stamp its inserting actor before the transaction commits.
CREATE TRIGGER trg_attribute_run_insert AFTER INSERT ON AUD_PIPELINES_RUN_LOG
BEGIN
    UPDATE AUD_PIPELINES_RUN_LOG
    SET STARTED_BY=COALESCE(NEW.STARTED_BY, etl_craft_actor()),
        STARTED_BY_KIND=COALESCE(NEW.STARTED_BY_KIND, etl_craft_actor_kind()),
        ENDED_BY=CASE
        WHEN NEW.END_DATE IS NOT NULL THEN COALESCE(NEW.ENDED_BY, etl_craft_actor())
        ELSE NEW.ENDED_BY END,
        ENDED_BY_KIND=CASE
        WHEN NEW.END_DATE IS NOT NULL THEN COALESCE(NEW.ENDED_BY_KIND, etl_craft_actor_kind())
        ELSE NEW.ENDED_BY_KIND END
    WHERE PIPELINE_RUN_ID=NEW.PIPELINE_RUN_ID;
END;

CREATE TRIGGER trg_run_definition_immutable
BEFORE UPDATE OF BUNDLE_ID, METADATA_VERSION, METADATA_SNAPSHOT
ON AUD_PIPELINES_RUN_LOG
WHEN OLD.METADATA_SNAPSHOT IS NOT NULL
    AND (NEW.BUNDLE_ID IS NOT OLD.BUNDLE_ID
        OR NEW.METADATA_VERSION IS NOT OLD.METADATA_VERSION
        OR NEW.METADATA_SNAPSHOT IS NOT OLD.METADATA_SNAPSHOT)
BEGIN SELECT RAISE(ABORT, 'run definition is immutable; start a new run'); END;

-- The label is set by the database when the row is inserted, so every insert path names a run.
CREATE TRIGGER trg_run_label_aud_pipelines_run_log AFTER INSERT ON AUD_PIPELINES_RUN_LOG
BEGIN
    UPDATE AUD_PIPELINES_RUN_LOG SET RUN_LABEL =
        (SELECT p.PIPELINE_CODE FROM CFG_PIPELINES p WHERE p.PIPELINE_ID = NEW.PIPELINE_ID)
        || '-' || substr(NEW.START_DATE, 1, 19) || '-' || NEW.PIPELINE_RUN_ID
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

CREATE TRIGGER trg_actor_guard_aud_business_rules_run_log_insert
BEFORE INSERT
ON AUD_BUSINESS_RULES_RUN_LOG
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_BUSINESS_RULES_RUN_LOG is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_business_rules_run_log_update
BEFORE UPDATE ON AUD_BUSINESS_RULES_RUN_LOG
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_BUSINESS_RULES_RUN_LOG is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_business_rules_run_log_delete
BEFORE DELETE ON AUD_BUSINESS_RULES_RUN_LOG
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_BUSINESS_RULES_RUN_LOG is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_business_rules_results_insert
BEFORE INSERT
ON AUD_BUSINESS_RULES_RESULTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_BUSINESS_RULES_RESULTS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_business_rules_results_update
BEFORE UPDATE ON AUD_BUSINESS_RULES_RESULTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_BUSINESS_RULES_RESULTS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_business_rules_results_delete
BEFORE DELETE ON AUD_BUSINESS_RULES_RESULTS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_BUSINESS_RULES_RESULTS is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_schedule_cursors_insert
BEFORE INSERT ON AUD_SCHEDULE_CURSORS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_SCHEDULE_CURSORS is written only by etl-craft; its controller records the schedule ticks it skips'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_schedule_cursors_update
BEFORE UPDATE ON AUD_SCHEDULE_CURSORS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_SCHEDULE_CURSORS is written only by etl-craft; its controller records the schedule ticks it skips'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_schedule_cursors_delete
BEFORE DELETE ON AUD_SCHEDULE_CURSORS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_SCHEDULE_CURSORS is written only by etl-craft; its controller records the schedule ticks it skips'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_offset_tracker_insert
BEFORE INSERT
ON AUD_TASK_OFFSET_TRACKER
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_OFFSET_TRACKER is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_offset_tracker_update
BEFORE UPDATE ON AUD_TASK_OFFSET_TRACKER
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_OFFSET_TRACKER is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_offset_tracker_delete
BEFORE DELETE ON AUD_TASK_OFFSET_TRACKER
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_OFFSET_TRACKER is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_column_lineage_insert BEFORE INSERT ON AUD_COLUMN_LINEAGE
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_COLUMN_LINEAGE is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_column_lineage_update BEFORE UPDATE ON AUD_COLUMN_LINEAGE
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_COLUMN_LINEAGE is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_column_lineage_delete BEFORE DELETE ON AUD_COLUMN_LINEAGE
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_COLUMN_LINEAGE is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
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

CREATE TRIGGER trg_actor_guard_aud_docs_publication_insert BEFORE INSERT ON AUD_DOCS_PUBLICATION
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_DOCS_PUBLICATION is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_docs_publication_update BEFORE UPDATE ON AUD_DOCS_PUBLICATION
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_DOCS_PUBLICATION is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_docs_publication_delete BEFORE DELETE ON AUD_DOCS_PUBLICATION
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_DOCS_PUBLICATION is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_documentation_insert BEFORE INSERT ON AUD_TASK_DOCUMENTATION
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_DOCUMENTATION is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_documentation_update BEFORE UPDATE ON AUD_TASK_DOCUMENTATION
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_DOCUMENTATION is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_task_documentation_delete BEFORE DELETE ON AUD_TASK_DOCUMENTATION
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_TASK_DOCUMENTATION is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_dependency_consumption_insert
BEFORE INSERT
ON AUD_DEPENDENCY_CONSUMPTION
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_DEPENDENCY_CONSUMPTION is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_dependency_consumption_update
BEFORE UPDATE ON AUD_DEPENDENCY_CONSUMPTION
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_DEPENDENCY_CONSUMPTION is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_DEPENDENCY_CONSUMPTION immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_dependency_consumption_delete
BEFORE DELETE ON AUD_DEPENDENCY_CONSUMPTION
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_DEPENDENCY_CONSUMPTION is written only by etl-craft; use etl-craft mark, cancel or run, or a project migration (etl-craft migrate)'
            ) END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_DEPENDENCY_CONSUMPTION immutable history; use a new action or etl-craft retention'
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
             AND NEW.PEAK_RSS_BYTES IS OLD.PEAK_RSS_BYTES AND NEW.CPU_SECONDS IS OLD.CPU_SECONDS
             AND NEW.FIRST_ERROR_OFFSET IS OLD.FIRST_ERROR_OFFSET
             AND NEW.FIRST_ERROR_LINE IS OLD.FIRST_ERROR_LINE
             AND NEW.LAST_ERROR_OFFSET IS OLD.LAST_ERROR_OFFSET
             AND NEW.LAST_ERROR_LINE IS OLD.LAST_ERROR_LINE)
            OR (NEW.LOG_PATH IS OLD.LOG_PATH
                AND ((OLD.PEAK_RSS_BYTES IS NULL AND OLD.CPU_SECONDS IS NULL)
                  OR (NEW.PEAK_RSS_BYTES IS OLD.PEAK_RSS_BYTES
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
                AND (NEW.PEAK_RSS_BYTES IS NOT OLD.PEAK_RSS_BYTES
                  OR NEW.CPU_SECONDS IS NOT OLD.CPU_SECONDS
                  OR NEW.FIRST_ERROR_OFFSET IS NOT OLD.FIRST_ERROR_OFFSET
                  OR NEW.LAST_ERROR_OFFSET IS NOT OLD.LAST_ERROR_OFFSET))
        )
        AND NEW.ATTEMPT_ID IS OLD.ATTEMPT_ID
        AND NEW.TASK_RUN_ID IS OLD.TASK_RUN_ID
        AND NEW.ATTEMPT_NUMBER IS OLD.ATTEMPT_NUMBER
        AND NEW.STATUS IS OLD.STATUS
        AND NEW.OWNER_ID IS OLD.OWNER_ID
        AND NEW.LEASE_EXPIRES_AT IS OLD.LEASE_EXPIRES_AT
        AND NEW.HEARTBEAT_AT IS OLD.HEARTBEAT_AT
        AND NEW.QUEUED_AT IS OLD.QUEUED_AT
        AND NEW.CLAIMED_AT IS OLD.CLAIMED_AT
        AND NEW.STARTED_AT IS OLD.STARTED_AT
        AND NEW.ENDED_AT IS OLD.ENDED_AT
        AND NEW.HOST IS OLD.HOST
        AND NEW.PID IS OLD.PID
        AND NEW.PROCESS_START IS OLD.PROCESS_START
        AND NEW.EXIT_CODE IS OLD.EXIT_CODE
        AND NEW.SOURCE_COUNT IS OLD.SOURCE_COUNT
        AND NEW.INSERT_COUNT IS OLD.INSERT_COUNT
        AND NEW.UPDATE_COUNT IS OLD.UPDATE_COUNT
        AND NEW.DELETE_COUNT IS OLD.DELETE_COUNT
        AND NEW.ROWS_WRITTEN IS OLD.ROWS_WRITTEN
        AND NEW.ERROR_MESSAGE IS OLD.ERROR_MESSAGE
        AND NEW.TASK_LOG IS OLD.TASK_LOG
        AND NEW.REQUESTED_BY IS OLD.REQUESTED_BY
        AND NEW.REQUESTED_BY_KIND IS OLD.REQUESTED_BY_KIND
        AND NEW.NOT_BEFORE IS OLD.NOT_BEFORE
        AND NEW.RETRYABLE IS OLD.RETRYABLE
        AND NEW.REJECT_COUNT IS OLD.REJECT_COUNT
        AND NEW.DUPLICATE_COUNT IS OLD.DUPLICATE_COUNT
        AND NEW.WATERMARK_FROM IS OLD.WATERMARK_FROM
        AND NEW.WATERMARK_TO IS OLD.WATERMARK_TO
        AND NEW.FAILURE_CLASS IS OLD.FAILURE_CLASS
        AND NEW.FAILURE_SOURCE IS OLD.FAILURE_SOURCE
        AND NEW.FAILURE_CODE IS OLD.FAILURE_CODE
        AND NEW.FIRST_ERROR_SEQUENCE IS OLD.FIRST_ERROR_SEQUENCE
        AND NEW.FIRST_ERROR_STEP IS OLD.FIRST_ERROR_STEP
        AND NEW.FIRST_ERROR_ERROR_CLASS IS OLD.FIRST_ERROR_ERROR_CLASS
        AND NEW.FIRST_ERROR_EXIT_CODE IS OLD.FIRST_ERROR_EXIT_CODE
        AND NEW.FIRST_ERROR_FAILURE_CLASS IS OLD.FIRST_ERROR_FAILURE_CLASS
        AND NEW.LAST_ERROR_SEQUENCE IS OLD.LAST_ERROR_SEQUENCE
        AND NEW.LAST_ERROR_STEP IS OLD.LAST_ERROR_STEP
        AND NEW.LAST_ERROR_ERROR_CLASS IS OLD.LAST_ERROR_ERROR_CLASS
        AND NEW.LAST_ERROR_EXIT_CODE IS OLD.LAST_ERROR_EXIT_CODE
        AND NEW.LAST_ERROR_FAILURE_CLASS IS OLD.LAST_ERROR_FAILURE_CLASS
        AND NEW.RETRY_ON IS OLD.RETRY_ON
        AND NEW.POOL IS OLD.POOL
        AND NEW.SLOT_KIND IS OLD.SLOT_KIND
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

CREATE TRIGGER trg_actor_guard_aud_controllers_insert BEFORE INSERT ON AUD_CONTROLLERS
WHEN etl_craft_actor() IS NULL OR etl_craft_actor() = ''
BEGIN
    SELECT RAISE(ABORT, 'AUD_CONTROLLERS is written only by etl-craft');
END;

CREATE TRIGGER trg_actor_guard_aud_controllers_update BEFORE UPDATE ON AUD_CONTROLLERS
WHEN etl_craft_actor() IS NULL OR etl_craft_actor() = ''
BEGIN
    SELECT RAISE(ABORT, 'AUD_CONTROLLERS is written only by etl-craft');
END;

CREATE TRIGGER trg_actor_guard_aud_controllers_delete BEFORE DELETE ON AUD_CONTROLLERS
WHEN etl_craft_actor() IS NULL OR etl_craft_actor() = ''
BEGIN
    SELECT RAISE(ABORT, 'AUD_CONTROLLERS is written only by etl-craft');
END;

CREATE TRIGGER trg_actor_guard_aud_gate_waits_insert BEFORE INSERT ON AUD_GATE_WAITS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'audit rows are written only by etl-craft; use etl-craft run, mark or cancel'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_gate_waits_update BEFORE UPDATE ON AUD_GATE_WAITS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'audit rows are written only by etl-craft; use etl-craft run, mark or cancel'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_gate_waits_delete BEFORE DELETE ON AUD_GATE_WAITS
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

CREATE TRIGGER trg_actor_guard_aud_event_files_insert BEFORE INSERT ON AUD_EVENT_FILES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_EVENT_FILES is written only by etl-craft') END;
END;

CREATE TRIGGER trg_actor_guard_aud_event_files_update BEFORE UPDATE ON AUD_EVENT_FILES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_EVENT_FILES is written only by etl-craft') END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_EVENT_FILES immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_event_files_delete BEFORE DELETE ON AUD_EVENT_FILES
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_EVENT_FILES is written only by etl-craft') END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_EVENT_FILES immutable history; use a new action or etl-craft retention'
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

CREATE TRIGGER trg_attempt_ack_update BEFORE UPDATE ON AUD_ATTEMPT_ACKNOWLEDGEMENTS
BEGIN SELECT RAISE(ABORT, 'attempt acknowledgement is immutable; record new evidence'); END;

CREATE TRIGGER trg_attempt_ack_delete BEFORE DELETE ON AUD_ATTEMPT_ACKNOWLEDGEMENTS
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
OR NEW.REQUESTED_BY_KIND IS NOT OLD.REQUESTED_BY_KIND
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

CREATE TRIGGER trg_actor_guard_aud_event_keys_insert BEFORE INSERT ON AUD_EVENT_KEYS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_EVENT_KEYS is written only by etl-craft') END;
END;

CREATE TRIGGER trg_actor_guard_aud_event_keys_update BEFORE UPDATE ON AUD_EVENT_KEYS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_EVENT_KEYS is written only by etl-craft') END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_EVENT_KEYS immutable history; use a new action or etl-craft retention'
            ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_event_keys_delete BEFORE DELETE ON AUD_EVENT_KEYS
BEGIN
    SELECT CASE
        WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
            'AUD_EVENT_KEYS is written only by etl-craft') END;
    SELECT CASE
        WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
            'AUD_EVENT_KEYS immutable history; use a new action or etl-craft retention'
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

CREATE TRIGGER trg_actor_guard_aud_connection_reservations_insert
BEFORE INSERT
ON AUD_CONNECTION_RESERVATIONS
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_CONNECTION_RESERVATIONS is written only by etl-craft'
        ) END; END;

CREATE TRIGGER trg_actor_guard_aud_connection_reservations_update
BEFORE UPDATE ON AUD_CONNECTION_RESERVATIONS
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_CONNECTION_RESERVATIONS is written only by etl-craft'
        ) END; END;

CREATE TRIGGER trg_actor_guard_aud_connection_reservations_delete
BEFORE DELETE ON AUD_CONNECTION_RESERVATIONS
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_CONNECTION_RESERVATIONS is written only by etl-craft'
        ) END;
SELECT RAISE(ABORT, 'AUD_CONNECTION_RESERVATIONS retains process history' ); END;

CREATE TRIGGER trg_actor_guard_aud_retention_files_insert BEFORE INSERT ON AUD_RETENTION_FILES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_RETENTION_FILES is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_aud_retention_files_update BEFORE UPDATE ON AUD_RETENTION_FILES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_RETENTION_FILES is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_aud_retention_files_delete BEFORE DELETE ON AUD_RETENTION_FILES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_RETENTION_FILES is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_aud_retention_ticks_insert BEFORE INSERT ON AUD_RETENTION_TICKS
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_RETENTION_TICKS is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_aud_retention_ticks_update BEFORE UPDATE ON AUD_RETENTION_TICKS
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_RETENTION_TICKS is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_aud_retention_ticks_delete BEFORE DELETE ON AUD_RETENTION_TICKS
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_RETENTION_TICKS is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_aud_engine_identity_insert BEFORE INSERT ON AUD_ENGINE_IDENTITY
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_ENGINE_IDENTITY is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_aud_engine_identity_update BEFORE UPDATE ON AUD_ENGINE_IDENTITY
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_ENGINE_IDENTITY is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_aud_engine_identity_delete BEFORE DELETE ON AUD_ENGINE_IDENTITY
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_ENGINE_IDENTITY is written only by etl-craft') END; END;

CREATE TRIGGER trg_actor_guard_aud_retention_archives_insert BEFORE INSERT ON AUD_RETENTION_ARCHIVES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_RETENTION_ARCHIVES is written only by etl-craft'
        ) END; END;

CREATE TRIGGER trg_actor_guard_aud_retention_archives_update BEFORE UPDATE ON AUD_RETENTION_ARCHIVES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_RETENTION_ARCHIVES is written only by etl-craft'
        ) END; END;

CREATE TRIGGER trg_actor_guard_aud_retention_archives_delete BEFORE DELETE ON AUD_RETENTION_ARCHIVES
BEGIN
SELECT CASE
    WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
        'AUD_RETENTION_ARCHIVES is written only by etl-craft'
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

CREATE TRIGGER trg_actor_guard_aud_team_tables_insert BEFORE INSERT ON AUD_TEAM_TABLES
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_TEAM_TABLES is written only by etl-craft migrate'
         ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_team_tables_update BEFORE UPDATE ON AUD_TEAM_TABLES
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_TEAM_TABLES is written only by etl-craft migrate'
         ) END;
 SELECT CASE
     WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
         'AUD_TEAM_TABLES is append-only: a team table keeps the project that claimed it'
         ) END;
END;

CREATE TRIGGER trg_actor_guard_aud_team_tables_delete BEFORE DELETE ON AUD_TEAM_TABLES
BEGIN
 SELECT CASE
     WHEN etl_craft_actor() IS NULL THEN RAISE(ABORT,
         'AUD_TEAM_TABLES is written only by etl-craft migrate'
         ) END;
 SELECT CASE
     WHEN etl_craft_purpose() <> 'retention' THEN RAISE(ABORT,
         'AUD_TEAM_TABLES is append-only: a team table keeps the project that claimed it'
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
         AND NEW.WRITE_ACTION IS OLD.WRITE_ACTION
         AND NEW.KEY_CHECK IS OLD.KEY_CHECK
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
 SELECT CASE WHEN (COALESCE((SELECT MIN(KEY_CHECK)
 FROM AUD_PROTECTION_EVENTS
 WHERE PROJECT_ID=NEW.PROJECT_ID)<>NEW.KEY_CHECK, FALSE)
 OR COALESCE((SELECT MIN(KEY_CHECK)
 FROM AUD_ERASURE_SUBJECTS
 WHERE PROJECT_ID=NEW.PROJECT_ID)<>NEW.KEY_CHECK, FALSE)) THEN RAISE(ABORT,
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
 SELECT CASE WHEN (COALESCE((SELECT MIN(KEY_CHECK)
 FROM AUD_PROTECTION_EVENTS
 WHERE PROJECT_ID=NEW.PROJECT_ID)<>NEW.KEY_CHECK, FALSE)
 OR COALESCE((SELECT MIN(KEY_CHECK)
 FROM AUD_ERASURE_SUBJECTS
 WHERE PROJECT_ID=NEW.PROJECT_ID)<>NEW.KEY_CHECK, FALSE)) THEN RAISE(ABORT,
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

CREATE TRIGGER trg_cfg_access_bindings_no_delete BEFORE DELETE ON CFG_ACCESS_BINDINGS
BEGIN SELECT RAISE(ABORT, 'CFG_ACCESS_BINDINGS: use ACTIVE_FLAG=N instead of deleting'); END;
