"""Set-based PostgreSQL run history for catalog plan and write-cost measurements."""

from sqlalchemy import inspect, text

from fixtures.upgrade_rows import historical_rows

STAMP = "TIMESTAMPTZ '2025-01-01 00:00:00+00'"
RUNS = "generate_series(1,:pipelines) p CROSS JOIN generate_series(1,:days) d"
TASKS = "generate_series(1,:pipelines) p CROSS JOIN generate_series(1,:tasks) t"
RUN_ID = "((p-1)*:days+d)"
TASK_ID = "((p-1)*:tasks+t)"
TASK_RUN_ID = f"(({RUN_ID}-1)*:tasks+t)"
DAY = f"({STAMP}+(d-1)*INTERVAL '1 day')"

# Every run has its own task/attempt identity; completed days dominate the live working set.
SEEDS = [
    (
        "CFG_ALERT_CHANNELS",
        "CHANNEL_ID,PROJECT_ID,CHANNEL_NAME,KIND,URL_SECRET,SIGNING_SECRET,DEFAULT_ALERT_ON",
        "p,1,'channel_'||p,'WEBHOOK','WEBHOOK_URL','WEBHOOK_KEY','FAILURE'",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_ERASURE_SUBJECTS",
        "PROJECT_ID,TABLE_NAME,COLUMN_NAME,SUBJECT_KEY,KEY_HMAC,ACTIVE_FLAG,REASON,"
        "CREATED_BY,CREATED_AT,LIFTED_BY,LIFTED_AT,LIFT_REASON,KEY_CHECK",
        f"1,'warehouse.plan.table_'||p,'person','private-'||p,"
        "lpad((p*10+d)::text,64,'0'),CASE WHEN d=10 THEN 'Y' ELSE 'N' END,'request',"
        f"'plan',{STAMP},CASE WHEN d=10 THEN NULL ELSE 'plan' END,"
        f"CASE WHEN d=10 THEN NULL ELSE {STAMP} END,"
        "CASE WHEN d=10 THEN NULL ELSE 'lifted' END,repeat('c',64)",
        "generate_series(1,:pipelines) p CROSS JOIN generate_series(1,10) d",
    ),
    (
        "AUD_SEED_LOADS",
        "PROJECT_ID,CATALOG_NAME,SCHEMA_NAME,TABLE_NAME,CONTENT_SHA256,SEED_LOAD_ID,STATUS,ERROR_MESSAGE,CREATED_BY,CREATED_AT",
        f"1,'warehouse','plan','table_'||p,repeat('a',64),p::text,'LOADED',NULL,'plan',{STAMP}",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_CLONE_STATE",
        "MIRROR_ID,TABLE_NAME,SCHEMA_SHA256,INITIALIZED,COPIED_AT",
        f"'mirror-'||p,'table-'||p,'schema',1,{STAMP}",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_CLONE_CHANGES",
        "MIRROR_ID,TABLE_NAME,ROW_KEY,VERSION",
        "'mirror-'||p,'table-'||p,'['||p||']','version'",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_RETENTION_ARCHIVES",
        "PROJECT_ID,BATCH_ID,DESTINATION,SCHEMA_NAME,BODY,CREATED_AT",
        f"1,'batch','destination','history','{{}}',{STAMP}",
        "generate_series(1,1) p",
    ),
    (
        "AUD_RETENTION_TICKS",
        "PROJECT_ID,PURGED_ON",
        f"1,{STAMP}::date",
        "generate_series(1,1) p",
    ),
    (
        "AUD_RETENTION_FILES",
        "ATTEMPT_ID,PROJECT_ID,LOG_PATH,RECORDED_AT",
        f"p,1,'/plan/log-'||p,{STAMP}",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_CONNECTION_RESERVATIONS",
        "RESERVATION_ID,ROLE,HOST,PID,BIRTH_TIME,POOL_CONNECTIONS,SESSION_CONNECTIONS,LOCAL_TASK_CONNECTIONS,BACKEND_PID,BACKEND_STARTED_AT,STARTED_AT,HEARTBEAT_AT,EXPIRES_AT,STOPPED_AT,ACTOR,ACTOR_KIND",
        f"p::text,'UI','plan',p,1,10,2,0,p,{STAMP},{STAMP},{STAMP},{STAMP},{STAMP},'plan','SYSTEM'",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_PROJECT_BUNDLES",
        "BUNDLE_ID,MANIFEST,CREATED_BY,CREATED_AT,CONNECTIONS_APPROVED_FLAG",
        f"lpad(p::text,64,'0'),'{{}}','plan',{STAMP},'Y'",
        "generate_series(1,:pipelines) p",
    ),
    (
        "CFG_PIPELINES",
        "PIPELINE_ID,PIPELINE_CODE,PIPELINE_NAME,REFRESH_TYPE,RUN_SCHEDULE,START_CONDITION",
        "p,'PLAN_'||p,'Plan '||p,'FULL','0 0 * * *',"
        "CASE WHEN p>1 THEN 'PLAN_'||(p-1)||'.SUCCESS' END",
        "generate_series(1,:pipelines) p",
    ),
    (
        "CFG_ROLES",
        "ROLE_ID,ROLE_NAME,DESCRIPTION",
        "1000000+p,'plan-role-'||p,'Plan role '||p",
        "generate_series(1,:pipelines) p",
    ),
    (
        "CFG_ROLE_ACTIONS",
        "ROLE_ACTION_ID,ROLE_ID,ACTION_NAME",
        "1000000+p,1000000+p,'run'",
        "generate_series(1,:pipelines) p",
    ),
    (
        "CFG_ACCESS_BINDINGS",
        "BINDING_ID,GRANTEE_ROLE,ROLE_NAME,PROJECT_ID,PIPELINE_CODE",
        "1000000+p,'viewer','plan-role-'||p,1,'PLAN_'||p",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_PIPELINE_REPARSES",
        "REPARSE_ID,PROJECT_ID,PIPELINE_ID,REPARSED_AT,ACTOR,ACTOR_KIND,STATUS,"
        "METADATA_VERSION,METADATA_SNAPSHOT,BUNDLE_ID,FINDINGS",
        f"{RUN_ID},1,p,{DAY},'plan','SYSTEM','SUCCESS',repeat('a',64),"
        "jsonb_build_object('CFG_PIPELINES',jsonb_build_object('rows',"
        "jsonb_build_array(jsonb_build_object('pipeline_id',p,'run_schedule','0 0 * * *'))))::text,"
        "lpad(p::text,64,'0'),'[]'",
        RUNS,
    ),
    (
        "CFG_TABLES",
        "TABLE_ID,SCHEMA_NAME,TABLE_NAME",
        "p,'plan','table_'||p",
        "generate_series(1,:pipelines) p",
    ),
    (
        "CFG_TASKS",
        "TASK_ID,PIPELINE_ID,TASK_CODE,TASK_TYPE,HANDLER,TARGET_TABLE_ID",
        f"{TASK_ID},p,'task_'||t,'ETL','SQL',p",
        TASKS,
    ),
    (
        "CFG_TASK_PARAMETERS",
        "TASK_ID,PARAMETER_NAME,PARAMETER_VALUE",
        f"{TASK_ID},'SQL_ACTION','SCD1_MERGE'",
        TASKS,
    ),
    (
        "CFG_PIPELINE_DEPENDENCY",
        "PIPELINE_DEPENDENCY_ID,PIPELINE_ID,DEPENDS_ON_PIPELINE_ID",
        "p,p,p-1",
        "generate_series(2,:pipelines) p",
    ),
    (
        "CFG_TASK_DEPENDENCY",
        "TASK_DEPENDENCY_ID,PIPELINE_ID,TASK_ID,DEPENDS_ON_PIPELINE_ID,DEPENDS_ON_TASK_ID",
        f"{TASK_ID},p,{TASK_ID},p,{TASK_ID}-1",
        TASKS + " WHERE t>1",
    ),
    (
        "CFG_BUSINESS_RULES",
        "BUSINESS_RULE_ID,BUSINESS_RULE_NAME,PIPELINE_ID,TASK_ID,BUSINESS_RULE_TYPE,BUSINESS_RULE_KEY_COLUMN,BUSINESS_RULE_SQL,TARGET_TABLE_ID,SEQUENCE_NUMBER",
        "p,'rule_'||p,p,(p-1)*:tasks+1,'REPORT','id','SELECT 1 AS id',p,1",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_PIPELINES_RUN_LOG",
        "PIPELINE_RUN_ID,PIPELINE_ID,START_DATE,END_DATE,STATUS,RUN_KEY,TRIGGER_KIND",
        f"{RUN_ID},p,{DAY},{DAY}+INTERVAL '1 hour',"
        "CASE WHEN d=:days AND p%100=1 THEN 'QUEUED' ELSE 'SUCCESS' END,"
        f"'schedule:'||{DAY}::text,'SCHEDULE'",
        RUNS,
    ),
    (
        "AUD_TASK_RUN_LOG",
        "TASK_RUN_ID,TASK_ID,PIPELINE_RUN_ID,START_DATE,END_DATE,STATUS,DUPLICATE_COUNT",
        f"{TASK_RUN_ID},{TASK_ID},{RUN_ID},{DAY},{DAY}+INTERVAL '1 minute','SUCCESS',"
        "CAST(t%3 AS BIGINT)",
        RUNS + " CROSS JOIN generate_series(1,:tasks) t",
    ),
    (
        "AUD_TASK_ATTEMPTS",
        "ATTEMPT_ID,TASK_RUN_ID,ATTEMPT_NUMBER,STATUS,OWNER_ID,STARTED_AT,ENDED_AT,LEASE_EXPIRES_AT,FAILURE_SOURCE,DUPLICATE_COUNT",
        f"{TASK_RUN_ID},{TASK_RUN_ID},1,"
        "CASE WHEN d=:days AND p%100=1 AND t=1 THEN 'QUEUED' ELSE 'SUCCESS' END,"
        f"'plan',{DAY},{DAY}+INTERVAL '1 minute',{DAY}+INTERVAL '1 minute',"
        "CASE WHEN d%10=0 THEN 'WAREHOUSE' END,CAST(t%3 AS BIGINT)",
        RUNS + " CROSS JOIN generate_series(1,:tasks) t",
    ),
    (
        "AUD_GATE_DECISIONS",
        "PIPELINE_RUN_ID,PIPELINE_DEPENDENCY_ID,SELECTED_PIPELINE_RUN_ID,RESULT,REASON,DECIDED_AT",
        f"{RUN_ID},p,{RUN_ID}-:days,'SATISFIED','plan',{DAY}",
        RUNS + " WHERE p>1",
    ),
    (
        "AUD_DEPENDENCY_CONSUMPTION",
        "PIPELINE_DEPENDENCY_ID,PIPELINE_ID,PIPELINE_RUN_ID,DEPENDS_ON_PIPELINE_ID,CONSUMED_PIPELINE_RUN_ID,CONSUMED_AT",
        f"p,p,{RUN_ID},p-1,{RUN_ID}-:days,{DAY}",
        RUNS + " WHERE p>1",
    ),
    (
        "AUD_GATE_DECISIONS",
        "PIPELINE_RUN_ID,ATTEMPT_ID,TASK_DEPENDENCY_ID,SELECTED_PIPELINE_RUN_ID,SELECTED_TASK_RUN_ID,RESULT,REASON,DECIDED_AT",
        f"{RUN_ID},({RUN_ID}-1)*:tasks+2,(p-1)*:tasks+2,{RUN_ID},({RUN_ID}-1)*:tasks+1,'SATISFIED','plan',{DAY}",
        RUNS,
    ),
    (
        "AUD_DEPENDENCY_CONSUMPTION",
        "TASK_DEPENDENCY_ID,PIPELINE_ID,PIPELINE_RUN_ID,TASK_ID,DEPENDS_ON_PIPELINE_ID,CONSUMED_PIPELINE_RUN_ID,CONSUMED_TASK_RUN_ID,CONSUMED_AT",
        f"(p-1)*:tasks+2,p,{RUN_ID},(p-1)*:tasks+2,p,{RUN_ID},({RUN_ID}-1)*:tasks+1,{DAY}",
        RUNS,
    ),
    (
        "AUD_ACTIONS",
        "PIPELINE_ID,PIPELINE_RUN_ID,STARTED_AT,ENDED_AT,ACTOR,ACTOR_KIND,HOST,COMMAND,ARGUMENTS,OUTCOME",
        f"p,{RUN_ID},{DAY},{DAY},'plan','SYSTEM','plan','run','{{}}','SUCCESS'",
        RUNS,
    ),
    (
        "AUD_RUN_INTERVENTIONS",
        "PIPELINE_ID,PIPELINE_RUN_ID,ACTION,REASON,REQUESTED_BY,REQUESTED_AT",
        f"p,{RUN_ID},'MARK','plan','plan',{DAY}",
        RUNS,
    ),
    (
        "AUD_PIPELINE_PAUSES",
        "PIPELINE_ID,PAUSED_AT,PAUSED_BY,REASON,RESUMED_AT,ACTIVE_RUNS",
        f"p,{DAY},'plan','plan',{DAY}+INTERVAL '1 minute','FINISH'",
        RUNS,
    ),
    (
        "AUD_ANNOUNCEMENTS",
        "LEVEL,MESSAGE,STARTS_AT,REASON,CREATED_BY,CREATED_BY_KIND,CREATED_AT,ENDED_BY,ENDED_BY_KIND,ENDED_AT",
        f"'INFO','plan',{DAY},'plan','plan','SYSTEM',{DAY},'plan','SYSTEM',{DAY}",
        RUNS,
    ),
    (
        "AUD_UPLOADS",
        "PIPELINE_ID,ACCOUNT,FILE_NAME,STORED_NAME,SHA256,SIZE_BYTES,PIPELINE_RUN_ID,STATUS,UPLOADED_AT,TAKEN_AT,ENDED_AT",
        f"p,'plan','plan.csv','1-plan.csv',md5({RUN_ID}::text)||md5(p::text),1,{RUN_ID},'LOADED',{DAY},{DAY},{DAY}",
        RUNS,
    ),
    (
        "AUD_PROTECTION_EVENTS",
        "PROJECT_ID,TARGET_ID,REQUEST_ID,ATTEMPT_ID,KIND,KEY_HASH,COLUMN_NAMES,VALUE_HASHES,STATUS,CREATED_BY,CREATED_AT,UPLOAD_ID,KEY_CHECK",
        """1,'"warehouse"."plan"."table_'||p||'"',"""
        "'00000000-0000-0000-0000-'||lpad((p*10+d)::text,12,'0'),"
        "CASE WHEN p%2=0 THEN NULL ELSE ((p-1)*:days+d-1)*:tasks+1 END,'KEY',"
        "CASE WHEN s=1 THEN repeat('a',64) END,"
        """CASE WHEN s=1 THEN '["id"]' ELSE '[]' END,"""
        """CASE WHEN s=1 THEN '["'||repeat('b',64)||'"]' ELSE '[]' END,"""
        f"CASE WHEN s=1 THEN 'PENDING' ELSE 'COMMITTED' END,'plan',{STAMP},"
        "((p-1)*:days+d),repeat('c',64)",
        "generate_series(1,:pipelines) p CROSS JOIN generate_series(1,10) d "
        "CROSS JOIN generate_series(1,2) s WHERE d<10 OR s=1 ORDER BY d,p,s",
    ),
    (
        "AUD_CONTROL_REQUESTS",
        "REQUEST_KEY,PIPELINE_RUN_ID,ACTION,STATUS,ATTEMPT_IDS,REQUESTED_BY,REQUESTED_BY_KIND,REASON,REQUESTED_AT,MESSAGE",
        f"'plan:'||{RUN_ID},{RUN_ID},'STOP','COMPLETED','[]','plan','SYSTEM','plan',{DAY},'plan'",
        RUNS,
    ),
    (
        "AUD_GATE_WAITS",
        "PIPELINE_RUN_ID,FIRST_CHECK_AT,NEXT_CHECK_AT,LOOKS,WAIT_UNTIL",
        f"{RUN_ID},{DAY},{DAY},1,{DAY}+INTERVAL '1 hour'",
        RUNS,
    ),
    (
        "AUD_CONTROLLERS",
        "HOST,PID,VERSION,STARTED_AT,HEARTBEAT_AT,STOPPED_AT,STARTED_BY,STARTED_BY_KIND",
        f"'plan',1,'plan',{DAY},{DAY},{DAY},'plan','SYSTEM'",
        RUNS,
    ),
    (
        "AUD_BUSINESS_RULES_RUN_LOG",
        "BUSINESS_RULE_RUN_ID,BUSINESS_RULE_ID,TASK_RUN_ID,STATUS",
        f"{RUN_ID},p,({RUN_ID}-1)*:tasks+1,'SUCCESS'",
        RUNS,
    ),
    (
        "AUD_BUSINESS_RULES_RESULTS",
        "BUSINESS_RULE_RUN_ID,BUSINESS_RULE_ID,BUSINESS_RULE_KEY,STATUS,TARGET_SCHEMA_NAME,TARGET_TABLE_NAME",
        f"{RUN_ID},p,'key_'||d,'REPORT','plan','table_'||p",
        RUNS,
    ),
    (
        "AUD_TASK_OFFSET_TRACKER",
        "TASK_ID,OFFSET_TYPE,OFFSET_VALUE",
        f"{TASK_ID},'NUMBER','17'",
        TASKS,
    ),
    (
        "AUD_SCHEDULE_CURSORS",
        "PIPELINE_ID,LAST_TICK_KEY,UPDATED_AT",
        f"p,'schedule:2025-01-01T00:00:00+00:00',{STAMP}",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_COLUMN_LINEAGE",
        "TASK_ID,SOURCE_SQL_HASH,TARGET_SCHEMA_NAME,TARGET_TABLE_NAME,TARGET_COLUMN",
        f"{TASK_ID},'plan','plan','table_'||p,'column_'||t",
        TASKS,
    ),
    (
        "AUD_LINEAGE_VERSIONS",
        "LINEAGE_VERSION_ID,TARGET_SCHEMA_NAME,TARGET_TABLE_NAME,VERSION_NUMBER,EDGES_HASH,VALID_FROM,VALID_TO,CURRENT_FLAG",
        f"{RUN_ID},'plan','table_'||p,d,'plan',{DAY},{DAY}+INTERVAL '1 day',"
        "CASE WHEN d=:days THEN 'Y' ELSE 'N' END",
        RUNS,
    ),
    (
        "AUD_LINEAGE_VERSION_EDGES",
        "LINEAGE_VERSION_ID,TASK_ID,TARGET_COLUMN",
        f"{RUN_ID},(p-1)*:tasks+1,'id'",
        RUNS,
    ),
    (
        "AUD_TASK_DOCUMENTATION",
        "TASK_ID,VERSION,DOCUMENTATION_HASH,DOCUMENTATION",
        "(p-1)*:tasks+1,d,'plan','plan'",
        RUNS,
    ),
    (
        "AUD_DOCS_PUBLICATION",
        "PUBLISHED_URL",
        "'https://plan.example/'||p",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_TARGET_HASH_VERSION",
        "TARGET_CATALOG_NAME,TARGET_SCHEMA_NAME,TARGET_TABLE_NAME,HASH_VERSION,RECOMPUTED_AT",
        f"'','plan','table_'||p,2,{STAMP}",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_TARGET_VIEW_STATEMENT",
        "TARGET_CATALOG_NAME,TARGET_SCHEMA_NAME,TARGET_TABLE_NAME,STATEMENT_SHA256,RECORDED_AT",
        f"'','plan','table_'||p,'plan',{STAMP}",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_TASK_EVENTS",
        "TASK_RUN_ID,EVIDENCE",
        f"{TASK_RUN_ID},'{{}}'",
        RUNS + " CROSS JOIN generate_series(1,1) t",
    ),
    (
        "AUD_EVENT_FILES",
        "TASK_ID,FILE_PATH,TASK_RUN_ID",
        f"{TASK_ID},'plan/'||d,{TASK_RUN_ID}",
        RUNS + " CROSS JOIN generate_series(1,1) t",
    ),
    (
        "AUD_EVENT_FILE_DECISIONS",
        "TASK_ID,FILE_PATH,VALIDATION_TASK_RUN_ID,SHA256,SIZE_BYTES,STATUS,REASON",
        f"{TASK_ID},'plan/'||d,{TASK_RUN_ID},repeat('a',64),1,'ACCEPTED',NULL",
        RUNS + " CROSS JOIN generate_series(1,1) t",
    ),
    (
        "AUD_TASK_ITEMS",
        "REPORT_ID,TASK_RUN_ID,ATTEMPT_ID,ITEM_KEY,ITEM_ATTEMPT_NUMBER,STATUS,ROW_COUNT,CREATED_BY,CREATED_AT",
        f"'item-'||{TASK_RUN_ID},{TASK_RUN_ID},{TASK_RUN_ID},'page',1,'SUCCESS',1,'plan',{DAY}",
        RUNS + " CROSS JOIN generate_series(1,1) t",
    ),
    (
        "AUD_EVENT_KEYS",
        "TASK_ID,EVENT_KEY,TASK_RUN_ID,CREATED_BY,CREATED_AT",
        f"{TASK_ID},'signal/'||d,{TASK_RUN_ID},'plan',{DAY}",
        RUNS + " CROSS JOIN generate_series(1,1) t",
    ),
    (
        "AUD_HELD_POSITIONS",
        "PIPELINE_RUN_ID,TASK_ID,TASK_RUN_ID,KIND,OFFSET_TYPE,VALUE,CREATED_BY,CREATED_BY_KIND,"
        "CREATED_AT",
        f"{RUN_ID},{TASK_ID},{TASK_RUN_ID},'OFFSET','NUMBER',d::text,'plan','SYSTEM',{DAY}",
        RUNS + " CROSS JOIN generate_series(1,1) t",
    ),
    (
        "AUD_ATTEMPT_ACKNOWLEDGEMENTS",
        "ATTEMPT_ID,KIND,OBSERVED_AT",
        f"{TASK_RUN_ID},'PROCESS',{DAY}",
        RUNS + " CROSS JOIN generate_series(1,1) t",
    ),
    (
        "AUD_LOAD_RULE_COUNTS",
        "PROJECT_ID,PIPELINE_RUN_ID,TASK_RUN_ID,ATTEMPT_ID,COLUMN_NAME,PROBLEM,ACTION,"
        "ROW_COUNT,CREATED_BY,CREATED_BY_KIND,CREATED_AT",
        f"1,{RUN_ID},{TASK_RUN_ID},{TASK_RUN_ID},'order_date','BAD_DATE','REJECT',1,"
        f"'plan','SYSTEM',{DAY}",
        RUNS + " CROSS JOIN generate_series(1,1) t",
    ),
    (
        "CFG_ACCOUNTS",
        "ACCOUNT_ID,ACCOUNT_NAME,ACCOUNT_KIND,ROLE",
        "p,'agent_'||p,'SERVICE','viewer'",
        "generate_series(1,:pipelines) p",
    ),
    (
        "CFG_API_TOKENS",
        "TOKEN_ID,NAME,TOKEN_SHA256,ACCOUNT_ID,TOKEN_KIND",
        "p,'agent_'||p,'hash_'||p,p,'AGENT'",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_AGENTS",
        "AGENT_ID,POOL,HOST,VERSION,PYTHON_SLOTS,WAREHOUSE_SLOTS,STARTED_AT,"
        "HEARTBEAT_AT,STATUS,RESOURCE_REPORT",
        f"p,'default','host_'||p,'test',1,1,{STAMP},{STAMP},'GONE',"
        "json_build_object('node_id','node_'||p)::text",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_AGENT_REQUEST_RECEIPTS",
        "CREDENTIAL_TOKEN_ID,REQUEST_KEY,COMPLETED,ACTION,REQUEST_SHA256,ATTEMPT_ID,"
        "RESULT,CREATED_BY,CREATED_BY_KIND,CREATED_AT,RETRY_UNTIL",
        f"p,'request-'||{TASK_RUN_ID},true,'agent log',repeat('a',64),{TASK_RUN_ID},"
        # Retention keeps up: only receipts whose retry window is still open remain.
        f"'{{}}','plan','SYSTEM',{DAY},{DAY}+interval '2 year'",
        RUNS + " CROSS JOIN generate_series(1,1) t",
    ),
    (
        "AUD_AGENT_COMMANDS",
        "AGENT_ID,COMMAND,ACTOR,ACTOR_KIND,REQUESTED_AT,ACKNOWLEDGED_AT",
        f"p,'DRAIN','plan','SYSTEM',{DAY},{DAY}",
        RUNS,
    ),
    (
        "AUD_RESOURCE_LOCKS",
        "LOCK_KEY,RESOURCE_NAME,HOLDER_ID,ATTEMPT_ID,OWNER_ID,ACTOR,"
        "ACTOR_KIND,ACQUIRED_AT,LEASE_EXPIRES_AT",
        f"{TASK_RUN_ID},'target_'||p,'attempt:'||{TASK_RUN_ID},{TASK_RUN_ID},'plan','plan',"
        f"'SYSTEM',{DAY},{DAY}+interval '1 minute'",
        RUNS + " CROSS JOIN generate_series(1,1) t",
    ),
    (
        "AUD_TEAM_TABLES",
        "TABLE_NAME,PROJECT_ID,MIGRATION,CLAIMED_BY,CLAIMED_AT",
        f"'TEAM_'||p,1,'0001_team.sql','plan',{STAMP}",
        "generate_series(1,:pipelines) p",
    ),
    (
        "AUD_ATTEMPT_LOG_CHUNKS",
        "ATTEMPT_ID,SEQUENCE_NUMBER,CONTENT_SHA256,CONTENT,BYTE_OFFSET,BYTE_LENGTH,CREATED_AT",
        f"{TASK_RUN_ID},0,'plan','text',0,4,{DAY}",
        RUNS + " CROSS JOIN generate_series(1,1) t",
    ),
    (
        "AUD_RUN_PARAMETER_OVERRIDES",
        "PIPELINE_RUN_ID,PROJECT_ID,REQUEST_KEY,REQUEST_DIGEST,OVERRIDES,CREATED_BY,CREATED_BY_KIND,CREATED_AT",
        f"{RUN_ID},1,'plan-'||{RUN_ID},repeat('a',64),'{{}}','plan','SYSTEM',{DAY}",
        RUNS,
    ),
    (
        "AUD_ALERT_EVENT_DELIVERIES",
        "CHANNEL_ID,PIPELINE_RUN_ID,SOURCE_RUN_ID,TASK_RUN_ID,EVENT_ID,TRIGGER,"
        "ATTEMPT_NUMBER,STATUS,CREATED_BY,CREATED_BY_KIND,CREATED_AT",
        f"p,{RUN_ID},{RUN_ID},({RUN_ID}-1)*:tasks+1,'event-'||{RUN_ID},"
        f"'LOST',1,'SENT','plan','SYSTEM',{STAMP}",
        RUNS,
    ),
    (
        "AUD_SCRATCH_LEFTOVERS",
        "PROJECT_ID,TARGET_KEY,TARGET_ID,SCRATCH_OBJECT,EVENT_KIND,"
        "ATTEMPT_ID,TASK_RUN_ID,ERROR_MESSAGE,CREATED_BY,CREATED_BY_KIND,CREATED_AT",
        f"1,'wh.dm.t'||p,'wh.dm.t'||p,'wh.dm.etl_stage_'||{RUN_ID},'DROPPED',"
        f"({RUN_ID}-1)*:tasks+1,({RUN_ID}-1)*:tasks+1,NULL,'plan','SYSTEM',{STAMP}",
        RUNS,
    ),
]


def seed_query_plans(conn, *, pipelines=1000, tasks=20, days=10):
    inspector = inspect(conn)
    tables = inspector.get_table_names()
    values = {"pipelines": pipelines, "tasks": tasks, "days": days}
    with historical_rows(conn, tables), conn.begin_nested():
        for table, columns, expressions, source in SEEDS:
            if table.startswith("CFG_"):
                columns += ",CREATED_BY,CREATE_DATE,UPDATED_BY,UPDATED_DATE"
                expressions += f",'plan',{STAMP},'plan',{STAMP}"
            batch = max(1, min(pipelines, 1000000 // (tasks * days)))
            source = source.replace(
                "generate_series(1,:pipelines)",
                "generate_series(CAST(:first_pipeline AS INTEGER),CAST(:last_pipeline AS INTEGER))",
            )
            source = source.replace(
                "generate_series(2,:pipelines)",
                "generate_series(GREATEST(2,CAST(:first_pipeline AS INTEGER)),"
                "CAST(:last_pipeline AS INTEGER))",
            )
            for first in range(1, pipelines + 1, batch):
                chunk = values | {
                    "first_pipeline": first,
                    "last_pipeline": min(pipelines, first + batch - 1),
                }
                conn.execute(
                    text(
                        f"INSERT INTO {table} ({columns}) OVERRIDING SYSTEM VALUE "
                        f"SELECT {expressions} FROM {source}"
                    ),
                    chunk,
                )
        for number, table in enumerate(
            sorted(name for name in tables if name.endswith("_history")), 1
        ):
            conn.execute(
                text(
                    f"INSERT INTO {table} (CHANGE_ID,VALID_FROM,VALID_TO,CURRENT_FLAG,"
                    f"OPERATION,ACTOR,ACTOR_KIND) SELECT {number}*1000000000::bigint+n,"
                    f"{STAMP},{STAMP}+INTERVAL '1 day','N','UPDATE','plan','SYSTEM' "
                    "FROM generate_series(1,:count) n"
                ),
                {"count": pipelines * days},
            )
        seed_inbound_conditions(conn, pipeline=pipelines + 1, task=pipelines * tasks + 1)
    conn.exec_driver_sql("ANALYZE")


def seed_inbound_conditions(conn, *, pipeline, task):
    """Give a small project retired upstreams named by a larger project's conditions."""
    queries = (
        "INSERT INTO CFG_PROJECTS (PROJECT_ID,PROJECT_CODE,PROJECT_NAME,DEFAULT_POOL,"
        "CREATED_BY,CREATE_DATE,UPDATED_BY,UPDATED_DATE) OVERRIDING SYSTEM VALUE "
        "VALUES (2,'plan_upstream','plan upstream','default','plan',now(),'plan',now())",
        "INSERT INTO CFG_PIPELINES (PIPELINE_ID,PROJECT_ID,PIPELINE_CODE,PIPELINE_NAME,"
        "REFRESH_TYPE,ACTIVE_FLAG,CREATED_BY,CREATE_DATE,UPDATED_BY,UPDATED_DATE) "
        "OVERRIDING SYSTEM VALUE VALUES (:pipeline,2,'PLAN_UPSTREAM','plan upstream',"
        "'FULL','N','plan',now(),'plan',now())",
        "INSERT INTO CFG_TASKS (TASK_ID,PIPELINE_ID,TASK_CODE,TASK_TYPE,HANDLER,ACTIVE_FLAG,"
        "CREATED_BY,CREATE_DATE,UPDATED_BY,UPDATED_DATE) OVERRIDING SYSTEM VALUE "
        "VALUES (:task,:pipeline,'extract','ETL','SQL','N','plan',now(),'plan',now())",
        "INSERT INTO CFG_PIPELINE_DEPENDENCY (PIPELINE_DEPENDENCY_ID,PIPELINE_ID,"
        "DEPENDS_ON_PIPELINE_ID,CREATED_BY,CREATE_DATE,UPDATED_BY,UPDATED_DATE) "
        "OVERRIDING SYSTEM VALUE VALUES (:pipeline,1,:pipeline,'plan',now(),'plan',now())",
        "INSERT INTO CFG_TASK_DEPENDENCY (TASK_DEPENDENCY_ID,PIPELINE_ID,TASK_ID,"
        "DEPENDS_ON_PIPELINE_ID,DEPENDS_ON_TASK_ID,CREATED_BY,CREATE_DATE,UPDATED_BY,UPDATED_DATE) "
        "OVERRIDING SYSTEM VALUE VALUES (:task,1,1,:pipeline,:task,'plan',now(),'plan',now())",
    )
    for sql in queries:
        conn.execute(text(sql), {"pipeline": pipeline, "task": task})
