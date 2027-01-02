-- etl-craft Engine DB schema for PostgreSQL.
--
-- `etl-craft init-db` applies this file to an empty database in one transaction; `migrate`
-- carries an existing database forward with the files in migrations/. The SQLite schema beside
-- it defines the same tables and columns, so every Engine DB query reads the same shape.
--
-- CFG_ tables hold what to run, written by the team and reviewed like code. AUD_ tables record
-- what happened and SYS_ tables what the engine needs to work; only the engine writes them. Every
-- CFG_ row carries ACTIVE_FLAG; rows are retired by
-- setting it to 'N', never deleted, and each code is unique among active rows only.
--
-- The CFG_ change-history triggers and the AUD_METADATA_CHANGES view over the history tables are
-- installed by the dialect's refresh_metadata_triggers, which every schema install and migration
-- runs, from the tables' current columns. Only the package config tables listed in
-- dialects/engine/tables.py receive metadata guards. Other CFG_ tables are team-owned; AUD_
-- remains reserved for package audit records.
--
-- Layout: each table, in reference order, with its comment and indexes; references that
-- close a cycle; functions; built-in rows; then triggers, grouped by table.

CREATE SEQUENCE etl_craft_change_id;

-- Groups of agents that tasks can be sent to.
CREATE TABLE CFG_POOLS (
    POOL_NAME   VARCHAR NOT NULL PRIMARY KEY,
    DESCRIPTION VARCHAR,
    ACTIVE_FLAG VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY  VARCHAR NOT NULL DEFAULT (current_setting('etl_craft.actor', true)),
    CREATED_AT  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UPDATED_BY  VARCHAR NOT NULL DEFAULT (current_setting('etl_craft.actor', true)),
    UPDATED_AT  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Projects and their settings; each pipeline belongs to one.
CREATE TABLE CFG_PROJECTS (
    PROJECT_ID                  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    PROJECT_CODE                VARCHAR NOT NULL,
    PROJECT_NAME                VARCHAR NOT NULL,
    TIMEZONE                    VARCHAR NOT NULL DEFAULT 'UTC',
    DEFAULT_POOL                VARCHAR NOT NULL REFERENCES CFG_POOLS(POOL_NAME),
    MAX_RUNNING_TASKS           INTEGER NOT NULL DEFAULT 8 CHECK (MAX_RUNNING_TASKS > 0),
    ACTIVE_FLAG                 VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY                  VARCHAR NOT NULL,
    CREATED_AT                  TIMESTAMPTZ NOT NULL,
    UPDATED_BY                  VARCHAR NOT NULL,
    UPDATED_AT                  TIMESTAMPTZ NOT NULL,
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
        CHECK (ALLOWED_AUTO_RESTARTS ~ '^[A-Z]+(\|[A-Z]+)*$'),
    CONSTRAINT ck_projects_code CHECK (PROJECT_CODE ~ '^[A-Za-z][A-Za-z0-9_]{0,127}$')
);

CREATE UNIQUE INDEX ux_projects_code_identity ON CFG_PROJECTS (PROJECT_CODE);

-- A project's business calendars: weekend days and holidays its pipelines' schedules skip or move
-- past.
CREATE TABLE CFG_CALENDARS (
    CALENDAR_ID   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    PROJECT_ID    BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    CALENDAR_CODE VARCHAR NOT NULL,
    CALENDAR_NAME VARCHAR,
    WEEKEND_DAYS  VARCHAR,
    ACTIVE_FLAG   VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY    VARCHAR NOT NULL,
    CREATED_AT    TIMESTAMPTZ NOT NULL,
    UPDATED_BY    VARCHAR NOT NULL,
    UPDATED_AT    TIMESTAMPTZ NOT NULL,
    CONSTRAINT ck_calendars_active CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_calendars_code CHECK (length(CALENDAR_CODE) > 0)
);

CREATE UNIQUE INDEX ux_calendars_code ON CFG_CALENDARS (PROJECT_ID, CALENDAR_CODE);

-- One row per pipeline: its code, schedule, SLA, refresh type and generated-DAG settings.
CREATE TABLE CFG_PIPELINES (
    PIPELINE_ID                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    PIPELINE_CODE               VARCHAR NOT NULL,
    PIPELINE_NAME               VARCHAR NOT NULL,
    DESCRIPTION                 VARCHAR,
    RUN_SCHEDULE                VARCHAR,
    SLA_HOURS                   NUMERIC,
    REFRESH_TYPE                VARCHAR NOT NULL,
    ACTIVE_FLAG                 VARCHAR NOT NULL DEFAULT 'Y',
    PIPELINE_PARAMETERS         JSONB,
    CREATED_BY                  VARCHAR NOT NULL,
    CREATED_AT                  TIMESTAMPTZ NOT NULL,
    UPDATED_BY                  VARCHAR NOT NULL,
    UPDATED_AT                  TIMESTAMPTZ NOT NULL,
    SCHEDULE_TIMEZONE           VARCHAR,
    CATCHUP_FLAG                VARCHAR NOT NULL DEFAULT 'N'
        CONSTRAINT ck_schedule_catchup
        CHECK (CATCHUP_FLAG IN ('Y', 'N')),
    MAX_CATCHUP_RUNS            INTEGER NOT NULL DEFAULT 1
        CONSTRAINT ck_schedule_catchup_runs
        CHECK (MAX_CATCHUP_RUNS > 0),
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
        CHECK (AUTO_RESTART_CONDITION ~ '^[A-Z]+(\|[A-Z]+)*$'),
    -- TASK (or NULL) commits each source position when its task succeeds; RUN holds them until
    -- the run ends SUCCESS or SKIPPED. validate refuses any other value.
    COMMIT_POSITIONS            VARCHAR NOT NULL DEFAULT 'TASK'
        CHECK (COMMIT_POSITIONS IN ('TASK', 'RUN')),
    CONSTRAINT ck_pipelines_code CHECK (PIPELINE_CODE ~ '^[A-Za-z][A-Za-z0-9_]{0,127}$'),
    CONSTRAINT ck_pipelines_refresh_type CHECK (REFRESH_TYPE IN ('FULL', 'INCREMENTAL')),
    CONSTRAINT ck_pipelines_active_flag CHECK (ACTIVE_FLAG IN ('Y', 'N'))
);

COMMENT
ON TABLE CFG_PIPELINES IS
    'One row per pipeline. PIPELINE_CODE is the key the command line uses; REFRESH_TYPE decides whether $$pipeline_run_id_filter reads the run or all rows.'
    ;
CREATE UNIQUE INDEX ux_pipelines_code_identity ON CFG_PIPELINES (PROJECT_ID,PIPELINE_CODE);
CREATE INDEX ix_pipelines_calendar ON CFG_PIPELINES (CALENDAR_ID) WHERE CALENDAR_ID IS NOT NULL;
CREATE INDEX ix_pipelines_stewardable
ON CFG_PIPELINES(PROJECT_ID, PIPELINE_CODE)
WHERE STEWARDABLE_FLAG='Y' AND ACTIVE_FLAG='Y';

-- The pipelines each pipeline's start condition names, one per row.
CREATE TABLE CFG_PIPELINE_DEPENDENCIES (
    PIPELINE_DEPENDENCY_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    PIPELINE_ID            BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    DEPENDS_ON_PIPELINE_ID BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    ACTIVE_FLAG            VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY             VARCHAR NOT NULL,
    CREATED_AT             TIMESTAMPTZ NOT NULL,
    UPDATED_BY             VARCHAR NOT NULL,
    UPDATED_AT             TIMESTAMPTZ NOT NULL,
    CONSTRAINT ck_pipedep_active_flag CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_pipedep_no_self_dep CHECK (PIPELINE_ID <> DEPENDS_ON_PIPELINE_ID)
);

COMMENT
ON TABLE CFG_PIPELINE_DEPENDENCIES IS
    'The pipelines a start condition names, derived by deploy and re-parse.'
    ;
CREATE UNIQUE INDEX ux_pipedep_edge_identity
ON CFG_PIPELINE_DEPENDENCIES (PIPELINE_ID, DEPENDS_ON_PIPELINE_ID);
CREATE INDEX ix_pipedep_depends_on ON CFG_PIPELINE_DEPENDENCIES (DEPENDS_ON_PIPELINE_ID);

-- The warehouse tables and views a project uses, and what it declares about each. The warehouse
-- decides their real structure.
CREATE TABLE CFG_TABLES (
    TABLE_ID                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    CATALOG_NAME            VARCHAR,
    SCHEMA_NAME             VARCHAR NOT NULL,
    TABLE_NAME              VARCHAR NOT NULL,
    OBJECT_TYPE             VARCHAR,
    ACTIVE_FLAG             VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY              VARCHAR NOT NULL,
    CREATED_AT              TIMESTAMPTZ NOT NULL,
    UPDATED_BY              VARCHAR NOT NULL,
    UPDATED_AT              TIMESTAMPTZ NOT NULL,
    PROJECT_ID              BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    -- Per-target auxiliary retention leaves business rows outside purge.
    REJECT_RETENTION_DAYS   INTEGER CHECK (REJECT_RETENTION_DAYS BETWEEN 1 AND 36500),
    SNAPSHOT_RETENTION_DAYS INTEGER CHECK (SNAPSHOT_RETENTION_DAYS BETWEEN 7 AND 36500),
    ORPHAN_RETENTION_DAYS   INTEGER CHECK (ORPHAN_RETENTION_DAYS BETWEEN 7 AND 36500),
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
    TASK_ID            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    TASK_CODE          VARCHAR NOT NULL,
    PIPELINE_ID        BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    TASK_TYPE          VARCHAR NOT NULL,
    RUN_CONDITION      VARCHAR,
    ACTIVE_FLAG        VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY         VARCHAR NOT NULL,
    CREATED_AT         TIMESTAMPTZ NOT NULL,
    UPDATED_BY         VARCHAR NOT NULL,
    UPDATED_AT         TIMESTAMPTZ NOT NULL,
    TARGET_TABLE_ID    BIGINT,
    TARGET_ACTIVE_FLAG VARCHAR NOT NULL DEFAULT 'Y'
        CONSTRAINT ck_tasks_target_active
        CHECK (TARGET_ACTIVE_FLAG IN ('Y', 'N')),
    CONSTRAINT ck_tasks_code CHECK (TASK_CODE ~ '^[A-Za-z][A-Za-z0-9_]{0,127}$'),
    CONSTRAINT ck_tasks_task_type
        CHECK (TASK_TYPE IN ('PYTHON',
            'SQL',
            'SQL_SCRIPT',
            'BUSINESS_RULES',
            'ALERT',
            'EVENT_WAIT',
            'RUN_PIPELINE',
            'FILE_VALIDATION')),
    CONSTRAINT ck_tasks_active_flag CHECK (ACTIVE_FLAG IN ('Y','N')),
    FOREIGN KEY (TARGET_TABLE_ID) REFERENCES CFG_TABLES(TABLE_ID)
);

COMMENT
ON TABLE CFG_TASKS IS
    'One row per task. TASK_TYPE runs it; its settings are CFG_TASK_PARAMETERS rows.'
    ;
COMMENT
ON COLUMN CFG_TASKS.RUN_CONDITION IS
    'When the task starts: a condition over the facts of the tasks it names, such as load.SUCCESS AND load.REJECTED = 0. NULL starts it when its run starts.'
    ;
CREATE INDEX ix_tasks_target ON CFG_TASKS (TARGET_TABLE_ID) WHERE TARGET_TABLE_ID IS NOT NULL;
CREATE UNIQUE INDEX ux_tasks_code_identity ON CFG_TASKS (PIPELINE_ID, TASK_CODE);

-- The tasks each task's run condition names, in its own pipeline or, with DEPENDS_ON_PIPELINE_ID,
-- in another.
CREATE TABLE CFG_TASK_DEPENDENCIES (
    TASK_DEPENDENCY_ID     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    PIPELINE_ID            BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    TASK_ID                BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    DEPENDS_ON_PIPELINE_ID BIGINT REFERENCES CFG_PIPELINES(PIPELINE_ID),
    DEPENDS_ON_TASK_ID     BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    ACTIVE_FLAG            VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY             VARCHAR NOT NULL,
    CREATED_AT             TIMESTAMPTZ NOT NULL,
    UPDATED_BY             VARCHAR NOT NULL,
    UPDATED_AT             TIMESTAMPTZ NOT NULL,
    CONSTRAINT ck_taskdep_active_flag CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_taskdep_no_self_dep
        CHECK (NOT (TASK_ID = DEPENDS_ON_TASK_ID AND PIPELINE_ID = DEPENDS_ON_PIPELINE_ID))
);

COMMENT
ON TABLE CFG_TASK_DEPENDENCIES IS
    'The tasks each task''s RUN_CONDITION names, derived by deploy and re-parse; teams do not write it.'
    ;
CREATE UNIQUE INDEX ux_taskdep_edge_identity ON CFG_TASK_DEPENDENCIES (TASK_ID, DEPENDS_ON_TASK_ID);
CREATE INDEX ix_taskdep_depends_on ON CFG_TASK_DEPENDENCIES (DEPENDS_ON_TASK_ID);

-- A task's settings, as name and value rows; each handler reads its own names.
CREATE TABLE CFG_TASK_PARAMETERS (
    TASK_PARAMETER_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    TASK_ID           BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    PARAMETER_NAME    VARCHAR NOT NULL,
    PARAMETER_VALUE   VARCHAR,
    ACTIVE_FLAG       VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY        VARCHAR NOT NULL,
    CREATED_AT        TIMESTAMPTZ NOT NULL,
    UPDATED_BY        VARCHAR NOT NULL,
    UPDATED_AT        TIMESTAMPTZ NOT NULL,
    CONSTRAINT ck_taskparameters_target CHECK (upper(trim(PARAMETER_NAME)) <> 'TARGET_OBJECT'),
    CONSTRAINT ck_taskparameters_active_flag CHECK (ACTIVE_FLAG IN ('Y','N'))
);

COMMENT
ON TABLE CFG_TASK_PARAMETERS IS
    'A task''s settings as name and value pairs (SQL_ACTION, SELECT_QUERY, ...); TARGET_OBJECT is derived from the task table reference. Which names each handler reads is documented in the task parameter reference.'
    ;
CREATE UNIQUE INDEX ux_taskparameters_name_identity
ON CFG_TASK_PARAMETERS (TASK_ID, PARAMETER_NAME);

-- A BUSINESS_RULES task's rules: a correlated SELECT that finds rows of the referenced target that
-- break it, and what a failing row gets flagged as.
CREATE TABLE CFG_BUSINESS_RULES (
    BUSINESS_RULE_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    RULE_NAME        VARCHAR NOT NULL,
    PIPELINE_ID      BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    TASK_ID          BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    RULE_SQL         VARCHAR NOT NULL,
    RULE_TYPE        VARCHAR NOT NULL,
    RULE_KEY_COLUMN  VARCHAR,
    WAVE_NUMBER      BIGINT NOT NULL,
    ACTIVE_FLAG      VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY       VARCHAR NOT NULL,
    CREATED_AT       TIMESTAMPTZ NOT NULL,
    UPDATED_BY       VARCHAR NOT NULL,
    UPDATED_AT       TIMESTAMPTZ NOT NULL,
    TARGET_TABLE_ID  BIGINT NOT NULL,
    RULE_LEVEL       VARCHAR NOT NULL DEFAULT 'ROW',
    CONSTRAINT ck_br_level CHECK (RULE_LEVEL IN ('ROW','TABLE')),
    CONSTRAINT ck_br_level_key
        CHECK ((RULE_LEVEL='ROW' AND NULLIF(trim(RULE_KEY_COLUMN),
            '') IS NOT NULL)
                OR (RULE_LEVEL='TABLE'
                    AND (RULE_KEY_COLUMN IS NULL OR RULE_KEY_COLUMN='')
                    AND RULE_TYPE<>'INCOMPLETE')),
    CONSTRAINT ck_br_type CHECK (RULE_TYPE IN ('INCOMPLETE','REJECT','REPORT')),
    CONSTRAINT ck_br_active_flag CHECK (ACTIVE_FLAG IN ('Y','N')),
    FOREIGN KEY (TARGET_TABLE_ID) REFERENCES CFG_TABLES(TABLE_ID)
);

COMMENT
ON TABLE CFG_BUSINESS_RULES IS
    'Checks a BUSINESS_RULES task runs against a warehouse table. ROW rules return target keys; TABLE rules record one PASSED/OBSERVED/DETAIL result.'
    ;
CREATE UNIQUE INDEX ux_br_name_identity ON CFG_BUSINESS_RULES (TASK_ID, RULE_NAME);
CREATE INDEX ix_br_pipeline ON CFG_BUSINESS_RULES (PIPELINE_ID);

-- Every published version of a project, and where its files are stored.
CREATE TABLE AUD_PROJECT_BUNDLES (
    BUNDLE_ID                 VARCHAR PRIMARY KEY,
    MANIFEST                  VARCHAR NOT NULL,
    CREATED_BY                VARCHAR NOT NULL,
    CREATED_AT                TIMESTAMPTZ NOT NULL,
    PROJECT_ID                BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID) DEFAULT 1,
    CONNECTIONS_SHA256        VARCHAR NOT NULL DEFAULT repeat('0',64),
    CONNECTIONS_APPROVED_FLAG VARCHAR NOT NULL DEFAULT 'N'
        CHECK (CONNECTIONS_APPROVED_FLAG IN ('Y', 'N')),
    MAX_WAREHOUSE_QUERIES     INTEGER
        CHECK (MAX_WAREHOUSE_QUERIES IS NULL OR MAX_WAREHOUSE_QUERIES > 0),
    PUBLISHED_PART            VARCHAR NOT NULL DEFAULT 'BOTH'
        CHECK (PUBLISHED_PART IN ('BOTH', 'CODE', 'CONNECTOR'))
);

CREATE INDEX ix_project_bundles_latest
ON AUD_PROJECT_BUNDLES (PROJECT_ID, CREATED_AT DESC, BUNDLE_ID DESC);
CREATE INDEX ix_project_bundle_objects
ON AUD_PROJECT_BUNDLES
USING GIN (jsonb_path_query_array(MANIFEST::jsonb, '$.files.*') jsonb_path_ops);
CREATE INDEX ix_project_bundle_age ON AUD_PROJECT_BUNDLES(PROJECT_ID,CREATED_AT,BUNDLE_ID);

-- One row per task per run, updated by each attempt: the latest attempt's status, counts,
-- message and log tail.
CREATE TABLE AUD_TASK_RUNS (
    TASK_RUN_ID        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    TASK_ID            BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    PIPELINE_RUN_ID    BIGINT NOT NULL,
    STARTED_AT         TIMESTAMPTZ NOT NULL DEFAULT now(),
    ENDED_AT           TIMESTAMPTZ,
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
    ROW_CHANGED_AT     TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    DUPLICATE_COUNT    BIGINT,
    TASK_RUN_LABEL     VARCHAR NOT NULL DEFAULT '',
    CONSTRAINT ck_task_run_status
        CHECK (STATUS IN ('IN_PROGRESS', 'SUCCESS', 'FAILED', 'SKIPPED', 'CANCELLED'))
);

COMMENT
ON TABLE AUD_TASK_RUNS IS
    'One row per task per pipeline run. A retry updates the row and counts the attempt in ATTEMPT_COUNT; a task already SUCCESS or SKIPPED is not run again.'
    ;
CREATE UNIQUE INDEX ux_task_run_one_per_pipeline_run ON AUD_TASK_RUNS (TASK_ID, PIPELINE_RUN_ID);
CREATE INDEX ix_task_run_pipeline_run ON AUD_TASK_RUNS (PIPELINE_RUN_ID);
CREATE INDEX ix_catalog_task_runs ON AUD_TASK_RUNS (TASK_ID, TASK_RUN_ID DESC);

-- One row per pipeline run: its status, when it ran, whether it met its SLA, the date it ran
-- as of (RUN_DATE, the SQL tasks' $$run_date), and whether it was part of a backfill.
CREATE TABLE AUD_PIPELINE_RUNS (
    PIPELINE_RUN_ID          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    PIPELINE_ID              BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    STARTED_AT               TIMESTAMPTZ NOT NULL DEFAULT now(),
    ENDED_AT                 TIMESTAMPTZ,
    STATUS                   VARCHAR NOT NULL,
    SLA_STATUS               VARCHAR,
    RUN_DATE                 DATE,
    BACKFILL_FLAG            VARCHAR NOT NULL DEFAULT 'N',
    RUN_KEY                  VARCHAR NOT NULL DEFAULT ('manual:' || gen_random_uuid()::text),
    TRIGGER_TYPE             VARCHAR NOT NULL DEFAULT 'MANUAL',
    LEASE_OWNER_ID           VARCHAR,
    LEASE_EXPIRES_AT         TIMESTAMPTZ,
    OUTPUT_REVISION          INTEGER NOT NULL DEFAULT 1,
    STARTED_BY               VARCHAR DEFAULT current_setting('etl_craft.actor', true),
    STARTED_BY_TYPE          VARCHAR DEFAULT current_setting('etl_craft.actor_kind', true)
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
    TRIGGERED_BY_TASK_RUN_ID BIGINT,
    SSO_GROUP_IDS            VARCHAR NOT NULL DEFAULT '[]',
    BUNDLE_ID                VARCHAR REFERENCES AUD_PROJECT_BUNDLES(BUNDLE_ID),
    METADATA_VERSION         VARCHAR,
    METADATA_SNAPSHOT        VARCHAR,
    ROW_CHANGED_AT           TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    SLA_BREACHED_AT          TIMESTAMP WITH TIME ZONE,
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
    CONSTRAINT ck_pipeline_run_sla_status CHECK (SLA_STATUS IN ('MET','BREACHED')),
    CONSTRAINT fk_run_trigger_task
        FOREIGN KEY (TRIGGERED_BY_TASK_RUN_ID)
        REFERENCES AUD_TASK_RUNS(TASK_RUN_ID)
);

COMMENT
ON TABLE AUD_PIPELINE_RUNS IS
    'One row per pipeline run. Tasks never receive pipeline_run_id; each resolves the pipeline''s one IN_PROGRESS run here.'
    ;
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
ON AUD_PIPELINE_RUNS (RUN_KEY COLLATE "C")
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
    INTERVENTION_ID   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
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
    REQUESTED_AT      TIMESTAMPTZ NOT NULL DEFAULT now(),
    REQUESTED_BY_TYPE VARCHAR DEFAULT current_setting('etl_craft.actor_kind', true)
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
    PIPELINE_PAUSE_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    PIPELINE_ID       BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    PAUSED_AT         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PAUSED_BY         VARCHAR NOT NULL,
    REASON            VARCHAR NOT NULL,
    RESUMED_AT        TIMESTAMPTZ,
    RESUMED_BY        VARCHAR,
    RESUME_REASON     VARCHAR,
    PAUSED_BY_TYPE    VARCHAR DEFAULT current_setting('etl_craft.actor_kind', true)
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
    ROW_CHANGED_AT    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    TASK_ID           BIGINT REFERENCES CFG_TASKS(TASK_ID),
    OUTCOME           VARCHAR
        CHECK (OUTCOME IS NULL OR (OUTCOME IN ('SUCCESS',
            'FAILED',
            'SKIPPED') AND TASK_ID IS NOT NULL)),
    EXPIRES_AT        TIMESTAMPTZ,
    ACTIVE_RUNS       VARCHAR,
    CONSTRAINT ck_pause_scope
        CHECK ( (TASK_ID IS NULL
            AND OUTCOME IS NULL
            AND ACTIVE_RUNS IS NOT NULL
            AND ACTIVE_RUNS IN ('DRAIN',
            'FINISH'))
                OR (TASK_ID IS NOT NULL
                    AND ACTIVE_RUNS IS NULL
                    AND OUTCOME IS NOT NULL
                    AND OUTCOME IN ('SUCCESS',
            'FAILED',
            'SKIPPED')) )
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
    BUSINESS_RULE_RUN_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    BUSINESS_RULE_ID     BIGINT NOT NULL REFERENCES CFG_BUSINESS_RULES(BUSINESS_RULE_ID),
    TASK_RUN_ID          BIGINT NOT NULL REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    STARTED_AT           TIMESTAMPTZ NOT NULL DEFAULT now(),
    ENDED_AT             TIMESTAMPTZ,
    STATUS               VARCHAR NOT NULL,
    ROW_CHANGED_AT       TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PASSED_FLAG          VARCHAR CHECK (PASSED_FLAG IN ('Y','N')),
    OBSERVED             VARCHAR CHECK (length(OBSERVED)<=4096),
    DETAIL               VARCHAR CHECK (length(DETAIL)<=4096),
    CONSTRAINT ck_br_run_status CHECK (STATUS IN ('IN_PROGRESS','SUCCESS','FAILED','SKIPPED'))
);

COMMENT
ON TABLE AUD_BUSINESS_RULE_RUNS IS
    'Whether each business rule ran, per task run, with TABLE evidence in PASSED_FLAG/OBSERVED/DETAIL. ROW flags are in AUD_BUSINESS_RULE_FLAGS.'
    ;
CREATE UNIQUE INDEX ux_br_run_one_per_task_run
ON AUD_BUSINESS_RULE_RUNS (BUSINESS_RULE_ID, TASK_RUN_ID);
CREATE INDEX ix_rule_runs_task_run ON AUD_BUSINESS_RULE_RUNS (TASK_RUN_ID);
CREATE INDEX ix_rule_runs_in_progress
ON AUD_BUSINESS_RULE_RUNS (TASK_RUN_ID)
WHERE STATUS='IN_PROGRESS';

-- The rows each rule flagged, by key; a flag is cleared (ACTIVE_FLAG 'N') once its row passes.
CREATE TABLE AUD_BUSINESS_RULE_FLAGS (
    BUSINESS_RULE_FLAG_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    BUSINESS_RULE_RUN_ID  BIGINT NOT NULL
        REFERENCES AUD_BUSINESS_RULE_RUNS(BUSINESS_RULE_RUN_ID),
    BUSINESS_RULE_ID      BIGINT NOT NULL REFERENCES CFG_BUSINESS_RULES(BUSINESS_RULE_ID),
    FLAGGED_KEY           VARCHAR NOT NULL,
    STATUS                VARCHAR NOT NULL,
    ACTIVE_FLAG           VARCHAR NOT NULL DEFAULT 'Y',
    STARTED_AT            TIMESTAMPTZ NOT NULL DEFAULT now(),
    ENDED_AT              TIMESTAMPTZ,
    TARGET_CATALOG_NAME   VARCHAR,
    TARGET_SCHEMA_NAME    VARCHAR NOT NULL,
    TARGET_TABLE_NAME     VARCHAR NOT NULL,
    ROW_CHANGED_AT        TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_brresults_status CHECK (STATUS IN ('INCOMPLETE','REJECT','REPORT')),
    CONSTRAINT ck_brresults_active_flag CHECK (ACTIVE_FLAG IN ('Y','N'))
);

COMMENT
ON TABLE AUD_BUSINESS_RULE_FLAGS IS
    'One row per record a business rule flagged. A record that passes on a later run is cleared: ACTIVE_FLAG = ''N'' and ENDED_AT set.'
    ;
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
    OFFSET_SAVED_AT     TIMESTAMPTZ NOT NULL DEFAULT now(),
    ROW_CHANGED_AT      TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PENDING_TASK_RUN_ID BIGINT REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    PENDING_UPPER_BOUND TIMESTAMPTZ
        CONSTRAINT ck_offset_pending
        CHECK ( (PENDING_TASK_RUN_ID IS NULL AND PENDING_UPPER_BOUND IS NULL)
            OR (PENDING_TASK_RUN_ID IS NOT NULL
                AND PENDING_UPPER_BOUND IS NOT NULL
                AND OFFSET_TYPE='TIMESTAMP') ),
    CONSTRAINT ck_offset_type CHECK (OFFSET_TYPE IN ('NUMBER','TEXT','TIMESTAMP','PARTITIONS'))
);

COMMENT
ON TABLE SYS_TASK_OFFSETS IS
    'The watermark an incremental Python script reads and advances.'
    ;
CREATE INDEX ix_offset_pending_owner
ON SYS_TASK_OFFSETS (PENDING_TASK_RUN_ID)
WHERE PENDING_TASK_RUN_ID IS NOT NULL;
CREATE INDEX ix_offset_clock ON SYS_TASK_OFFSETS (OFFSET_SAVED_AT);
CREATE INDEX ix_offset_pending_clock ON SYS_TASK_OFFSETS (PENDING_UPPER_BOUND);

-- The last schedule tick a pipeline skipped because its run was still active: no run row is kept.
CREATE TABLE SYS_SCHEDULE_CURSORS (
    PIPELINE_ID    BIGINT PRIMARY KEY REFERENCES CFG_PIPELINES(PIPELINE_ID),
    LAST_TICK_KEY  VARCHAR NOT NULL,
    ROW_CHANGED_AT TIMESTAMPTZ NOT NULL
);

COMMENT
ON TABLE SYS_SCHEDULE_CURSORS IS
    'The last schedule tick the controller handled without starting a run (its run was still active).'
    ;

-- Column lineage traced from each SQL task's SELECT, stored by a hash of what it depends on.
CREATE TABLE SYS_LINEAGE_CACHE (
    COLUMN_LINEAGE_ID   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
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
    COMPUTED_AT         TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT
ON TABLE SYS_LINEAGE_CACHE IS
    'Derived SQL task lineage cache keyed by SQL, parser version and source schemas.'
    ;
CREATE INDEX ix_column_lineage_task ON SYS_LINEAGE_CACHE (TASK_ID, SOURCE_SQL_HASH);
CREATE INDEX ix_column_lineage_target
ON SYS_LINEAGE_CACHE (TARGET_CATALOG_NAME, TARGET_SCHEMA_NAME, TARGET_TABLE_NAME, TARGET_COLUMN);
CREATE INDEX ix_column_lineage_source
ON SYS_LINEAGE_CACHE (SOURCE_CATALOG_NAME, SOURCE_SCHEMA_NAME, SOURCE_TABLE_NAME, SOURCE_COLUMN);

-- Every version of a table's lineage, and when it applied.
CREATE TABLE AUD_LINEAGE_VERSIONS (
    LINEAGE_VERSION_ID  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    TARGET_CATALOG_NAME VARCHAR,
    TARGET_SCHEMA_NAME  VARCHAR NOT NULL,
    TARGET_TABLE_NAME   VARCHAR NOT NULL,
    VERSION_NUMBER      INTEGER NOT NULL CHECK (VERSION_NUMBER > 0),
    EDGES_HASH          VARCHAR NOT NULL,
    VALID_FROM          TIMESTAMPTZ NOT NULL,
    VALID_TO            TIMESTAMPTZ NOT NULL,
    CURRENT_FLAG        VARCHAR NOT NULL CHECK (CURRENT_FLAG IN ('Y','N')),
    PROJECT_ID          BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    ROW_CHANGED_AT      TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (VALID_TO >= VALID_FROM)
);

COMMENT
ON TABLE AUD_LINEAGE_VERSIONS IS
    'Append-only per-target table lineage versions and validity intervals.'
    ;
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
    LINEAGE_VERSION_EDGE_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    LINEAGE_VERSION_ID      BIGINT NOT NULL REFERENCES AUD_LINEAGE_VERSIONS(LINEAGE_VERSION_ID),
    TASK_ID                 BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    TARGET_COLUMN           VARCHAR NOT NULL,
    SOURCE_CATALOG_NAME     VARCHAR,
    SOURCE_SCHEMA_NAME      VARCHAR,
    SOURCE_TABLE_NAME       VARCHAR,
    SOURCE_COLUMN           VARCHAR,
    TRANSFORMATION          VARCHAR
);

COMMENT
ON TABLE AUD_LINEAGE_VERSION_EDGES IS
    'Recorded column sources and writing tasks for a table lineage version.'
    ;
CREATE INDEX ix_lineage_version_edges ON AUD_LINEAGE_VERSION_EDGES (LINEAGE_VERSION_ID);

-- The URL the catalog site is published at, one row per URL: the latest is current. A publish
-- that is given another URL fails unless told to accept it, so shared links keep working.
CREATE TABLE AUD_DOCS_PUBLICATIONS (
    DOCS_PUBLICATION_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    PUBLISHED_URL       VARCHAR NOT NULL,
    FIRST_PUBLISHED_AT  TIMESTAMPTZ NOT NULL DEFAULT now(),
    LAST_PUBLISHED_AT   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PROJECT_ID          BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    ROW_CHANGED_AT      TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- The versions of each task's DOCUMENTATION, one row per change.
CREATE TABLE AUD_TASK_DOCUMENTATION_VERSIONS (
    TASK_DOCUMENTATION_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    TASK_ID               BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    VERSION_NUMBER        INTEGER NOT NULL,
    DOCUMENTATION_HASH    VARCHAR NOT NULL,
    DOCUMENTATION         VARCHAR NOT NULL,
    RECORDED_AT           TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ux_task_documentation_version UNIQUE (TASK_ID, VERSION_NUMBER)
);

COMMENT
ON TABLE AUD_TASK_DOCUMENTATION_VERSIONS IS
    'Each version of a task''s DOCUMENTATION parameter. A new version is recorded only when the text changes.'
    ;
CREATE INDEX ix_task_documentation_task ON AUD_TASK_DOCUMENTATION_VERSIONS (TASK_ID,
    VERSION_NUMBER DESC);

-- Every upstream run a downstream consumed, one row each, never updated: for a dependency on a
-- pipeline, the downstream run and the upstream run; for a dependency on another pipeline's task,
-- the downstream task and the upstream task run. A dependency's latest row is what it last
-- consumed: an upstream run satisfies it only when it is newer than that one. PIPELINE_RUN_ID is
-- NULL on the rows carried over from the trackers this table replaced.
CREATE TABLE AUD_CONSUMED_RUNS (
    CONSUMED_RUN_ID          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    PIPELINE_DEPENDENCY_ID   BIGINT REFERENCES CFG_PIPELINE_DEPENDENCIES(PIPELINE_DEPENDENCY_ID),
    TASK_DEPENDENCY_ID       BIGINT REFERENCES CFG_TASK_DEPENDENCIES(TASK_DEPENDENCY_ID),
    PIPELINE_ID              BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    PIPELINE_RUN_ID          BIGINT REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    TASK_ID                  BIGINT REFERENCES CFG_TASKS(TASK_ID),
    DEPENDS_ON_PIPELINE_ID   BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    CONSUMED_PIPELINE_RUN_ID BIGINT NOT NULL REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    CONSUMED_TASK_RUN_ID     BIGINT REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    CONSUMED_AT              TIMESTAMPTZ NOT NULL DEFAULT now(),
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
    APPLIED_AT TIMESTAMPTZ NOT NULL DEFAULT now(),
    PROJECT_ID BIGINT NOT NULL DEFAULT 1 REFERENCES CFG_PROJECTS(PROJECT_ID),
    CONSTRAINT ck_aud_migrations_source CHECK (SOURCE IN ('ENGINE', 'PROJECT')),
    CONSTRAINT ck_aud_migrations_checksum CHECK (CHECKSUM ~ '^[0-9a-f]{64}$'),
    CONSTRAINT pk_aud_migrations PRIMARY KEY (SOURCE,PROJECT_ID,VERSION),
    CONSTRAINT ck_aud_migrations_engine_scope CHECK (SOURCE='PROJECT' OR PROJECT_ID=1)
);

COMMENT
ON TABLE AUD_MIGRATIONS IS
    'Every migration file applied: the packaged ENGINE stream and the team''s own PROJECT stream, each with the SHA-256 of the file as applied.'
    ;

-- One row per attempt of a task run, with the dependencies judged when it started.
CREATE TABLE AUD_TASK_ATTEMPTS (
    ATTEMPT_ID                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    TASK_RUN_ID               BIGINT NOT NULL REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    ATTEMPT_NUMBER            INTEGER NOT NULL,
    STATUS                    VARCHAR NOT NULL,
    LEASE_OWNER_ID            VARCHAR,
    LEASE_EXPIRES_AT          TIMESTAMPTZ,
    HEARTBEAT_AT              TIMESTAMPTZ,
    QUEUED_AT                 TIMESTAMPTZ,
    CLAIMED_AT                TIMESTAMPTZ,
    STARTED_AT                TIMESTAMPTZ,
    ENDED_AT                  TIMESTAMPTZ,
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
    REQUESTED_BY              VARCHAR DEFAULT current_setting('etl_craft.actor', true),
    REQUESTED_BY_TYPE         VARCHAR DEFAULT current_setting('etl_craft.actor_kind', true)
        CONSTRAINT ck_aud_task_attempts_requested_by_type
        CHECK (REQUESTED_BY_TYPE IN ('USER',
            'SERVICE',
            'SYSTEM',
            'HUMAN',
            'SCHEDULE',
            'ORCHESTRATOR',
            'WORKER')),
    RETRY_NOT_BEFORE          TIMESTAMPTZ,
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
    CPU_SECONDS               DOUBLE PRECISION,
    RETRY_ON                  VARCHAR
        CHECK (RETRY_ON IN ('NONE', 'TRANSIENT', 'TRANSIENT_AND_UNKNOWN', 'ANY')),
    POOL                      VARCHAR NOT NULL DEFAULT 'default',
    SLOT_TYPE                 VARCHAR NOT NULL DEFAULT 'WAREHOUSE'
        CHECK (SLOT_TYPE IN ('PYTHON', 'WAREHOUSE')),
    PRIORITY                  INTEGER NOT NULL DEFAULT 0,
    CANCEL_REQUESTED_AT       TIMESTAMPTZ,
    CANCEL_ACKNOWLEDGED_AT    TIMESTAMPTZ,
    -- Admission flags remain typed across queue delivery and controller restarts.
    FORCE_FLAG                VARCHAR NOT NULL DEFAULT 'N' CHECK (FORCE_FLAG IN ('Y','N')),
    RERUN_FLAG                VARCHAR NOT NULL DEFAULT 'N' CHECK (RERUN_FLAG IN ('Y','N')),
    RESERVED_CPU              REAL NOT NULL DEFAULT 0 CHECK (RESERVED_CPU >= 0),
    RESERVED_MEMORY_MB        BIGINT NOT NULL DEFAULT 0 CHECK (RESERVED_MEMORY_MB >= 0),
    -- Bounded history deletion and recoverable local log cleanup.
    LOG_REMOVED_AT            TIMESTAMPTZ,
    ROW_CHANGED_AT            TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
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
    GATE_DECISION_ID         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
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
    DECIDED_AT               TIMESTAMPTZ NOT NULL DEFAULT now(),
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
    ACTION_ID         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    STARTED_AT        TIMESTAMPTZ NOT NULL DEFAULT now(),
    ENDED_AT          TIMESTAMPTZ NOT NULL DEFAULT now(),
    REQUESTED_BY      VARCHAR NOT NULL,
    REQUESTED_BY_TYPE VARCHAR NOT NULL,
    HOST              VARCHAR NOT NULL,
    COMMAND           VARCHAR NOT NULL,
    ARGUMENTS         JSONB NOT NULL,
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
ON AUD_ACTIONS ((ARGUMENTS::jsonb->>'attempt_id'))
WHERE COMMAND='agent report' AND ARGUMENTS::jsonb->>'operation'='END';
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
    VALID_FROM                  TIMESTAMPTZ NOT NULL,
    VALID_TO                    TIMESTAMPTZ NOT NULL,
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
    PIPELINE_PARAMETERS         JSONB,
    CREATED_BY                  VARCHAR,
    CREATED_AT                  TIMESTAMPTZ,
    UPDATED_BY                  VARCHAR,
    UPDATED_AT                  TIMESTAMPTZ,
    SCHEDULE_TIMEZONE           VARCHAR,
    CATCHUP_FLAG                VARCHAR,
    MAX_CATCHUP_RUNS            INTEGER,
    OVERLAP_POLICY              VARCHAR,
    SCHEDULE_START_DATE         DATE,
    MAX_PARALLEL_TASKS          INTEGER,
    PRIORITY                    INTEGER,
    PROJECT_ID                  BIGINT DEFAULT 1,
    ROW_CHANGED_AT              TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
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
    VALID_FROM             TIMESTAMPTZ NOT NULL,
    VALID_TO               TIMESTAMPTZ NOT NULL,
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
    CREATED_AT             TIMESTAMPTZ,
    UPDATED_BY             VARCHAR,
    UPDATED_AT             TIMESTAMPTZ,
    ROW_CHANGED_AT         TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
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
    VALID_FROM         TIMESTAMPTZ NOT NULL,
    VALID_TO           TIMESTAMPTZ NOT NULL,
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
    CREATED_AT         TIMESTAMPTZ,
    UPDATED_BY         VARCHAR,
    UPDATED_AT         TIMESTAMPTZ,
    TARGET_TABLE_ID    BIGINT,
    TARGET_ACTIVE_FLAG VARCHAR,
    ROW_CHANGED_AT     TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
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
    VALID_FROM             TIMESTAMPTZ NOT NULL,
    VALID_TO               TIMESTAMPTZ NOT NULL,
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
    CREATED_AT             TIMESTAMPTZ,
    UPDATED_BY             VARCHAR,
    UPDATED_AT             TIMESTAMPTZ,
    ROW_CHANGED_AT         TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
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
    VALID_FROM        TIMESTAMPTZ NOT NULL,
    VALID_TO          TIMESTAMPTZ NOT NULL,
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
    CREATED_AT        TIMESTAMPTZ,
    UPDATED_BY        VARCHAR,
    UPDATED_AT        TIMESTAMPTZ,
    ROW_CHANGED_AT    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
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
    VALID_FROM       TIMESTAMPTZ NOT NULL,
    VALID_TO         TIMESTAMPTZ NOT NULL,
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
    CREATED_AT       TIMESTAMPTZ,
    UPDATED_BY       VARCHAR,
    UPDATED_AT       TIMESTAMPTZ,
    TARGET_TABLE_ID  BIGINT,
    ROW_CHANGED_AT   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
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
    HASH_RECOMPUTED_AT    TIMESTAMPTZ,
    VIEW_STATEMENT_SHA256 VARCHAR,
    VIEW_RECORDED_AT      TIMESTAMPTZ,
    ROW_CHANGED_AT        TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (PROJECT_ID, TARGET_CATALOG_NAME, TARGET_SCHEMA_NAME, TARGET_TABLE_NAME)
);

-- Controller processes, past and present. The session lock, not this table, decides which one
-- leads.
CREATE TABLE SYS_CONTROLLERS (
    CONTROLLER_ID         BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    HOST                  VARCHAR NOT NULL,
    PROCESS_ID            INTEGER NOT NULL CHECK (PROCESS_ID > 0),
    VERSION               VARCHAR NOT NULL,
    STARTED_AT            TIMESTAMPTZ NOT NULL,
    HEARTBEAT_AT          TIMESTAMPTZ NOT NULL,
    STOPPED_AT            TIMESTAMPTZ,
    STARTED_BY            VARCHAR NOT NULL,
    STARTED_BY_TYPE       VARCHAR NOT NULL,
    STOPPED_BY            VARCHAR,
    STOPPED_BY_TYPE       VARCHAR,
    ROW_CHANGED_AT        TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    ALLOWED_AUTO_RESTARTS VARCHAR NOT NULL DEFAULT 'SCHEDULE|ALWAYS'
);

COMMENT
ON TABLE SYS_CONTROLLERS IS
    'Controller process history; the session lock owns leadership and unclosed history does not block a replacement.'
    ;
CREATE INDEX ix_controller_unclosed ON SYS_CONTROLLERS (CONTROLLER_ID) WHERE STOPPED_AT IS NULL;

-- What is waiting for a dependency, and when it is checked next. TASK_ID is NULL for a waiting
-- pipeline, and NEXT_CHECK_AT is NULL once settled.
CREATE TABLE SYS_GATE_WAITS (
    GATE_WAIT_ID     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    PIPELINE_RUN_ID  BIGINT NOT NULL REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    TASK_ID          BIGINT REFERENCES CFG_TASKS(TASK_ID),
    FIRST_CHECKED_AT TIMESTAMPTZ NOT NULL,
    NEXT_CHECK_AT    TIMESTAMPTZ,
    CHECK_COUNT      INTEGER NOT NULL,
    WAIT_UNTIL       TIMESTAMPTZ,
    WAIT_TYPE        VARCHAR NOT NULL DEFAULT 'DEPENDENCY'
        CHECK (WAIT_TYPE IN ('DEPENDENCY', 'EVENT', 'PIPELINE_RUN')),
    SEEN_EVENTS      VARCHAR,
    ROW_CHANGED_AT   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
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
    ACCOUNT_ID                BIGSERIAL PRIMARY KEY,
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
    CREATED_AT                TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY                VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT                TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FAILED_SIGNINS            BIGINT NOT NULL DEFAULT 0 CHECK (FAILED_SIGNINS>=0),
    LOCKED_AT                 TIMESTAMP WITH TIME ZONE,
    MUST_CHANGE_PASSWORD_FLAG VARCHAR NOT NULL DEFAULT 'N'
        CHECK (MUST_CHANGE_PASSWORD_FLAG IN ('Y','N')),
    UI_SETTINGS               JSONB NOT NULL DEFAULT '{}'
        CHECK (jsonb_typeof(UI_SETTINGS)='object'),
    FIRST_NAME                VARCHAR,
    LAST_NAME                 VARCHAR,
    CHECK (ACCOUNT_TYPE = 'USER' OR PASSWORD_HASH IS NULL)
);

-- Sign-in and API tokens. Only their hashes are kept.
CREATE TABLE CFG_API_TOKENS (
    TOKEN_ID         BIGSERIAL PRIMARY KEY,
    TOKEN_NAME       VARCHAR NOT NULL,
    TOKEN_SHA256     VARCHAR NOT NULL UNIQUE,
    PROJECT_ID       BIGINT,
    CREATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT       TIMESTAMPTZ NOT NULL DEFAULT now(),
    EXPIRES_AT       TIMESTAMPTZ,
    REVOKED_AT       TIMESTAMPTZ,
    ACTIVE_FLAG      VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    UPDATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT       TIMESTAMPTZ NOT NULL DEFAULT now(),
    ACCOUNT_ID       BIGINT NOT NULL REFERENCES CFG_ACCOUNTS(ACCOUNT_ID),
    TOKEN_TYPE       VARCHAR NOT NULL DEFAULT 'SERVICE',
    REFRESH_TOKEN_ID BIGINT REFERENCES CFG_API_TOKENS(TOKEN_ID),
    SSO_GROUP_IDS    VARCHAR NOT NULL DEFAULT '[]',
    POOL             VARCHAR REFERENCES CFG_POOLS(POOL_NAME),
    ATTEMPT_ID       BIGINT REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID) ON DELETE CASCADE,
    LAST_USED_AT     TIMESTAMPTZ,
    CONSTRAINT ck_api_token_refresh CHECK (REFRESH_TOKEN_ID IS NULL OR TOKEN_TYPE='ACCESS'),
    CONSTRAINT ck_api_token_type
        CHECK (TOKEN_TYPE IN ('SERVICE', 'ACCESS', 'REFRESH', 'AGENT', 'ATTEMPT')),
    CONSTRAINT ck_api_token_attempt CHECK ((TOKEN_TYPE='ATTEMPT') = (ATTEMPT_ID IS NOT NULL)),
    CONSTRAINT ck_api_token_pool CHECK (POOL IS NULL OR TOKEN_TYPE='AGENT')
);

COMMENT
ON TABLE CFG_API_TOKENS IS
    'Opaque API credentials: SHA-256 hashes, account ownership and expiry; token values are never stored or cloned.'
    ;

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
    EVENT_FILE_DECISION_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    TASK_ID                BIGINT NOT NULL,
    FILE_PATH              VARCHAR NOT NULL,
    VALIDATION_TASK_RUN_ID BIGINT NOT NULL REFERENCES AUD_TASK_RUNS(TASK_RUN_ID),
    SHA256                 VARCHAR NOT NULL,
    SIZE_BYTES             BIGINT NOT NULL,
    STATUS                 VARCHAR NOT NULL CHECK (STATUS IN ('ACCEPTED','REFUSED')),
    REASON                 VARCHAR,
    DECIDED_AT             TIMESTAMPTZ NOT NULL DEFAULT now(),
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
    COLUMN_ID       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    TABLE_ID        BIGINT NOT NULL REFERENCES CFG_TABLES(TABLE_ID),
    COLUMN_NAME     VARCHAR NOT NULL,
    DATA_TYPE       VARCHAR NOT NULL,
    COLUMN_POSITION INTEGER NOT NULL,
    NULLABLE_FLAG   VARCHAR,
    DOCUMENTATION   VARCHAR,
    ACTIVE_FLAG     VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY      VARCHAR NOT NULL,
    CREATED_AT      TIMESTAMPTZ NOT NULL,
    UPDATED_BY      VARCHAR NOT NULL,
    UPDATED_AT      TIMESTAMPTZ NOT NULL,
    CONSTRAINT ck_columns_active CHECK (ACTIVE_FLAG IN ('Y','N')),
    CONSTRAINT ck_columns_name CHECK (length(COLUMN_NAME) > 0),
    CONSTRAINT ck_columns_type CHECK (length(DATA_TYPE) > 0),
    CONSTRAINT ck_columns_position CHECK (COLUMN_POSITION > 0),
    CONSTRAINT ck_columns_nullable CHECK (NULLABLE_FLAG IS NULL OR NULLABLE_FLAG IN ('Y','N'))
);

CREATE UNIQUE INDEX ux_columns_identity ON CFG_COLUMNS (TABLE_ID, lower(COLUMN_NAME));
CREATE UNIQUE INDEX ux_columns_position_active
ON CFG_COLUMNS (TABLE_ID, COLUMN_POSITION)
WHERE ACTIVE_FLAG = 'Y';

-- Immutable versions of the CFG_TABLES contract.
CREATE TABLE AUD_CFG_TABLES_HISTORY (
    CHANGE_ID               BIGINT PRIMARY KEY,
    VALID_FROM              TIMESTAMPTZ NOT NULL,
    VALID_TO                TIMESTAMPTZ NOT NULL,
    CURRENT_FLAG            VARCHAR NOT NULL,
    OPERATION               VARCHAR NOT NULL,
    CHANGED_BY              VARCHAR NOT NULL,
    CHANGED_BY_TYPE         VARCHAR NOT NULL,
    MIGRATION               VARCHAR,
    TABLE_ID                bigint,
    CATALOG_NAME            character varying,
    SCHEMA_NAME             character varying,
    TABLE_NAME              character varying,
    OBJECT_TYPE             character varying,
    ACTIVE_FLAG             character varying,
    CREATED_BY              character varying,
    CREATED_AT             timestamp with time zone,
    UPDATED_BY              character varying,
    UPDATED_AT            timestamp with time zone,
    PROJECT_ID              BIGINT DEFAULT 1,
    REJECT_RETENTION_DAYS   INTEGER CHECK (REJECT_RETENTION_DAYS BETWEEN 1 AND 36500),
    SNAPSHOT_RETENTION_DAYS INTEGER CHECK (SNAPSHOT_RETENTION_DAYS BETWEEN 7 AND 36500),
    ORPHAN_RETENTION_DAYS   INTEGER CHECK (ORPHAN_RETENTION_DAYS BETWEEN 7 AND 36500),
    DOCUMENTATION           VARCHAR,
    ROW_CHANGED_AT          TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_sql_edits_tables
ON AUD_CFG_TABLES_HISTORY(PROJECT_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';

-- Immutable versions of the CFG_COLUMNS contract.
CREATE TABLE AUD_CFG_COLUMNS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMPTZ NOT NULL,
    VALID_TO        TIMESTAMPTZ NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    COLUMN_ID       bigint,
    TABLE_ID        bigint,
    COLUMN_NAME     character varying,
    DATA_TYPE       character varying,
    COLUMN_POSITION integer,
    NULLABLE_FLAG     character varying,
    DOCUMENTATION   character varying,
    ACTIVE_FLAG     character varying,
    CREATED_BY      character varying,
    CREATED_AT     timestamp with time zone,
    UPDATED_BY      character varying,
    UPDATED_AT    timestamp with time zone,
    ROW_CHANGED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_sql_edits_columns
ON AUD_CFG_COLUMNS_HISTORY(TABLE_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';

-- Account history excludes password hashes.
CREATE TABLE AUD_CFG_ACCOUNTS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMPTZ NOT NULL,
    VALID_TO        TIMESTAMPTZ NOT NULL,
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
    CREATED_AT      TIMESTAMPTZ,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMPTZ,
    ROW_CHANGED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- How etl-craft confirmed that an attempt's process and queries had ended.
CREATE TABLE AUD_ATTEMPT_END_CHECKS (
    ATTEMPT_ID        BIGINT NOT NULL REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    CHECKED_PART      VARCHAR NOT NULL CHECK (CHECKED_PART IN ('PROCESS','QUERIES')),
    CONFIRMED_AT      TIMESTAMPTZ NOT NULL,
    CONFIRMATION_TYPE VARCHAR CHECK (CONFIRMATION_TYPE IN ('VERIFIED','ATTESTED')),
    CONFIRMED_BY      VARCHAR,
    REASON            VARCHAR,
    VERIFIED_CHECKS   VARCHAR,
    CONSTRAINT pk_attempt_end_checks PRIMARY KEY (ATTEMPT_ID, CHECKED_PART)
);

-- Requests to stop, abort, recover or restart, and how far each one got.
CREATE TABLE AUD_CONTROL_REQUESTS (
    CONTROL_ID        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    REQUEST_KEY       VARCHAR NOT NULL UNIQUE,
    PIPELINE_RUN_ID   BIGINT NOT NULL REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    TASK_ID           BIGINT REFERENCES CFG_TASKS(TASK_ID),
    ACTION            VARCHAR NOT NULL,
    STATUS            VARCHAR NOT NULL
        CHECK (STATUS IN ('REQUESTED', 'ACKNOWLEDGED', 'COMPLETED')),
    ATTEMPT_IDS       VARCHAR NOT NULL,
    REQUESTED_BY      VARCHAR NOT NULL,
    REQUESTED_BY_TYPE VARCHAR NOT NULL CHECK (REQUESTED_BY_TYPE IN ('USER','SERVICE','SYSTEM')),
    REASON            VARCHAR NOT NULL,
    REQUESTED_AT      TIMESTAMPTZ NOT NULL,
    ACKNOWLEDGED_AT   TIMESTAMPTZ,
    COMPLETED_AT      TIMESTAMPTZ,
    MESSAGE           VARCHAR NOT NULL,
    ROW_CHANGED_AT    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ck_control_action CHECK (ACTION IN ('STOP','ABORT','RECOVER','RESTART','RUN_PAUSED'))
);

CREATE INDEX ix_control_scope ON AUD_CONTROL_REQUESTS (PIPELINE_RUN_ID, TASK_ID, CONTROL_ID);
CREATE INDEX ix_control_pending
ON AUD_CONTROL_REQUESTS (PIPELINE_RUN_ID)
WHERE STATUS <> 'COMPLETED';

-- Groups of accounts. An inactive group keeps its name reserved.
CREATE TABLE CFG_GROUPS (
    GROUP_ID    BIGSERIAL PRIMARY KEY,
    GROUP_NAME  VARCHAR NOT NULL UNIQUE CHECK (length(trim(GROUP_NAME)) BETWEEN 1 AND 128),
    DESCRIPTION VARCHAR,
    ACTIVE_FLAG VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY  VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY  VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Which account is in which group. ACTIVE_FLAG 'N' ends a membership without deleting it.
CREATE TABLE CFG_GROUP_MEMBERS (
    GROUP_MEMBER_ID BIGSERIAL PRIMARY KEY,
    GROUP_ID        BIGINT NOT NULL REFERENCES CFG_GROUPS(GROUP_ID),
    ACCOUNT_ID      BIGINT NOT NULL REFERENCES CFG_ACCOUNTS(ACCOUNT_ID),
    ACTIVE_FLAG     VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY      VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT      TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY      VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT      TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT ux_group_member_identity UNIQUE (GROUP_ID, ACCOUNT_ID)
);

-- Typed, actor-attributed versions of permission group identities.
CREATE TABLE AUD_CFG_GROUPS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMPTZ NOT NULL,
    VALID_TO        TIMESTAMPTZ NOT NULL,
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
    CREATED_AT      TIMESTAMPTZ,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMPTZ,
    ROW_CHANGED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Typed, actor-attributed versions of explicit group memberships.
CREATE TABLE AUD_CFG_GROUP_MEMBERS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMPTZ NOT NULL,
    VALID_TO        TIMESTAMPTZ NOT NULL,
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
    CREATED_AT      TIMESTAMPTZ,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMPTZ,
    ROW_CHANGED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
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
    ACQUIRED_AT      TIMESTAMPTZ NOT NULL,
    LEASE_EXPIRES_AT TIMESTAMPTZ NOT NULL,
    ROW_CHANGED_AT   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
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
    STARTED_AT         TIMESTAMPTZ NOT NULL,
    HEARTBEAT_AT       TIMESTAMPTZ NOT NULL,
    STATUS             VARCHAR NOT NULL CHECK (STATUS IN ('ACTIVE','DRAINING','GONE')),
    RESOURCE_REPORT    VARCHAR NOT NULL,
    CPU_CAPACITY       REAL NOT NULL DEFAULT 0 CHECK (CPU_CAPACITY >= 0),
    MEMORY_CAPACITY_MB BIGINT NOT NULL DEFAULT 0 CHECK (MEMORY_CAPACITY_MB >= 0),
    CAPACITY_SOURCE    VARCHAR NOT NULL DEFAULT 'MEASURED'
        CHECK (CAPACITY_SOURCE IN ('MEASURED', 'DECLARED')),
    ROW_CHANGED_AT     TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INSTANCE_ID        VARCHAR
);

CREATE INDEX ix_agents_placement
ON SYS_AGENTS (POOL, STATUS, MEMORY_CAPACITY_MB DESC, CPU_CAPACITY DESC, HEARTBEAT_AT);
CREATE INDEX ix_agents_status ON SYS_AGENTS (STATUS,AGENT_ID);
CREATE INDEX ix_agent_owner_identity ON SYS_AGENTS ((CAST(AGENT_ID AS varchar)));

-- Commands sent to an agent (drain, resume, stop), and when the agent acknowledged them.
CREATE TABLE AUD_AGENT_COMMANDS (
    COMMAND_ID        BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    AGENT_ID          BIGINT NOT NULL REFERENCES SYS_AGENTS(AGENT_ID),
    COMMAND           VARCHAR NOT NULL CHECK (COMMAND IN ('DRAIN','RESUME','STOP')),
    REQUESTED_BY      VARCHAR NOT NULL,
    REQUESTED_BY_TYPE VARCHAR NOT NULL,
    REQUESTED_AT      TIMESTAMPTZ NOT NULL,
    ACKNOWLEDGED_AT   TIMESTAMPTZ,
    ROW_CHANGED_AT    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_agent_commands_pending
ON AUD_AGENT_COMMANDS (AGENT_ID, COMMAND_ID)
WHERE ACKNOWLEDGED_AT IS NULL;

-- Pieces of a running attempt's log, readable from every API process.
CREATE TABLE SYS_ATTEMPT_LOG_CHUNKS (
    ATTEMPT_ID      BIGINT NOT NULL REFERENCES AUD_TASK_ATTEMPTS(ATTEMPT_ID),
    SEQUENCE_NUMBER INTEGER NOT NULL CHECK (SEQUENCE_NUMBER >= 0),
    CONTENT_SHA256  VARCHAR NOT NULL,
    CONTENT         VARCHAR NOT NULL CHECK (octet_length(CONTENT) <= 65536),
    BYTE_OFFSET     BIGINT NOT NULL CHECK (BYTE_OFFSET >= 0),
    BYTE_LENGTH     INTEGER NOT NULL CHECK (BYTE_LENGTH BETWEEN 0 AND 65536),
    CREATED_AT      TIMESTAMPTZ NOT NULL,
    CONSTRAINT pk_attempt_log_chunk PRIMARY KEY (ATTEMPT_ID, SEQUENCE_NUMBER)
);

-- The signals an event task has already used, so none is used twice.
CREATE TABLE AUD_CONSUMED_KEYS (
    TASK_ID     BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    EVENT_KEY   VARCHAR NOT NULL,
    TASK_RUN_ID BIGINT NOT NULL REFERENCES AUD_TASK_EVENTS(TASK_RUN_ID),
    CREATED_BY  VARCHAR NOT NULL,
    CREATED_AT  TIMESTAMPTZ NOT NULL,
    CONSTRAINT pk_consumed_keys PRIMARY KEY (TASK_ID, EVENT_KEY)
);

-- Every pool version, with its actor and validity interval.
CREATE TABLE AUD_CFG_POOLS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMPTZ NOT NULL,
    VALID_TO        TIMESTAMPTZ NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL CHECK (CURRENT_FLAG IN ('Y','N')),
    OPERATION       VARCHAR NOT NULL CHECK (OPERATION IN ('INSERT','UPDATE','DELETE')),
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    POOL_NAME       VARCHAR,
    DESCRIPTION     VARCHAR,
    ACTIVE_FLAG     VARCHAR,
    CREATED_BY      VARCHAR,
    CREATED_AT      TIMESTAMPTZ,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMPTZ,
    ROW_CHANGED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_aud_cfg_pools_history_row ON AUD_CFG_POOLS_HISTORY (POOL_NAME, CHANGE_ID);
CREATE INDEX ix_aud_cfg_pools_history_current
ON AUD_CFG_POOLS_HISTORY (POOL_NAME)
WHERE CURRENT_FLAG='Y';

-- The progress of each item in a task that works item by item: starts, results and operator
-- decisions.
CREATE TABLE AUD_TASK_ITEMS (
    TASK_ITEM_ID        BIGSERIAL PRIMARY KEY,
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
    STARTED_AT          TIMESTAMPTZ,
    ENDED_AT            TIMESTAMPTZ,
    ROW_COUNT           BIGINT CHECK (ROW_COUNT >= 0),
    ERROR_MESSAGE       VARCHAR,
    CREATED_BY          VARCHAR NOT NULL,
    CREATED_AT          TIMESTAMPTZ NOT NULL,
    OFFSET_POSITION     BIGINT
        CHECK (OFFSET_POSITION >= 0 AND (OFFSET_POSITION IS NULL OR STATUS IN ('SUCCESS',
            'SKIPPED')))
);

CREATE INDEX ix_task_items_latest ON AUD_TASK_ITEMS (TASK_RUN_ID, ITEM_KEY, TASK_ITEM_ID DESC);
CREATE INDEX ix_task_items_attempt ON AUD_TASK_ITEMS (ATTEMPT_ID, ITEM_KEY, TASK_ITEM_ID DESC);

-- Immutable versions of project settings.
CREATE TABLE AUD_CFG_PROJECTS_HISTORY (
    CHANGE_ID         BIGINT PRIMARY KEY,
    VALID_FROM        TIMESTAMPTZ NOT NULL,
    VALID_TO          TIMESTAMPTZ NOT NULL,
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
    CREATED_AT        TIMESTAMPTZ,
    UPDATED_BY        VARCHAR,
    UPDATED_AT        TIMESTAMPTZ,
    ROW_CHANGED_AT    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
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
    BACKEND_STARTED_AT     TIMESTAMPTZ NOT NULL,
    STARTED_AT             TIMESTAMPTZ NOT NULL,
    HEARTBEAT_AT           TIMESTAMPTZ NOT NULL,
    EXPIRES_AT             TIMESTAMPTZ NOT NULL,
    STOPPED_AT             TIMESTAMPTZ,
    STARTED_BY             VARCHAR NOT NULL,
    STARTED_BY_TYPE        VARCHAR NOT NULL,
    ROW_CHANGED_AT         TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_connection_reservations_active
ON SYS_CONNECTION_RESERVATIONS (EXPIRES_AT)
WHERE STOPPED_AT IS NULL;

-- Log files about to be deleted, recorded before the files are touched.
CREATE TABLE SYS_PENDING_LOG_DELETIONS (
    ATTEMPT_ID  BIGINT PRIMARY KEY,
    PROJECT_ID  BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    LOG_PATH    VARCHAR NOT NULL,
    RECORDED_AT TIMESTAMPTZ NOT NULL
);

CREATE INDEX ix_pending_log_deletions_project ON SYS_PENDING_LOG_DELETIONS (PROJECT_ID, ATTEMPT_ID);

-- The last day each project was purged, in its own time zone.
CREATE TABLE SYS_LAST_PURGES (
    PROJECT_ID     BIGINT PRIMARY KEY REFERENCES CFG_PROJECTS(PROJECT_ID),
    PURGE_DATE     DATE NOT NULL,
    ROW_CHANGED_AT TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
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
    CREATED_AT  TIMESTAMPTZ NOT NULL
);

-- Which Engine DB tables are copied to which warehouse, and the columns last copied.
CREATE TABLE SYS_CLONE_TABLES (
    MIRROR_ID        VARCHAR NOT NULL,
    TABLE_NAME       VARCHAR NOT NULL,
    SCHEMA_SHA256    VARCHAR NOT NULL DEFAULT '',
    INITIALIZED_FLAG VARCHAR NOT NULL DEFAULT 'N' CHECK (INITIALIZED_FLAG IN ('Y', 'N')),
    COPIED_AT        TIMESTAMPTZ,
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
    REPARSE_ID          BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    PROJECT_ID          BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    PIPELINE_ID         BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    REPARSED_AT         TIMESTAMPTZ NOT NULL,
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
    CLAIMED_AT TIMESTAMPTZ NOT NULL
);

CREATE INDEX ix_team_tables_project ON SYS_TEAM_TABLES (PROJECT_ID);

-- The holidays of each business calendar.
CREATE TABLE CFG_CALENDAR_HOLIDAYS (
    HOLIDAY_ID   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    CALENDAR_ID  BIGINT NOT NULL REFERENCES CFG_CALENDARS(CALENDAR_ID),
    HOLIDAY_DATE DATE NOT NULL,
    HOLIDAY_NAME VARCHAR,
    ACTIVE_FLAG  VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY   VARCHAR NOT NULL,
    CREATED_AT   TIMESTAMPTZ NOT NULL,
    UPDATED_BY   VARCHAR NOT NULL,
    UPDATED_AT   TIMESTAMPTZ NOT NULL,
    CONSTRAINT ck_holidays_active CHECK (ACTIVE_FLAG IN ('Y','N'))
);

CREATE UNIQUE INDEX ux_holidays_date ON CFG_CALENDAR_HOLIDAYS (CALENDAR_ID, HOLIDAY_DATE);

-- Immutable versions of CFG_CALENDARS rows.
CREATE TABLE AUD_CFG_CALENDARS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMPTZ NOT NULL,
    VALID_TO        TIMESTAMPTZ NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    CALENDAR_ID   bigint,
    PROJECT_ID    bigint,
    CALENDAR_CODE character varying,
    CALENDAR_NAME character varying,
    WEEKEND_DAYS  character varying,
    ACTIVE_FLAG   character varying,
    CREATED_BY    character varying,
    CREATED_AT   timestamp with time zone,
    UPDATED_BY    character varying,
    UPDATED_AT  timestamp with time zone,
    ROW_CHANGED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_sql_edits_calendars
ON AUD_CFG_CALENDARS_HISTORY(PROJECT_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';

-- Immutable versions of CFG_CALENDAR_HOLIDAYS rows.
CREATE TABLE AUD_CFG_CALENDAR_HOLIDAYS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMPTZ NOT NULL,
    VALID_TO        TIMESTAMPTZ NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    HOLIDAY_ID   bigint,
    CALENDAR_ID  bigint,
    HOLIDAY_DATE date,
    HOLIDAY_NAME character varying,
    ACTIVE_FLAG  character varying,
    CREATED_BY   character varying,
    CREATED_AT  timestamp with time zone,
    UPDATED_BY   character varying,
    UPDATED_AT timestamp with time zone,
    ROW_CHANGED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_sql_edits_calendar_holidays
ON AUD_CFG_CALENDAR_HOLIDAYS_HISTORY(CALENDAR_ID)
WHERE substr(CHANGED_BY, 1, 4)='sql:';

-- What a task does with each kind of bad value, per column: one row per line of
-- config/load_rules.csv.
CREATE TABLE CFG_LOAD_RULES (
    LOAD_RULE_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    PIPELINE_ID  BIGINT NOT NULL REFERENCES CFG_PIPELINES(PIPELINE_ID),
    TASK_ID      BIGINT NOT NULL REFERENCES CFG_TASKS(TASK_ID),
    COLUMN_NAME  VARCHAR,
    PROBLEM      VARCHAR NOT NULL,
    ACTION       VARCHAR NOT NULL,
    ROW_LIMIT    VARCHAR,
    DATE_FORMAT  VARCHAR,
    TIMEZONE     VARCHAR,
    ACTIVE_FLAG  VARCHAR NOT NULL DEFAULT 'Y',
    CREATED_BY   VARCHAR NOT NULL,
    CREATED_AT   TIMESTAMPTZ NOT NULL,
    UPDATED_BY   VARCHAR NOT NULL,
    UPDATED_AT   TIMESTAMPTZ NOT NULL,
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
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMPTZ NOT NULL,
    VALID_TO        TIMESTAMPTZ NOT NULL,
    CURRENT_FLAG    VARCHAR NOT NULL,
    OPERATION       VARCHAR NOT NULL,
    CHANGED_BY      VARCHAR NOT NULL,
    CHANGED_BY_TYPE VARCHAR NOT NULL,
    MIGRATION       VARCHAR,
    LOAD_RULE_ID bigint,
    PIPELINE_ID  bigint,
    TASK_ID      bigint,
    COLUMN_NAME  character varying,
    PROBLEM      character varying(40),
    ACTION       character varying(20),
    ROW_LIMIT    character varying(40),
    DATE_FORMAT  character varying(100),
    TIMEZONE    character varying(100),
    ACTIVE_FLAG  character varying,
    CREATED_BY   character varying,
    CREATED_AT  timestamp with time zone,
    UPDATED_BY   character varying,
    UPDATED_AT timestamp with time zone,
    ROW_CHANGED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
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
    ANNOUNCEMENT_ID BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    LEVEL           VARCHAR NOT NULL CHECK (LEVEL IN ('INFO','WARNING','CRITICAL')),
    MESSAGE         VARCHAR NOT NULL,
    STARTS_AT       TIMESTAMPTZ NOT NULL,
    ENDS_AT         TIMESTAMPTZ,
    REASON          VARCHAR NOT NULL,
    CREATED_BY      VARCHAR NOT NULL,
    CREATED_BY_TYPE VARCHAR NOT NULL,
    CREATED_AT      TIMESTAMPTZ NOT NULL,
    ENDED_BY        VARCHAR,
    ENDED_BY_TYPE   VARCHAR,
    ENDED_AT        TIMESTAMPTZ,
    ROW_CHANGED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (ENDS_AT IS NULL OR ENDS_AT > STARTS_AT)
);

CREATE INDEX ix_announcements_current ON AUD_ANNOUNCEMENTS (STARTS_AT) WHERE ENDED_AT IS NULL;

-- The files people uploaded, why any was refused, and the run that loaded each one.
CREATE TABLE AUD_UPLOADS (
    UPLOAD_ID        BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    PIPELINE_ID      BIGINT REFERENCES CFG_PIPELINES(PIPELINE_ID),
    UPLOADED_BY      VARCHAR NOT NULL,
    FILE_NAME        VARCHAR NOT NULL,
    STORED_NAME      VARCHAR,
    ARCHIVE_LOCATION VARCHAR,
    ARCHIVED_AT      TIMESTAMPTZ,
    SHA256           VARCHAR,
    SIZE_BYTES       BIGINT NOT NULL,
    PIPELINE_RUN_ID  BIGINT REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID),
    STATUS           VARCHAR NOT NULL CHECK (STATUS IN ('QUEUED','REFUSED','LOADED','FAILED')),
    REASON           VARCHAR,
    UPLOADED_AT      TIMESTAMPTZ NOT NULL,
    TAKEN_AT         TIMESTAMPTZ,
    ENDED_AT         TIMESTAMPTZ,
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
    CREATED_AT     TIMESTAMPTZ NOT NULL,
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
    CREATED_AT        TIMESTAMPTZ NOT NULL,
    LIFTED_BY         VARCHAR,
    LIFTED_AT         TIMESTAMPTZ,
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
    PROTECTION_EVENT_ID   BIGSERIAL PRIMARY KEY,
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
    CREATED_AT            TIMESTAMPTZ NOT NULL,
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
    CREATED_AT      TIMESTAMPTZ NOT NULL,
    UNIQUE (PROJECT_ID, REQUEST_KEY)
);

-- Where a project's alerts are sent: email recipients, or the names of the variables holding a
-- webhook or Slack address.
CREATE TABLE CFG_ALERT_CHANNELS (
    CHANNEL_ID       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    PROJECT_ID       BIGINT NOT NULL REFERENCES CFG_PROJECTS(PROJECT_ID),
    CHANNEL_NAME     VARCHAR NOT NULL,
    CHANNEL_TYPE     VARCHAR NOT NULL CHECK (CHANNEL_TYPE IN ('EMAIL','WEBHOOK','SLACK')),
    URL_SECRET       VARCHAR,
    SIGNING_SECRET   VARCHAR,
    RECIPIENTS       VARCHAR,
    DEFAULT_ALERT_ON VARCHAR,
    ACTIVE_FLAG      VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY       VARCHAR NOT NULL,
    CREATED_AT       TIMESTAMPTZ NOT NULL,
    UPDATED_BY       VARCHAR NOT NULL,
    UPDATED_AT       TIMESTAMPTZ NOT NULL,
    UNIQUE (PROJECT_ID, CHANNEL_NAME),
    CHECK (URL_SECRET ~ '^[A-Za-z_][A-Za-z0-9_]*$'),
    CHECK (SIGNING_SECRET ~ '^[A-Za-z_][A-Za-z0-9_]*$'),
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
    CREATED_AT          TIMESTAMPTZ NOT NULL,
    RETRY_UNTIL         TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (CREDENTIAL_TOKEN_ID, REQUEST_KEY, COMPLETED_FLAG)
);

CREATE INDEX ix_agent_request_receipts_retention
ON SYS_AGENT_REQUEST_RECEIPTS(RETRY_UNTIL, CREDENTIAL_TOKEN_ID, REQUEST_KEY);

-- Source positions a COMMIT_POSITIONS=RUN task reached, held until its run ends SUCCESS.
CREATE TABLE SYS_HELD_POSITIONS (
    HELD_POSITION_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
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
    CREATED_AT       TIMESTAMPTZ NOT NULL,
    CHECK ((POSITION_TYPE = 'OFFSET' AND OFFSET_TYPE IS NOT NULL)
        OR (POSITION_TYPE <> 'OFFSET' AND OFFSET_TYPE IS NULL AND POSITION_VALUE IS NOT NULL))
);

CREATE INDEX ix_held_positions_run ON SYS_HELD_POSITIONS(PIPELINE_RUN_ID, HELD_POSITION_ID);
CREATE INDEX ix_held_positions_task_run ON SYS_HELD_POSITIONS(TASK_RUN_ID);
CREATE INDEX ix_held_positions_task ON SYS_HELD_POSITIONS(TASK_ID, CREATED_AT);
CREATE INDEX ix_held_positions_created ON SYS_HELD_POSITIONS(CREATED_AT, HELD_POSITION_ID);

-- Temporary warehouse tables that could not be dropped, and when they were dropped later.
CREATE TABLE AUD_SCRATCH_LEFTOVERS (
    SCRATCH_LEFTOVER_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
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
    CREATED_AT          TIMESTAMPTZ NOT NULL
);

CREATE INDEX ix_scratch_leftovers_target
ON AUD_SCRATCH_LEFTOVERS(PROJECT_ID, TARGET_KEY, SCRATCH_OBJECT, SCRATCH_LEFTOVER_ID);
CREATE INDEX ix_scratch_leftovers_retention
ON AUD_SCRATCH_LEFTOVERS(PROJECT_ID, CREATED_AT, SCRATCH_LEFTOVER_ID);

-- How many rows each load rule touched, per attempt, column and problem.
CREATE TABLE AUD_LOAD_RULE_COUNTS (
    LOAD_RULE_COUNT_ID BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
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
    CREATED_AT         TIMESTAMPTZ NOT NULL
);

CREATE INDEX ix_load_rule_counts_attempt ON AUD_LOAD_RULE_COUNTS(ATTEMPT_ID);
CREATE INDEX ix_load_rule_counts_task_run ON AUD_LOAD_RULE_COUNTS(TASK_RUN_ID);
CREATE INDEX ix_load_rule_counts_pipeline_run ON AUD_LOAD_RULE_COUNTS(PIPELINE_RUN_ID);
CREATE INDEX ix_load_rule_counts_retention
ON AUD_LOAD_RULE_COUNTS(PROJECT_ID, CREATED_AT, LOAD_RULE_COUNT_ID);

-- Each alert sent about a run, and the run's ending as the alert reported it.
CREATE TABLE AUD_ALERT_DELIVERIES (
    DELIVERY_ID       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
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
    CREATED_AT        TIMESTAMPTZ NOT NULL,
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
    VALID_FROM       TIMESTAMPTZ NOT NULL,
    VALID_TO         TIMESTAMPTZ NOT NULL,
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
    CREATED_AT       TIMESTAMPTZ,
    UPDATED_BY       VARCHAR,
    UPDATED_AT       TIMESTAMPTZ,
    ROW_CHANGED_AT   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_alert_channel_history_project
ON AUD_CFG_ALERT_CHANNELS_HISTORY(PROJECT_ID, VALID_TO)
WHERE CURRENT_FLAG='N';

-- Roles are named sets of actions. The four built-in roles keep the CAN_* meaning they had as
-- pipeline grant permissions; custom roles list their actions in CFG_ROLE_ACTIONS.
CREATE TABLE CFG_ROLES (
    ROLE_ID       BIGSERIAL PRIMARY KEY,
    ROLE_NAME     VARCHAR NOT NULL UNIQUE CHECK (length(trim(ROLE_NAME)) BETWEEN 1 AND 64),
    DESCRIPTION   VARCHAR,
    BUILT_IN_FLAG VARCHAR NOT NULL DEFAULT 'N' CHECK (BUILT_IN_FLAG IN ('Y','N')),
    ACTIVE_FLAG   VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY    VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY    VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT    TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- What each role may do, one action per row. ACTIVE_FLAG 'N' takes an action away without
-- deleting it.
CREATE TABLE CFG_ROLE_ACTIONS (
    ROLE_ACTION_ID BIGSERIAL PRIMARY KEY,
    ROLE_ID        BIGINT NOT NULL REFERENCES CFG_ROLES(ROLE_ID),
    ACTION_NAME    VARCHAR NOT NULL,
    ACTIVE_FLAG    VARCHAR NOT NULL DEFAULT 'Y' CHECK (ACTIVE_FLAG IN ('Y','N')),
    CREATED_BY     VARCHAR NOT NULL DEFAULT 'etl-craft',
    CREATED_AT     TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY     VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT     TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE UNIQUE INDEX ux_role_action ON CFG_ROLE_ACTIONS (ROLE_ID, ACTION_NAME) WHERE ACTIVE_FLAG='Y';

-- Who has which role or action, and where: the whole deployment, an environment, a project or
-- part of one.
CREATE TABLE CFG_ACCESS_GRANTS (
    ACCESS_GRANT_ID  BIGSERIAL PRIMARY KEY,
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
    CREATED_AT       TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UPDATED_BY       VARCHAR NOT NULL DEFAULT 'etl-craft',
    UPDATED_AT       TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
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
    VALID_FROM       TIMESTAMPTZ NOT NULL,
    VALID_TO         TIMESTAMPTZ NOT NULL,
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
    CREATED_AT       TIMESTAMPTZ,
    UPDATED_BY       VARCHAR,
    UPDATED_AT       TIMESTAMPTZ,
    ROW_CHANGED_AT   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX ix_access_grants_history_retention
ON AUD_CFG_ACCESS_GRANTS_HISTORY (PROJECT_ID, VALID_TO)
WHERE CURRENT_FLAG='N';

-- Actor-attributed versions of roles and their actions.
CREATE TABLE AUD_CFG_ROLES_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMPTZ NOT NULL,
    VALID_TO        TIMESTAMPTZ NOT NULL,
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
    CREATED_AT      TIMESTAMPTZ,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMPTZ,
    ROW_CHANGED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Actor-attributed versions of each action included in a custom role.
CREATE TABLE AUD_CFG_ROLE_ACTIONS_HISTORY (
    CHANGE_ID       BIGINT PRIMARY KEY,
    VALID_FROM      TIMESTAMPTZ NOT NULL,
    VALID_TO        TIMESTAMPTZ NOT NULL,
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
    CREATED_AT      TIMESTAMPTZ,
    UPDATED_BY      VARCHAR,
    UPDATED_AT      TIMESTAMPTZ,
    ROW_CHANGED_AT  TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- These references close a cycle, so they are added once both tables exist.
ALTER TABLE AUD_TASK_RUNS ADD
    FOREIGN KEY (PIPELINE_RUN_ID)
    REFERENCES AUD_PIPELINE_RUNS(PIPELINE_RUN_ID);

-- Stamps the audit columns on every CFG_ insert and update. CREATED_BY and CREATED_AT never
-- change after the insert. The values mean something only when every person and service
-- touching the Engine DB connects as its own role.
CREATE OR REPLACE FUNCTION trg_set_audit_columns()
RETURNS TRIGGER AS $$
BEGIN
    IF NEW.ACTIVE_FLAG IS NULL OR NEW.ACTIVE_FLAG NOT IN ('Y','N') THEN
        RAISE EXCEPTION
        USING MESSAGE=TG_TABLE_NAME || ': ACTIVE_FLAG=' || COALESCE(NEW.ACTIVE_FLAG,
            'NULL') || '; expected Y or N',
            ERRCODE='23514';
    END IF;
    IF TG_OP = 'INSERT' THEN
        NEW.CREATED_BY   := COALESCE(NULLIF(current_setting('etl_craft.actor', true), ''),
            'sql:' || session_user);
        NEW.CREATED_AT  := now();
        NEW.UPDATED_BY   := COALESCE(NULLIF(current_setting('etl_craft.actor', true), ''),
            'sql:' || session_user);
        NEW.UPDATED_AT   := now();
    ELSIF TG_OP = 'UPDATE' THEN
        NEW.CREATED_BY   := OLD.CREATED_BY;
        NEW.CREATED_AT  := OLD.CREATED_AT;
        NEW.UPDATED_BY   := COALESCE(NULLIF(current_setting('etl_craft.actor', true), ''),
            'sql:' || session_user);
        NEW.UPDATED_AT   := now();
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- A task dependency without DEPENDS_ON_PIPELINE_ID is on a task in the same pipeline.
CREATE OR REPLACE FUNCTION trg_default_depends_on_pipeline()
RETURNS TRIGGER AS $$
BEGIN
    IF NEW.DEPENDS_ON_PIPELINE_ID IS NULL THEN
        NEW.DEPENDS_ON_PIPELINE_ID := NEW.PIPELINE_ID;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- Require the transaction marker before changing protected rows or truncating a table.
CREATE OR REPLACE FUNCTION etl_craft_guard() RETURNS trigger AS $$
DECLARE
    row_project bigint;
    old_project bigint;
    primary_key text;
    policy text;
BEGIN
    IF TG_TABLE_NAME IN ('cfg_task_dependencies', 'cfg_pipeline_dependencies') AND (
        COALESCE(current_setting('etl_craft.actor', true), '') = ''
        OR COALESCE(current_setting('etl_craft.migration_project', true), '') <> ''
    ) THEN
        IF TG_TABLE_NAME = 'cfg_pipeline_dependencies' THEN
            RAISE EXCEPTION
                'CFG_PIPELINE_DEPENDENCIES is derived and written only by etl-craft; change CFG_PIPELINES.START_CONDITION and deploy'
                ;
        END IF;
        RAISE EXCEPTION
            'CFG_TASK_DEPENDENCIES is derived and written only by etl-craft; change CFG_TASKS.RUN_CONDITION and deploy'
            ;
    END IF;
    IF COALESCE(current_setting('etl_craft.actor', true), '') = '' THEN
        IF TG_OP NOT IN ('INSERT','UPDATE') THEN
            RAISE EXCEPTION
            USING MESSAGE=upper(TG_TABLE_NAME) || ': direct ' || TG_OP ||
                ' is refused: written only by etl-craft; use etl-craft commands'
                ;
        END IF;
        row_project := etl_craft_config_project(TG_TABLE_NAME, to_jsonb(NEW));
        IF row_project IS NULL THEN
            RAISE EXCEPTION
            USING MESSAGE=upper(TG_TABLE_NAME) ||
                ': admin, audit and history rows are written only by etl-craft; use the admin commands'
                ;
        END IF;
        IF TG_OP = 'UPDATE' THEN
            SELECT a.attname INTO primary_key FROM pg_index i JOIN pg_attribute a
                ON a.attrelid=i.indrelid AND a.attnum=ANY(i.indkey)
                WHERE i.indrelid=TG_RELID AND i.indisprimary ORDER BY a.attnum LIMIT 1;
            IF primary_key IS NULL OR to_jsonb(NEW)->primary_key IS DISTINCT
            FROM to_jsonb(OLD)->primary_key THEN
                RAISE EXCEPTION
                USING MESSAGE=upper(TG_TABLE_NAME) || '.' || COALESCE(upper(primary_key),
                    'primary key')
                    || '=' || COALESCE(to_jsonb(NEW)->>primary_key, 'NULL')
                    || ': direct primary-key change is refused; expected original identity '
                    || COALESCE(to_jsonb(OLD)->>primary_key,
                        'NULL') || '; keep the id and edit metadata fields';
            END IF;
            old_project := etl_craft_config_project(TG_TABLE_NAME, to_jsonb(OLD));
            IF old_project IS DISTINCT FROM row_project THEN
                RAISE EXCEPTION
                USING MESSAGE=upper(TG_TABLE_NAME) ||
                    ': moving PROJECT_ID is refused; use deploy in the correct project'
                    ;
            END IF;
        END IF;
        SELECT GOVERNANCE INTO policy FROM CFG_PROJECTS p WHERE p.PROJECT_ID=row_project;
        IF policy IS DISTINCT FROM 'RELAXED' THEN
            RAISE EXCEPTION
            USING MESSAGE=upper(TG_TABLE_NAME) || ': project ' || row_project || ' governance ' ||
                COALESCE(policy,
                'missing') ||
                ' refuses direct SQL: written only by etl-craft; use deploy or ask a deployment admin for RELAXED'
                ;
        END IF;
        RETURN NEW;
    END IF;
    IF COALESCE(current_setting('etl_craft.migration_project', true),
        '') <> '' AND pg_trigger_depth() = 1 THEN
        IF TG_OP = 'TRUNCATE' THEN
            RAISE EXCEPTION
            USING MESSAGE=upper(TG_TABLE_NAME) ||
                ': a project migration cannot TRUNCATE package tables'
                ;
        ELSIF TG_OP = 'DELETE' THEN
            row_project := etl_craft_config_project(TG_TABLE_NAME, to_jsonb(OLD));
        ELSE
            row_project := etl_craft_config_project(TG_TABLE_NAME, to_jsonb(NEW));
        END IF;
        IF row_project IS NULL THEN
            RAISE EXCEPTION
            USING MESSAGE=upper(TG_TABLE_NAME) ||
                ': a project migration cannot write admin, audit or history rows; use the admin commands'
                ;
        END IF;
        IF TG_OP = 'UPDATE' THEN
            old_project := etl_craft_config_project(TG_TABLE_NAME, to_jsonb(OLD));
        END IF;
        IF row_project::text <> current_setting('etl_craft.migration_project')
           OR old_project::text <> current_setting('etl_craft.migration_project') THEN
            RAISE EXCEPTION
            USING MESSAGE=upper(TG_TABLE_NAME) ||
                ': a project migration writes only its own project''s rows; found project ' 
                || COALESCE(old_project, row_project) || CASE WHEN old_project IS DISTINCT
                FROM row_project AND old_project IS NOT NULL THEN ' moving to ' || row_project
                    ELSE '' END
                || ', migrating project ' || current_setting('etl_craft.migration_project') ||
                    '; filter on (SELECT PROJECT_ID FROM ETL_CRAFT_PROJECT)'
                    ;
        END IF;
    END IF;
    IF COALESCE(current_setting('etl_craft.purpose', true),
        '') <> 'retention' AND TG_OP IN ('UPDATE',
        'DELETE',
        'TRUNCATE') THEN
        IF TG_TABLE_NAME IN ('aud_run_interventions',
            'aud_actions',
            'aud_consumed_runs',
            'aud_gate_decisions',
            'aud_task_events',
            'aud_consumed_files',
            'aud_event_file_decisions',
            'aud_consumed_keys',
            'aud_task_items',
            'aud_project_bundles',
            'sys_team_tables') THEN
            RAISE EXCEPTION
            USING MESSAGE = upper(TG_TABLE_NAME) || ' is append-only; use etl-craft retention';
        END IF;
        IF TG_TABLE_NAME ~ '^aud_cfg_.*_history$' THEN
            IF TG_OP <> 'UPDATE' THEN
                RAISE EXCEPTION
                USING MESSAGE = upper(TG_TABLE_NAME) || ' is append-only; use etl-craft retention';
            END IF;
            IF NOT (OLD.current_flag = 'Y' AND NEW.current_flag = 'N'
                    AND to_jsonb(NEW) - ARRAY['valid_to',
                        'current_flag'] = to_jsonb(OLD) - ARRAY['valid_to',
                        'current_flag']) THEN
                RAISE EXCEPTION
                USING MESSAGE = upper(TG_TABLE_NAME) ||
                    ' is append-only: a version changes only when the next one closes it'
                    ;
            END IF;
        END IF;
        IF TG_TABLE_NAME = 'aud_task_attempts' THEN
            IF TG_OP = 'TRUNCATE' THEN
                RAISE EXCEPTION
                    'AUD_TASK_ATTEMPTS terminal rows are immutable; queue a new attempt'
                    ;
            ELSIF OLD.STATUS NOT IN ('QUEUED','CLAIMED','RUNNING') AND NOT (
                TG_OP = 'UPDATE'
                AND (
                    (OLD.LOG_PATH IS NULL AND NEW.LOG_PATH IS NOT NULL
                     AND to_jsonb(NEW) - 'log_path' = to_jsonb(OLD) - 'log_path')
                    OR (((OLD.PEAK_MEMORY_BYTES IS NULL AND OLD.CPU_SECONDS IS NULL)
                          OR (NEW.PEAK_MEMORY_BYTES IS NOT DISTINCT FROM OLD.PEAK_MEMORY_BYTES
                              AND NEW.CPU_SECONDS IS NOT DISTINCT FROM OLD.CPU_SECONDS))
                        AND ((OLD.FIRST_ERROR_OFFSET IS NULL AND OLD.FIRST_ERROR_LINE IS NULL
                              AND NEW.FIRST_ERROR_OFFSET IS NOT NULL
                                  AND NEW.FIRST_ERROR_LINE IS NOT NULL
                              AND OLD.FIRST_ERROR_SEQUENCE IS NOT NULL)
                          OR (NEW.FIRST_ERROR_OFFSET IS NOT DISTINCT FROM OLD.FIRST_ERROR_OFFSET
                              AND NEW.FIRST_ERROR_LINE IS NOT DISTINCT FROM OLD.FIRST_ERROR_LINE))
                        AND ((OLD.LAST_ERROR_OFFSET IS NULL AND OLD.LAST_ERROR_LINE IS NULL
                              AND NEW.LAST_ERROR_OFFSET IS NOT NULL
                                  AND NEW.LAST_ERROR_LINE IS NOT NULL
                              AND OLD.LAST_ERROR_SEQUENCE IS NOT NULL)
                          OR (NEW.LAST_ERROR_OFFSET IS NOT DISTINCT FROM OLD.LAST_ERROR_OFFSET
                              AND NEW.LAST_ERROR_LINE IS NOT DISTINCT FROM OLD.LAST_ERROR_LINE))
                        AND (NEW.PEAK_MEMORY_BYTES IS DISTINCT FROM OLD.PEAK_MEMORY_BYTES
                          OR NEW.CPU_SECONDS IS DISTINCT FROM OLD.CPU_SECONDS
                          OR NEW.FIRST_ERROR_OFFSET IS DISTINCT FROM OLD.FIRST_ERROR_OFFSET
                          OR NEW.LAST_ERROR_OFFSET IS DISTINCT FROM OLD.LAST_ERROR_OFFSET)
                        AND to_jsonb(NEW) - ARRAY['peak_memory_bytes',
                            'cpu_seconds',
                            'first_error_offset',
                            'first_error_line',
                            'last_error_offset',
                            'last_error_line']
                          = to_jsonb(OLD) - ARRAY['peak_memory_bytes',
                              'cpu_seconds',
                              'first_error_offset',
                              'first_error_line',
                              'last_error_offset',
                              'last_error_line'])
                )
            ) THEN
                RAISE EXCEPTION
                    'AUD_TASK_ATTEMPTS terminal rows are immutable; queue a new attempt'
                    ;
            END IF;
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION etl_craft_metadata_change() RETURNS trigger AS $$
DECLARE
    saved_actor text := current_setting('etl_craft.actor', true);
    saved_kind text := current_setting('etl_craft.actor_kind', true);
    history text := quote_ident('aud_' || TG_TABLE_NAME || '_history');
    close_sql text := 'UPDATE ' || history || ' SET valid_to = now(), current_flag = ''N'' '
        || 'WHERE current_flag = ''Y'' AND ' || quote_ident(TG_ARGV[0]) || ' = ($1).' ||
            quote_ident(TG_ARGV[0]);
    insert_sql text := 'INSERT INTO ' || history || ' SELECT * FROM jsonb_populate_record(NULL::' ||
        history || ', $1)';
    stamp jsonb := jsonb_build_object(
        'change_id', nextval('etl_craft_change_id'), 'valid_from', now(), 'operation', TG_OP,
        'changed_by',
            COALESCE(NULLIF(saved_actor, ''), 'sql:' || session_user),
            'changed_by_type',
            COALESCE(NULLIF(saved_kind, ''), 'USER'),
        'migration', NULLIF(current_setting('etl_craft.migration', true), ''));
BEGIN
    IF TG_OP = 'UPDATE' AND to_jsonb(OLD) = to_jsonb(NEW) THEN RETURN NULL; END IF;
    PERFORM set_config('etl_craft.actor',
        COALESCE(NULLIF(saved_actor, ''), 'sql:' || session_user),
        true);
    PERFORM set_config('etl_craft.actor_kind', COALESCE(NULLIF(saved_kind, ''), 'USER'), true);
    IF TG_OP = 'DELETE' THEN
        EXECUTE close_sql USING OLD;
        EXECUTE insert_sql USING to_jsonb(OLD) || stamp
            || jsonb_build_object('valid_to', now(), 'current_flag', 'N');
    ELSE
        EXECUTE close_sql USING NEW;
        EXECUTE insert_sql USING to_jsonb(NEW) || stamp
            || jsonb_build_object('valid_to',
                '9999-12-31 23:59:59+00'::timestamptz,
                'current_flag',
                'Y');
    END IF;
    PERFORM set_config('etl_craft.actor', COALESCE(saved_actor, ''), true);
    PERFORM set_config('etl_craft.actor_kind', COALESCE(saved_kind, ''), true);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

-- Fill attribution when the engine inserts an action-bearing row.
CREATE OR REPLACE FUNCTION etl_craft_attribute() RETURNS trigger AS $$
BEGIN
    IF TG_TABLE_NAME = 'aud_pipeline_runs' THEN
        IF TG_OP = 'INSERT' THEN
            NEW.STARTED_BY := COALESCE(NEW.STARTED_BY, current_setting('etl_craft.actor'));
            NEW.STARTED_BY_TYPE := COALESCE(NEW.STARTED_BY_TYPE,
                current_setting('etl_craft.actor_kind'));
        END IF;
        IF NEW.ENDED_AT IS NOT NULL AND (TG_OP = 'INSERT' OR OLD.ENDED_AT IS NULL) THEN
            NEW.ENDED_BY := COALESCE(NEW.ENDED_BY, current_setting('etl_craft.actor'));
            NEW.ENDED_BY_TYPE := COALESCE(NEW.ENDED_BY_TYPE,
                current_setting('etl_craft.actor_kind'));
        END IF;
    ELSIF TG_TABLE_NAME IN ('aud_task_attempts','aud_run_interventions') AND TG_OP = 'INSERT' THEN
        NEW.REQUESTED_BY := COALESCE(NEW.REQUESTED_BY, current_setting('etl_craft.actor'));
        NEW.REQUESTED_BY_TYPE := COALESCE(NEW.REQUESTED_BY_TYPE,
            current_setting('etl_craft.actor_kind'));
    ELSIF TG_TABLE_NAME = 'aud_pauses' THEN
        IF TG_OP = 'INSERT' THEN
            NEW.PAUSED_BY_TYPE := COALESCE(NEW.PAUSED_BY_TYPE,
                current_setting('etl_craft.actor_kind'));
        END IF;
        IF NEW.RESUMED_AT IS NOT NULL AND (TG_OP = 'INSERT' OR OLD.RESUMED_AT IS NULL) THEN
            NEW.RESUMED_BY_TYPE := COALESCE(NEW.RESUMED_BY_TYPE,
                current_setting('etl_craft.actor_kind'));
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION etl_craft_notify_execution() RETURNS trigger AS $$
BEGIN
    PERFORM pg_notify('etl_craft_events', current_schema());
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION etl_craft_accounts_no_delete() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN
    RAISE EXCEPTION 'CFG_ACCOUNTS cannot be deleted; disable the account with ACTIVE_FLAG=N';
END;
$fn$;

CREATE FUNCTION etl_craft_lineage_history_guard() RETURNS trigger AS $$
BEGIN
    IF COALESCE(current_setting('etl_craft.actor', true), '') = '' THEN
        RAISE EXCEPTION
        USING MESSAGE = upper(TG_TABLE_NAME) ||
            ' is written only by etl-craft; record lineage with etl-craft lineage'
            ;
    END IF;
    IF TG_TABLE_NAME = 'aud_lineage_versions' AND TG_OP = 'UPDATE' THEN
        IF OLD.current_flag='Y' AND NEW.current_flag='N' AND NEW.valid_to >= OLD.valid_from
           AND to_jsonb(NEW) - ARRAY['valid_to',
               'current_flag'] = to_jsonb(OLD) - ARRAY['valid_to',
               'current_flag'] THEN
            RETURN NEW;
        END IF;
    END IF;
    RAISE EXCEPTION
    USING MESSAGE = upper(TG_TABLE_NAME) || ' rejects ' || TG_OP ||
        ': lineage history is append-only; only closing a current version is allowed; recompute with etl-craft lineage'
        ;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION etl_craft_attempt_ack_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF COALESCE(current_setting('etl_craft.actor', true), '') = '' THEN
        RAISE EXCEPTION
        USING MESSAGE = upper(TG_TABLE_NAME) ||
            ' is written only by etl-craft; use scoped controls or reconciliation'
            ;
    END IF;
    IF TG_OP = 'DELETE' AND current_setting('etl_craft.purpose',
        true) = 'retention' THEN RETURN OLD; END IF;
    RAISE EXCEPTION
        'attempt acknowledgement is immutable; record new evidence or use etl-craft retention'
        ;
END; $$;

CREATE FUNCTION etl_craft_control_identity_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF COALESCE(current_setting('etl_craft.actor', true), '') = '' THEN
        RAISE EXCEPTION
        USING MESSAGE = upper(TG_TABLE_NAME) ||
            ' is written only by etl-craft; use scoped controls or reconciliation'
            ;
    END IF;
    IF TG_OP IN ('DELETE','TRUNCATE') THEN
        IF current_setting('etl_craft.purpose', true) = 'retention' THEN RETURN OLD; END IF;
    ELSIF OLD.status <> 'COMPLETED' AND
        to_jsonb(NEW) - ARRAY['status','acknowledged_at','completed_at','message'] =
        to_jsonb(OLD) - ARRAY['status','acknowledged_at','completed_at','message'] THEN RETURN NEW;
    END IF;
    RAISE EXCEPTION
        'control request identity and completed outcome are immutable; submit a new control'
        ;
END; $$;

CREATE FUNCTION cfg_groups_no_delete() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN RAISE EXCEPTION 'CFG_GROUPS: use ACTIVE_FLAG=N instead of deleting'; END;
$fn$;

CREATE FUNCTION cfg_group_members_no_delete() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN RAISE EXCEPTION 'CFG_GROUP_MEMBERS: use ACTIVE_FLAG=N instead of deleting'; END;
$fn$;

CREATE FUNCTION etl_craft_guard_run_definition() RETURNS trigger AS $$
BEGIN
 IF OLD.METADATA_SNAPSHOT IS NOT NULL AND (NEW.BUNDLE_ID IS DISTINCT
 FROM OLD.BUNDLE_ID OR NEW.METADATA_VERSION IS DISTINCT
 FROM OLD.METADATA_VERSION OR NEW.METADATA_SNAPSHOT IS DISTINCT
 FROM OLD.METADATA_SNAPSHOT) THEN
  RAISE EXCEPTION 'run definition is immutable; start a new run';
 END IF;
 RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION etl_craft_config_project(table_name text, row_data jsonb)
RETURNS bigint LANGUAGE plpgsql AS $$
BEGIN
    CASE
        WHEN upper(table_name) IN ('CFG_PIPELINES','CFG_TABLES','CFG_CALENDARS') THEN
            RETURN (row_data->>'project_id')::bigint;
        WHEN upper(table_name) IN ('CFG_TASKS','CFG_BUSINESS_RULES','CFG_LOAD_RULES') THEN
            RETURN (SELECT p.PROJECT_ID
            FROM CFG_PIPELINES p
            WHERE p.PIPELINE_ID=(row_data->>'pipeline_id')::bigint);
        WHEN upper(table_name)='CFG_TASK_PARAMETERS' THEN
            RETURN (SELECT p.PROJECT_ID
            FROM CFG_TASKS t
            JOIN CFG_PIPELINES p
            ON p.PIPELINE_ID=t.PIPELINE_ID
            WHERE t.TASK_ID=(row_data->>'task_id')::bigint);
        WHEN upper(table_name)='CFG_COLUMNS' THEN
            RETURN (SELECT t.PROJECT_ID
            FROM CFG_TABLES t
            WHERE t.TABLE_ID=(row_data->>'table_id')::bigint);
        WHEN upper(table_name)='CFG_CALENDAR_HOLIDAYS' THEN
            RETURN (SELECT c.PROJECT_ID
            FROM CFG_CALENDARS c
            WHERE c.CALENDAR_ID=(row_data->>'calendar_id')::bigint);
        ELSE RETURN NULL;
    END CASE;
END; $$;

CREATE FUNCTION etl_craft_reparse_immutable() RETURNS trigger AS $$
BEGIN
 IF COALESCE(current_setting('etl_craft.purpose', true),'') <> 'retention' THEN
  RAISE EXCEPTION 'AUD_PIPELINE_REPARSES is append-only; use etl-craft retention';
 END IF;
 IF TG_OP='DELETE' THEN RETURN OLD; END IF;
 RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION etl_craft_pipeline_calendar_project() RETURNS trigger AS $$
BEGIN
    IF NEW.CALENDAR_ID IS NOT NULL AND (SELECT c.PROJECT_ID
    FROM CFG_CALENDARS c
    WHERE c.CALENDAR_ID=NEW.CALENDAR_ID) IS DISTINCT
    FROM NEW.PROJECT_ID THEN
        RAISE EXCEPTION
            'CFG_PIPELINES: CALENDAR_ID must name a calendar of the pipeline''s own project'
            ;
    END IF;
    RETURN NEW;
END; $$ LANGUAGE plpgsql;

CREATE FUNCTION etl_craft_upload_name_guard() RETURNS trigger AS $$
BEGIN
 IF NEW.STORED_NAME IS DISTINCT FROM OLD.STORED_NAME THEN
  RAISE EXCEPTION 'AUD_UPLOADS.STORED_NAME is immutable; receive a new upload';
 END IF;
 RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION etl_craft_seed_load_guard() RETURNS trigger AS $$
BEGIN
 IF COALESCE(current_setting('etl_craft.actor',true),'')='' THEN
  RAISE EXCEPTION 'audit rows are written only by etl-craft';
 END IF;
 IF TG_OP <> 'INSERT' THEN
  RAISE EXCEPTION 'AUD_SEED_LOADS is append-only';
 END IF;
 RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION etl_craft_erasure_guard() RETURNS trigger AS $$
BEGIN
 IF COALESCE(current_setting('etl_craft.actor',true),'')='' THEN
  RAISE EXCEPTION 'audit rows are written only by etl-craft';
 END IF;
 IF TG_OP IN ('DELETE','TRUNCATE') THEN
  RAISE EXCEPTION 'AUD_ERASURE_SUBJECTS rows cannot be deleted; use erase --lift';
 END IF;
 IF TG_OP='UPDATE' AND NOT (OLD.ACTIVE_FLAG='Y' AND NEW.ACTIVE_FLAG='N'
 AND (to_jsonb(NEW)-ARRAY['active_flag','lifted_by','lifted_at','lift_reason'])
 =(to_jsonb(OLD)-ARRAY['active_flag','lifted_by','lifted_at','lift_reason'])) THEN
  RAISE EXCEPTION 'AUD_ERASURE_SUBJECTS permits only one lift; re-register a new entry';
 END IF;
 RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION etl_craft_protection_event_guard() RETURNS trigger AS $$
BEGIN
 IF COALESCE(current_setting('etl_craft.actor',true),'')='' THEN
  RAISE EXCEPTION 'AUD_PROTECTION_EVENTS is written only by etl-craft';
 END IF;
 IF TG_OP <> 'INSERT' THEN RAISE EXCEPTION 'AUD_PROTECTION_EVENTS is append-only'; END IF;
 RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION etl_craft_privacy_check() RETURNS trigger AS $$
BEGIN
 PERFORM PROJECT_ID FROM CFG_PROJECTS WHERE PROJECT_ID=NEW.PROJECT_ID FOR UPDATE;
 IF COALESCE((SELECT MIN(PRIVACY_KEY_CHECK)
 FROM AUD_PROTECTION_EVENTS
 WHERE PROJECT_ID=NEW.PROJECT_ID)<>NEW.PRIVACY_KEY_CHECK, FALSE)
 OR COALESCE((SELECT MIN(PRIVACY_KEY_CHECK)
 FROM AUD_ERASURE_SUBJECTS
 WHERE PROJECT_ID=NEW.PROJECT_ID)<>NEW.PRIVACY_KEY_CHECK, FALSE) THEN
 RAISE EXCEPTION 'Privacy.Hmac_secret differs from project history; restore the original secret';
 END IF;
 RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- The label is set by the database when the row is inserted, so every insert path names a run.
CREATE OR REPLACE FUNCTION etl_craft_run_label() RETURNS trigger AS $$
BEGIN
    IF TG_TABLE_NAME = 'aud_pipeline_runs' THEN
        NEW.RUN_LABEL := (SELECT p.PIPELINE_CODE
        FROM CFG_PIPELINES p
        WHERE p.PIPELINE_ID = NEW.PIPELINE_ID)
            || '-' || to_char(NEW.STARTED_AT AT TIME ZONE 'UTC',
                'YYYY-MM-DD HH24:MI:SS') || '-' || NEW.PIPELINE_RUN_ID;
    ELSE
        NEW.TASK_RUN_LABEL := (SELECT p.PIPELINE_CODE || '-' || t.TASK_CODE
        FROM CFG_TASKS t
        JOIN CFG_PIPELINES p
        ON p.PIPELINE_ID = t.PIPELINE_ID
            WHERE t.TASK_ID = NEW.TASK_ID)
            || '-' || to_char(NEW.STARTED_AT AT TIME ZONE 'UTC',
                'YYYY-MM-DD HH24:MI:SS') || '-' || NEW.TASK_RUN_ID;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION etl_craft_run_overrides_immutable() RETURNS trigger AS $$
BEGIN
 IF TG_OP='DELETE' AND current_setting('etl_craft.purpose',
     true)='retention' THEN RETURN OLD; END IF;
 RAISE EXCEPTION 'run parameter overrides are immutable; start a new run'; END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION etl_craft_alert_deliveries_immutable() RETURNS trigger AS $$
BEGIN
 IF TG_OP='DELETE' AND current_setting('etl_craft.purpose',
     true)='retention' THEN RETURN OLD; END IF;
 RAISE EXCEPTION 'alert deliveries are append-only; inspect the alert task';
END;
$$ LANGUAGE plpgsql;

CREATE FUNCTION cfg_roles_no_delete() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN RAISE EXCEPTION 'CFG_ROLES: use ACTIVE_FLAG=N instead of deleting'; END;
$fn$;

CREATE FUNCTION cfg_role_actions_no_delete() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN RAISE EXCEPTION 'CFG_ROLE_ACTIONS: use ACTIVE_FLAG=N instead of deleting'; END;
$fn$;

CREATE FUNCTION cfg_access_grants_no_delete() RETURNS trigger LANGUAGE plpgsql AS $fn$
BEGIN RAISE EXCEPTION 'CFG_ACCESS_GRANTS: use ACTIVE_FLAG=N instead of deleting'; END;
$fn$;

-- Built-in rows: the default pool and project, the four built-in roles, the default
-- project's viewer and operator bindings, the first history version of each, and this
-- Engine DB's identity.

INSERT INTO CFG_POOLS (POOL_NAME, DESCRIPTION) VALUES ('default', 'Deployment default pool');

INSERT INTO CFG_PROJECTS (
    PROJECT_CODE, PROJECT_NAME, TIMEZONE, DEFAULT_POOL, MAX_RUNNING_TASKS,
    CREATED_BY, CREATED_AT, UPDATED_BY, UPDATED_AT
)
VALUES ('default', 'Default project', 'UTC', 'default', 8,
    current_setting('etl_craft.actor'), now(), current_setting('etl_craft.actor'), now());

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
SELECT nextval('etl_craft_change_id'),
    CREATED_AT,
    '9999-12-31 23:59:59+00:00',
    'Y',
    'INSERT',
    CREATED_BY,
    current_setting('etl_craft.actor_kind'), 'baseline-0.9.0',
    POOL_NAME, DESCRIPTION, ACTIVE_FLAG, CREATED_BY, CREATED_AT, UPDATED_BY, UPDATED_AT
FROM CFG_POOLS;

INSERT INTO AUD_CFG_PROJECTS_HISTORY (
    CHANGE_ID, VALID_FROM, VALID_TO, CURRENT_FLAG, OPERATION, CHANGED_BY, CHANGED_BY_TYPE,
    MIGRATION,
    PROJECT_ID, PROJECT_CODE, PROJECT_NAME, TIMEZONE, DEFAULT_POOL, MAX_RUNNING_TASKS,
    ACTIVE_FLAG, CREATED_BY, CREATED_AT, UPDATED_BY, UPDATED_AT
)
SELECT nextval('etl_craft_change_id'),
    CREATED_AT,
    '9999-12-31 23:59:59+00:00',
    'Y',
    'INSERT',
    CREATED_BY,
    current_setting('etl_craft.actor_kind'), 'baseline-0.9.0',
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
SELECT nextval('etl_craft_change_id'),
    CREATED_AT,
    '9999-12-31 23:59:59+00:00',
    'Y',
    'INSERT',
    CREATED_BY,
    current_setting('etl_craft.actor_kind'), 'baseline-0.9.0',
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
SELECT nextval('etl_craft_change_id'),
    CREATED_AT,
    '9999-12-31 23:59:59+00:00',
    'Y',
    'INSERT',
    CREATED_BY,
    current_setting('etl_craft.actor_kind'), 'baseline-0.9.0',
    ACCESS_GRANT_ID, GROUP_ID, ACCOUNT_ID, ACCOUNT_ROLE, ROLE_NAME, ACTION_NAME, ENVIRONMENT_TYPE,
    PROJECT_ID, PIPELINE_CODE, TAG, ACTIVE_FLAG, CREATED_BY, CREATED_AT, UPDATED_BY,
    UPDATED_AT
FROM CFG_ACCESS_GRANTS WHERE ACCESS_GRANT_ID = 2;

INSERT INTO SYS_ENGINE_IDENTITY (IDENTITY_ID, ENGINE_ID)
VALUES (1, replace(gen_random_uuid()::text, '-', ''));

CREATE TRIGGER trg_audit_cfg_pipelines
    BEFORE INSERT OR UPDATE ON CFG_PIPELINES
    FOR EACH ROW EXECUTE FUNCTION trg_set_audit_columns();

CREATE TRIGGER trg_actor_guard_cfg_pipelines
BEFORE INSERT OR UPDATE OR DELETE ON CFG_PIPELINES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_cfg_pipelines
BEFORE TRUNCATE
ON CFG_PIPELINES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_changes_cfg_pipelines
AFTER INSERT OR UPDATE OR DELETE ON CFG_PIPELINES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_metadata_change('pipeline_id');

-- A pipeline's calendar belongs to the pipeline's own project.
CREATE TRIGGER trg_pipelines_calendar_project
BEFORE INSERT OR UPDATE OF CALENDAR_ID, PROJECT_ID
ON CFG_PIPELINES
    FOR EACH ROW EXECUTE FUNCTION etl_craft_pipeline_calendar_project();

CREATE TRIGGER trg_audit_cfg_pipeline_dependencies
    BEFORE INSERT OR UPDATE ON CFG_PIPELINE_DEPENDENCIES
    FOR EACH ROW EXECUTE FUNCTION trg_set_audit_columns();

CREATE TRIGGER trg_actor_guard_cfg_pipeline_dependencies
BEFORE INSERT OR UPDATE OR DELETE ON CFG_PIPELINE_DEPENDENCIES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_cfg_pipeline_dependencies
BEFORE TRUNCATE
ON CFG_PIPELINE_DEPENDENCIES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_changes_cfg_pipeline_dependencies
AFTER INSERT OR UPDATE OR DELETE ON CFG_PIPELINE_DEPENDENCIES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_metadata_change('pipeline_dependency_id');

CREATE TRIGGER trg_audit_cfg_tasks
    BEFORE INSERT OR UPDATE ON CFG_TASKS
    FOR EACH ROW EXECUTE FUNCTION trg_set_audit_columns();

CREATE TRIGGER trg_actor_guard_cfg_tasks
BEFORE INSERT OR UPDATE OR DELETE ON CFG_TASKS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_cfg_tasks
BEFORE TRUNCATE
ON CFG_TASKS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_changes_cfg_tasks
AFTER INSERT OR UPDATE OR DELETE ON CFG_TASKS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_metadata_change('task_id');

CREATE TRIGGER trg_default_taskdep_pipeline
    BEFORE INSERT OR UPDATE ON CFG_TASK_DEPENDENCIES
    FOR EACH ROW EXECUTE FUNCTION trg_default_depends_on_pipeline();

CREATE TRIGGER trg_audit_cfg_task_dependencies
    BEFORE INSERT OR UPDATE ON CFG_TASK_DEPENDENCIES
    FOR EACH ROW EXECUTE FUNCTION trg_set_audit_columns();

CREATE TRIGGER trg_actor_guard_cfg_task_dependencies
BEFORE INSERT OR UPDATE OR DELETE ON CFG_TASK_DEPENDENCIES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_cfg_task_dependencies
BEFORE TRUNCATE
ON CFG_TASK_DEPENDENCIES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_changes_cfg_task_dependencies
AFTER INSERT OR UPDATE OR DELETE ON CFG_TASK_DEPENDENCIES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_metadata_change('task_dependency_id');

CREATE TRIGGER trg_audit_cfg_task_parameters
    BEFORE INSERT OR UPDATE ON CFG_TASK_PARAMETERS
    FOR EACH ROW EXECUTE FUNCTION trg_set_audit_columns();

CREATE TRIGGER trg_actor_guard_cfg_task_parameters
BEFORE INSERT OR UPDATE OR DELETE ON CFG_TASK_PARAMETERS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_cfg_task_parameters
BEFORE TRUNCATE
ON CFG_TASK_PARAMETERS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_changes_cfg_task_parameters
AFTER INSERT OR UPDATE OR DELETE ON CFG_TASK_PARAMETERS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_metadata_change('task_parameter_id');

CREATE TRIGGER trg_audit_cfg_business_rules
    BEFORE INSERT OR UPDATE ON CFG_BUSINESS_RULES
    FOR EACH ROW EXECUTE FUNCTION trg_set_audit_columns();

CREATE TRIGGER trg_actor_guard_cfg_business_rules
BEFORE INSERT OR UPDATE OR DELETE ON CFG_BUSINESS_RULES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_cfg_business_rules
BEFORE TRUNCATE
ON CFG_BUSINESS_RULES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_changes_cfg_business_rules
AFTER INSERT OR UPDATE OR DELETE ON CFG_BUSINESS_RULES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_metadata_change('business_rule_id');

CREATE TRIGGER trg_audit_cfg_load_rules
    BEFORE INSERT OR UPDATE ON CFG_LOAD_RULES
    FOR EACH ROW EXECUTE FUNCTION trg_set_audit_columns();

CREATE TRIGGER trg_actor_guard_cfg_load_rules
BEFORE INSERT OR UPDATE OR DELETE ON CFG_LOAD_RULES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_cfg_load_rules
BEFORE TRUNCATE
ON CFG_LOAD_RULES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_changes_cfg_load_rules
AFTER INSERT OR UPDATE OR DELETE ON CFG_LOAD_RULES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_metadata_change('load_rule_id');

CREATE TRIGGER trg_actor_guard_aud_cfg_load_rules_history
BEFORE INSERT OR UPDATE OR DELETE ON AUD_CFG_LOAD_RULES_HISTORY
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_cfg_load_rules_history
BEFORE TRUNCATE
ON AUD_CFG_LOAD_RULES_HISTORY
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_load_rule_counts
BEFORE INSERT OR UPDATE OR DELETE ON AUD_LOAD_RULE_COUNTS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_load_rule_counts
BEFORE TRUNCATE
ON AUD_LOAD_RULE_COUNTS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_project_bundles
BEFORE TRUNCATE
ON AUD_PROJECT_BUNDLES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_project_bundles
BEFORE INSERT OR UPDATE OR DELETE ON AUD_PROJECT_BUNDLES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_task_runs
BEFORE INSERT OR UPDATE OR DELETE ON AUD_TASK_RUNS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_task_runs
BEFORE TRUNCATE
ON AUD_TASK_RUNS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_run_label_aud_task_runs BEFORE INSERT ON AUD_TASK_RUNS
    FOR EACH ROW EXECUTE FUNCTION etl_craft_run_label();

CREATE TRIGGER trg_actor_guard_aud_pipeline_runs
BEFORE INSERT OR UPDATE OR DELETE ON AUD_PIPELINE_RUNS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_pipeline_runs
BEFORE TRUNCATE
ON AUD_PIPELINE_RUNS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_attribute_aud_pipeline_runs
BEFORE INSERT OR UPDATE ON AUD_PIPELINE_RUNS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_attribute();

CREATE TRIGGER trg_notify_aud_pipeline_runs
AFTER INSERT OR UPDATE OR DELETE ON aud_pipeline_runs
FOR EACH ROW
EXECUTE FUNCTION etl_craft_notify_execution();

CREATE TRIGGER trg_run_definition_immutable
BEFORE UPDATE ON AUD_PIPELINE_RUNS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard_run_definition();

CREATE TRIGGER trg_run_label_aud_pipeline_runs BEFORE INSERT ON AUD_PIPELINE_RUNS
    FOR EACH ROW EXECUTE FUNCTION etl_craft_run_label();

CREATE TRIGGER trg_actor_guard_aud_run_interventions
BEFORE INSERT OR UPDATE OR DELETE ON AUD_RUN_INTERVENTIONS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_run_interventions
BEFORE TRUNCATE
ON AUD_RUN_INTERVENTIONS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_attribute_aud_run_interventions
BEFORE INSERT OR UPDATE ON AUD_RUN_INTERVENTIONS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_attribute();

CREATE TRIGGER trg_actor_guard_aud_pauses
BEFORE INSERT OR UPDATE OR DELETE ON AUD_PAUSES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_pauses
BEFORE TRUNCATE
ON AUD_PAUSES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_attribute_aud_pauses
BEFORE INSERT OR UPDATE ON AUD_PAUSES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_attribute();

CREATE TRIGGER trg_notify_aud_pauses
AFTER INSERT OR UPDATE OR DELETE ON aud_pauses
FOR EACH ROW
EXECUTE FUNCTION etl_craft_notify_execution();

CREATE TRIGGER trg_actor_guard_aud_business_rule_runs
BEFORE INSERT OR UPDATE OR DELETE ON AUD_BUSINESS_RULE_RUNS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_business_rule_runs
BEFORE TRUNCATE
ON AUD_BUSINESS_RULE_RUNS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_business_rule_flags
BEFORE INSERT OR UPDATE OR DELETE ON AUD_BUSINESS_RULE_FLAGS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_business_rule_flags
BEFORE TRUNCATE
ON AUD_BUSINESS_RULE_FLAGS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_sys_schedule_cursors
BEFORE INSERT OR UPDATE OR DELETE ON SYS_SCHEDULE_CURSORS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_sys_schedule_cursors
BEFORE TRUNCATE
ON SYS_SCHEDULE_CURSORS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_sys_task_offsets
BEFORE INSERT OR UPDATE OR DELETE ON SYS_TASK_OFFSETS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_sys_task_offsets
BEFORE TRUNCATE
ON SYS_TASK_OFFSETS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_sys_lineage_cache
BEFORE INSERT OR UPDATE OR DELETE ON SYS_LINEAGE_CACHE
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_sys_lineage_cache
BEFORE TRUNCATE
ON SYS_LINEAGE_CACHE
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

-- Safe API token lifecycle versions with creation/update attribution; credential hashes are
-- excluded.
CREATE TRIGGER trg_actor_guard_aud_lineage_versions
BEFORE INSERT OR UPDATE OR DELETE ON AUD_LINEAGE_VERSIONS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_lineage_versions
BEFORE TRUNCATE
ON AUD_LINEAGE_VERSIONS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_lineage_versions_immutable
BEFORE UPDATE OR DELETE ON AUD_LINEAGE_VERSIONS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_lineage_history_guard();

CREATE TRIGGER trg_lineage_versions_truncate
BEFORE TRUNCATE
ON AUD_LINEAGE_VERSIONS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_lineage_history_guard();

CREATE TRIGGER trg_actor_guard_aud_lineage_version_edges
BEFORE INSERT OR UPDATE OR DELETE ON AUD_LINEAGE_VERSION_EDGES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_lineage_version_edges
BEFORE TRUNCATE
ON AUD_LINEAGE_VERSION_EDGES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_lineage_edges_immutable
BEFORE UPDATE OR DELETE ON AUD_LINEAGE_VERSION_EDGES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_lineage_history_guard();

CREATE TRIGGER trg_lineage_edges_truncate
BEFORE TRUNCATE
ON AUD_LINEAGE_VERSION_EDGES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_lineage_history_guard();

CREATE TRIGGER trg_actor_guard_aud_docs_publications
BEFORE INSERT OR UPDATE OR DELETE ON AUD_DOCS_PUBLICATIONS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_docs_publications
BEFORE TRUNCATE
ON AUD_DOCS_PUBLICATIONS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_task_documentation_versions
BEFORE INSERT OR UPDATE OR DELETE ON AUD_TASK_DOCUMENTATION_VERSIONS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_task_documentation_versions
BEFORE TRUNCATE
ON AUD_TASK_DOCUMENTATION_VERSIONS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_consumed_runs
BEFORE INSERT OR UPDATE OR DELETE ON AUD_CONSUMED_RUNS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_consumed_runs
BEFORE TRUNCATE
ON AUD_CONSUMED_RUNS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_task_attempts
BEFORE INSERT OR UPDATE OR DELETE ON AUD_TASK_ATTEMPTS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_task_attempts
BEFORE TRUNCATE
ON AUD_TASK_ATTEMPTS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_attribute_aud_task_attempts
BEFORE INSERT OR UPDATE ON AUD_TASK_ATTEMPTS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_attribute();

CREATE TRIGGER trg_notify_aud_task_attempts
AFTER INSERT OR UPDATE OR DELETE ON aud_task_attempts
FOR EACH ROW
EXECUTE FUNCTION etl_craft_notify_execution();

CREATE TRIGGER trg_actor_guard_aud_gate_decisions
BEFORE INSERT OR UPDATE OR DELETE ON AUD_GATE_DECISIONS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_gate_decisions
BEFORE TRUNCATE
ON AUD_GATE_DECISIONS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_actions
BEFORE TRUNCATE
ON AUD_ACTIONS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_actions
BEFORE INSERT OR UPDATE OR DELETE ON AUD_ACTIONS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_cfg_pipelines_history
BEFORE INSERT OR UPDATE OR DELETE ON AUD_CFG_PIPELINES_HISTORY
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_cfg_pipelines_history
BEFORE TRUNCATE
ON AUD_CFG_PIPELINES_HISTORY
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_cfg_pipeline_dependencies_history
BEFORE INSERT OR UPDATE OR DELETE ON AUD_CFG_PIPELINE_DEPENDENCIES_HISTORY
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_cfg_pipeline_dependencies_history
BEFORE TRUNCATE
ON AUD_CFG_PIPELINE_DEPENDENCIES_HISTORY
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_cfg_tasks_history
BEFORE INSERT OR UPDATE OR DELETE ON AUD_CFG_TASKS_HISTORY
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_cfg_tasks_history
BEFORE TRUNCATE
ON AUD_CFG_TASKS_HISTORY
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_cfg_task_dependencies_history
BEFORE INSERT OR UPDATE OR DELETE ON AUD_CFG_TASK_DEPENDENCIES_HISTORY
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_cfg_task_dependencies_history
BEFORE TRUNCATE
ON AUD_CFG_TASK_DEPENDENCIES_HISTORY
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_cfg_task_parameters_history
BEFORE INSERT OR UPDATE OR DELETE ON AUD_CFG_TASK_PARAMETERS_HISTORY
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_cfg_task_parameters_history
BEFORE TRUNCATE
ON AUD_CFG_TASK_PARAMETERS_HISTORY
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_cfg_business_rules_history
BEFORE INSERT OR UPDATE OR DELETE ON AUD_CFG_BUSINESS_RULES_HISTORY
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_cfg_business_rules_history
BEFORE TRUNCATE
ON AUD_CFG_BUSINESS_RULES_HISTORY
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_sys_targets
BEFORE INSERT OR UPDATE OR DELETE ON SYS_TARGETS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_sys_targets
BEFORE TRUNCATE
ON SYS_TARGETS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_sys_controllers
BEFORE INSERT OR UPDATE OR DELETE ON SYS_CONTROLLERS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_sys_controllers
BEFORE TRUNCATE
ON SYS_CONTROLLERS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_sys_gate_waits BEFORE INSERT OR UPDATE OR DELETE
ON SYS_GATE_WAITS FOR EACH ROW EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_sys_gate_waits BEFORE TRUNCATE ON SYS_GATE_WAITS
FOR EACH STATEMENT EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_accounts_no_delete BEFORE DELETE OR TRUNCATE ON CFG_ACCOUNTS
FOR EACH STATEMENT EXECUTE FUNCTION etl_craft_accounts_no_delete();

CREATE TRIGGER trg_actor_guard_cfg_api_tokens BEFORE INSERT OR UPDATE OR DELETE ON CFG_API_TOKENS
FOR EACH ROW EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_cfg_api_tokens BEFORE TRUNCATE ON CFG_API_TOKENS
FOR EACH STATEMENT EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_task_events
BEFORE INSERT OR UPDATE OR DELETE ON AUD_TASK_EVENTS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_task_events
BEFORE TRUNCATE
ON AUD_TASK_EVENTS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_consumed_files
BEFORE INSERT OR UPDATE OR DELETE ON AUD_CONSUMED_FILES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_consumed_files
BEFORE TRUNCATE
ON AUD_CONSUMED_FILES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_event_file_decisions
BEFORE INSERT OR UPDATE OR DELETE ON AUD_EVENT_FILE_DECISIONS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_event_file_decisions
BEFORE TRUNCATE
ON AUD_EVENT_FILE_DECISIONS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_attempt_ack_immutable BEFORE UPDATE OR DELETE ON AUD_ATTEMPT_END_CHECKS
FOR EACH ROW EXECUTE FUNCTION etl_craft_attempt_ack_guard();

CREATE TRIGGER trg_attempt_ack_truncate BEFORE TRUNCATE ON AUD_ATTEMPT_END_CHECKS
FOR EACH STATEMENT EXECUTE FUNCTION etl_craft_attempt_ack_guard();

CREATE TRIGGER trg_control_identity_immutable BEFORE UPDATE OR DELETE ON AUD_CONTROL_REQUESTS
FOR EACH ROW EXECUTE FUNCTION etl_craft_control_identity_guard();

CREATE TRIGGER trg_control_identity_truncate BEFORE TRUNCATE ON AUD_CONTROL_REQUESTS
FOR EACH STATEMENT EXECUTE FUNCTION etl_craft_control_identity_guard();

CREATE TRIGGER trg_cfg_groups_no_delete BEFORE DELETE OR TRUNCATE ON CFG_GROUPS
FOR EACH STATEMENT EXECUTE FUNCTION cfg_groups_no_delete();

CREATE TRIGGER trg_cfg_group_members_no_delete BEFORE DELETE OR TRUNCATE ON CFG_GROUP_MEMBERS
FOR EACH STATEMENT EXECUTE FUNCTION cfg_group_members_no_delete();

CREATE TRIGGER trg_actor_guard_aud_consumed_keys
BEFORE INSERT OR UPDATE OR DELETE ON AUD_CONSUMED_KEYS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_consumed_keys
BEFORE TRUNCATE
ON AUD_CONSUMED_KEYS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_task_items
BEFORE INSERT OR UPDATE OR DELETE ON AUD_TASK_ITEMS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_task_items
BEFORE TRUNCATE
ON AUD_TASK_ITEMS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_sys_connection_reservations
BEFORE INSERT OR UPDATE OR DELETE ON SYS_CONNECTION_RESERVATIONS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_sys_connection_reservations
BEFORE TRUNCATE
ON SYS_CONNECTION_RESERVATIONS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_sys_pending_log_deletions
BEFORE INSERT OR UPDATE OR DELETE ON SYS_PENDING_LOG_DELETIONS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_sys_pending_log_deletions
BEFORE TRUNCATE
ON SYS_PENDING_LOG_DELETIONS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_sys_last_purges
BEFORE INSERT OR UPDATE OR DELETE ON SYS_LAST_PURGES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_sys_last_purges
BEFORE TRUNCATE
ON SYS_LAST_PURGES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_sys_engine_identity
BEFORE INSERT OR UPDATE OR DELETE ON SYS_ENGINE_IDENTITY
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_sys_engine_identity
BEFORE TRUNCATE
ON SYS_ENGINE_IDENTITY
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_sys_pending_archives
BEFORE INSERT OR UPDATE OR DELETE ON SYS_PENDING_ARCHIVES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_sys_pending_archives
BEFORE TRUNCATE
ON SYS_PENDING_ARCHIVES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_pipeline_reparses
BEFORE INSERT OR UPDATE OR DELETE ON AUD_PIPELINE_REPARSES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_pipeline_reparses
BEFORE TRUNCATE
ON AUD_PIPELINE_REPARSES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_reparse_immutable
BEFORE UPDATE OR DELETE ON AUD_PIPELINE_REPARSES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_reparse_immutable();

CREATE TRIGGER trg_truncate_reparse_immutable
BEFORE TRUNCATE
ON AUD_PIPELINE_REPARSES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_reparse_immutable();

CREATE TRIGGER trg_actor_guard_sys_team_tables
BEFORE INSERT OR UPDATE OR DELETE ON SYS_TEAM_TABLES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_sys_team_tables
BEFORE TRUNCATE
ON SYS_TEAM_TABLES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_announcements
BEFORE INSERT OR UPDATE OR DELETE ON AUD_ANNOUNCEMENTS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_announcements
BEFORE TRUNCATE
ON AUD_ANNOUNCEMENTS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_actor_guard_aud_uploads BEFORE INSERT OR UPDATE OR DELETE
ON AUD_UPLOADS FOR EACH ROW EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_uploads
BEFORE TRUNCATE
ON AUD_UPLOADS
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_upload_stored_name BEFORE UPDATE OF STORED_NAME ON AUD_UPLOADS
FOR EACH ROW EXECUTE FUNCTION etl_craft_upload_name_guard();

CREATE TRIGGER trg_actor_guard_aud_seed_loads BEFORE INSERT OR UPDATE OR DELETE
ON AUD_SEED_LOADS FOR EACH ROW EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_seed_loads_immutable BEFORE UPDATE OR DELETE
ON AUD_SEED_LOADS FOR EACH ROW EXECUTE FUNCTION etl_craft_seed_load_guard();

CREATE TRIGGER trg_seed_loads_no_truncate BEFORE TRUNCATE
ON AUD_SEED_LOADS FOR EACH STATEMENT EXECUTE FUNCTION etl_craft_seed_load_guard();

CREATE TRIGGER trg_erasure_rules BEFORE INSERT OR UPDATE OR DELETE
ON AUD_ERASURE_SUBJECTS FOR EACH ROW EXECUTE FUNCTION etl_craft_erasure_guard();

CREATE TRIGGER trg_erasure_no_truncate BEFORE TRUNCATE ON AUD_ERASURE_SUBJECTS
FOR EACH STATEMENT EXECUTE FUNCTION etl_craft_erasure_guard();

CREATE TRIGGER trg_privacy_check_aud_erasure_subjects
BEFORE INSERT
ON AUD_ERASURE_SUBJECTS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_privacy_check();

CREATE TRIGGER trg_actor_guard_aud_protection_events BEFORE INSERT OR UPDATE OR DELETE
ON AUD_PROTECTION_EVENTS FOR EACH ROW EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_protection_events_immutable BEFORE UPDATE OR DELETE
ON AUD_PROTECTION_EVENTS FOR EACH ROW EXECUTE FUNCTION etl_craft_protection_event_guard();

CREATE TRIGGER trg_protection_events_no_truncate BEFORE TRUNCATE
ON AUD_PROTECTION_EVENTS FOR EACH STATEMENT EXECUTE FUNCTION etl_craft_protection_event_guard();

CREATE TRIGGER trg_privacy_check_aud_protection_events
BEFORE INSERT
ON AUD_PROTECTION_EVENTS
FOR EACH ROW
EXECUTE FUNCTION etl_craft_privacy_check();

CREATE TRIGGER trg_actor_guard_aud_run_parameter_overrides
BEFORE INSERT OR UPDATE OR DELETE ON AUD_RUN_PARAMETER_OVERRIDES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_truncate_aud_run_parameter_overrides
BEFORE TRUNCATE
ON AUD_RUN_PARAMETER_OVERRIDES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_guard();

CREATE TRIGGER trg_run_overrides_immutable
BEFORE UPDATE OR DELETE ON AUD_RUN_PARAMETER_OVERRIDES
FOR EACH ROW
EXECUTE FUNCTION etl_craft_run_overrides_immutable();

CREATE TRIGGER trg_zz_run_overrides_truncate
BEFORE TRUNCATE
ON AUD_RUN_PARAMETER_OVERRIDES
FOR EACH STATEMENT
EXECUTE FUNCTION etl_craft_run_overrides_immutable();

CREATE TRIGGER trg_cfg_roles_no_delete BEFORE DELETE OR TRUNCATE ON CFG_ROLES
FOR EACH STATEMENT EXECUTE FUNCTION cfg_roles_no_delete();

CREATE TRIGGER trg_cfg_role_actions_no_delete BEFORE DELETE OR TRUNCATE ON CFG_ROLE_ACTIONS
FOR EACH STATEMENT EXECUTE FUNCTION cfg_role_actions_no_delete();

CREATE TRIGGER trg_cfg_access_grants_no_delete BEFORE DELETE OR TRUNCATE ON CFG_ACCESS_GRANTS
FOR EACH STATEMENT EXECUTE FUNCTION cfg_access_grants_no_delete();
