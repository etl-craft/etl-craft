# Exit codes

Every `etl-craft` command ends with an exit status that says exactly what happened, so schedulers
and scripts can tell a failed run from a broken setup, and one kind of error from another. Each
error class has its own status; every error etl-craft raises on purpose belongs to the
`EtlCraftError` hierarchy in [`etl_craft.core.errors`](../api/etl_craft/core/errors.md).

| Status | Name | Meaning |
|---|---|---|
| `0` | `SUCCESS` | The command succeeded. `etl-craft run` exits `0` when the pipeline or task ends `SUCCESS` or records `SKIPPED`; a paused pipeline that starts nothing retains exit 0. |
| `1` | `FAILURE` | The work ran and did not succeed: a task or pipeline ended `FAILED` or `CANCELLED`, `validate` found problems, or a `doctor` check failed. |
| `2` | `USAGE` | The command line arguments are invalid (`UsageError`, or `argparse` itself). |
| `3` | `CONFIGURATION` | `craft-connector.yml` is missing or invalid, a secret variable is unset, a connection target has no matching dialect, or the Engine DB cannot be reached (`ConfigurationError`). |
| `4` | `METADATA` | A pipeline or task code does not resolve to an active `CFG_` row, or a task parameter value violates its declared type, bounds or allowed values (`MetadataError`). |
| `5` | `GRAPH` | The dependency graph is invalid: a duplicate task, an unknown dependency type or a run condition that cannot hold (`GraphError`). |
| `6` | `SELF_DEPENDENCY` | A task depends on itself (`SelfDependencyError`). |
| `7` | `DEPENDENCY_CYCLE` | The dependencies form a cycle (`CycleError`). |
| `8` | `UNKNOWN_TASK` | A dependency names a task that is not active in the pipeline (`UnknownTaskError`). |
| `9` | `RUN_STATE` | The run log is in a state the requested run cannot proceed from, such as a single task with no run to bind to (`RunStateError`). |
| `10` | `RUN_REFUSED` | The requested run or intervention is refused by its current state (`RunRefusedError`). |
| `11` | `CONNECTION_TEST` | A connection failed its test before the run started (`ConnectionTestError`). |
| `12` | `ENGINE_DB` | The Engine DB cannot be initialised or changed (`EngineDbError`). |
| `13` | `MIGRATION` | A migration failed, or an applied migration file is missing or was edited (`MigrationError`). |
| `14` | `LOCK_TIMEOUT` | A cross-process lock was not acquired in time, such as a busy single-writer warehouse (`LockTimeoutError`). |
| `15` | `HANDLER` | A task handler is missing or failed; the task is recorded as `FAILED` (`HandlerError`). |
| `16` | `UNEXPECTED` | An error with no class of its own, including a bug. Its traceback is written to the log. |
| `17` | `CLONING` | Copying an Engine DB table into the warehouse failed; the message names the table and the database's error (`CloningError`). |
| `18` | `REMOTE_UNSUPPORTED` | Historical unsupported-orchestrator outcome; retained for reading audit records. |
| `19` | `INJECTED_FAULT` | A development fault was deliberately injected (`InjectedFaultError`). |
| `20` | `STALE_TRANSITION` | A run or attempt changed status or owner before this write, or another active attempt won admission (`StaleTransitionError`). Read its history and refresh the row before retrying. |
| `21` | `SQL_GUARD` | Correct the SQL input or target state before retrying (`SqlGuardError`). |
| `22` | `INCOMPLETE` | The run was left unfinished, including a pause during a run, an interrupted backfill or work owned by another process. `--init-only` deliberately initializes a run and retains exit 0. |
| `23` | `WAITING` | A single-task run recorded nothing because its dependencies are not met yet. Run it again once the upstreams satisfy its condition. |
| `24` | `RESOURCE_NOT_FOUND` | An exact execution resource or attempt log is unavailable. |
| `25` | `METADATA_FILE` | A file in the project's `config/` folder cannot be read, or its rows cannot be loaded; the message names the file, line, column and value. |
| `26` | `PERMISSION_DENIED` | The proven account lacks the operation’s required role (`PermissionDeniedError`). Ask an administrator to grant that role or a higher one; the refusal is recorded in `AUD_ACTIONS`. |
| `27` | `SERVER` | A command run with `--api` could not reach the server, or the server answered with something that is not etl-craft JSON (`ServerError`). Check the URL, the network and that the server runs the same etl-craft version. |
| `28` | `TRANSIENT` | A script explicitly raised `etl_craft.scripting.TransientError`; retries follow its recorded policy and budget. |
| `29` | `PERMANENT` | A script explicitly raised `etl_craft.scripting.PermanentError`; correct its input or configuration before retrying, or explicitly select `RETRY_ON=ANY`. |
| `30` | `ARCHIVE` | The archive destination or stored snapshot cannot be verified; restore the named schema or values, then retry the original archive destination. Source rows are retained. |
| `31` | `CONFIRMATION_REQUIRED` | A request would empty data and needs those exact targets confirmed first (`ConfirmationRequiredError`). Review the listed targets, then repeat the request confirming them: `--yes` unattended, or answer the prompt. |
| `32` | `PROJECT_NOT_SELECTED` | A project-owned operation has no selected project (`ProjectNotSelectedError`). Pass `--project`, set `Orchestration.Project`, or have the entry point select the run's project. |
| `33` | `API_READ_TIMEOUT` | The API request was sent, but the server did not finish responding before the read deadline (`ApiReadTimeoutError`). Check the action’s recorded outcome before retrying. |
| `34` | `CONDITION` | A task run condition has invalid syntax, an unknown reference, or a cycle. Correct the named condition and deploy again. |
| `35` | `DRAIN_REFUSED` | A DRAIN pause holds dispatch. Resume the pipeline or replace the pause with FINISH. |
| `36` | `AGENT_RECEIPT_CONFLICT` | An agent reused a request key with a different request (`AgentReceiptConflictError`). The message names the key, the action and both digests; report it as an etl-craft defect. |
| `37` | `AGENT_API_RETRY_EXHAUSTED` | The agent kept retrying an unavailable API until the attempt's lease budget ran out (`AgentApiRetryExhaustedError`). The message gives how long and how many calls; restore the API or network, then recover the run. |
| `38` | `RESUME_CHOICE_REQUIRED` | A scheduled pipeline resume needs `--then` (`ResumeChoiceRequiredError`), carrying its missed-tick plan. Choose `run-now`, `catch-up` or `wait`. |
| `39` | `WAREHOUSE_UNANSWERED` | A warehouse query-control check received no answer (`WarehouseUnansweredError`) and is retried within the stop window before fencing gives up. |

Task pause without `--outcome SUCCESS|SKIPPED|FAILED`, or task pause with `--active-runs`, is
`UsageError` (exit 2). A DRAIN dispatch refusal is `DrainRefusedError` (exit 35).
