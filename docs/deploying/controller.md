# Running the controller

`etl-craft controller` creates scheduled runs and supervises active local pipeline runs until it receives SIGTERM or Ctrl-C.
It uses the same task handlers, ready-task dispatch, gates, leases, cancellation guards, SLA checks
and finalization hooks as foreground `etl-craft run`.

With the optional `etl-craft[ui]` extra, it also serves the [authenticated HTTP API](http-api.md)
at `Orchestration.Api_address` (default `127.0.0.1:8730`). Use `controller --no-ui` to expose
`GET /health/live`, `GET /health/ready` and [Prometheus `/metrics`](metrics.md), even when the extra is installed. Without the extra this probe-only mode
is automatic. On PostgreSQL, run separate `etl-craft ui` copies for HTTP; they never acquire
controller leadership or supervise tasks. SQLite keeps the all-in-one layout. Both roles
check the package's applied Engine DB migrations before listening; upgrade every process
and run `etl-craft migrate` on the controller's host before restarting a deployment.

## Starting and submitting work

Initialize or upgrade the [Engine DB](engine-db.md), configure the project,
and set `ETL_CRAFT_TOKEN` to an admin SERVICE account token. The controller and its schedules
record that account; a user session is refused for controller startup. Start it with the same
project configuration used by the CLI:

```bash
etl-craft --config /srv/etl-craft/craft-connector.yml controller
```

From another terminal, create a run with an explicit key:

```bash
etl-craft --config /srv/etl-craft/craft-connector.yml run \
  --pipeline-code SALES --init-only --run-key daily:2026-10-07 --run-date 2026-10-07
etl-craft --config /srv/etl-craft/craft-connector.yml history \
  --pipeline-code SALES --run-key daily:2026-10-07 --format json
```

Initialization performs the usual admission checks. The controller picks up an unowned
`IN_PROGRESS` run by its exact `pipeline_run_id`; it never chooses an ended run by recency.
Scheduled runs begin `QUEUED`. The oldest queued run of each pipeline is admitted through
the pipeline gates when there is no active sibling. Gate checks never sleep or enter the task
agent pool. Ready tasks are dispatched after each completion.
Another scheduler can [submit a run over HTTP](http-api.md#starting-runs-from-another-scheduler).

With a [deployment topology](sizing.md), the controller sizes its pool, threads and Engine DB pool
from the measured allocation. `CFG_PIPELINES.MAX_PARALLEL_TASKS` bounds each pipeline across
its runs. The shared local pool keeps its measured machine-wide process cap;
`Local_python_slots` sets the Python count within CPU, total and base-memory bounds;
`Local_warehouse_slots` adds a ceiling (see
[running pipelines](../guides/running-pipelines.md)). Cooperative pipeline supervision and
pending gate checks do not use those slots. Runs still owned by another foreground process are left with that
process. Paused or inactive pipelines receive no dispatch; resuming a pipeline allows its
active run to continue.

## Schedules and logical dates

Configure schedules through a [project migration](engine-db.md). For example:

```sql
UPDATE CFG_PIPELINES
SET RUN_SCHEDULE = '0 2 * * *',
    SCHEDULE_TIMEZONE = 'America/New_York',
    SCHEDULE_START_DATE = '2026-10-01',
    CATCHUP_FLAG = 'Y', MAX_CATCHUP_RUNS = 2, OVERLAP_POLICY = 'QUEUE'
WHERE PIPELINE_CODE = 'SALES';
```

Run `etl-craft validate` after editing metadata. `RUN_SCHEDULE` accepts five fields (minute,
hour, day of month, month, weekday), lists, ranges and positive steps; month names `JAN`–`DEC`
and weekdays `SUN`–`SAT` are supported. Sunday is 0 or 7. The macros are `@hourly`, `@daily`,
`@weekly`, `@monthly`, `@yearly` and `@annually`. Restricted day-of-month and weekday fields match either day,
following [cron's day-field rule](https://man7.org/linux/man-pages/man5/crontab.5.html).
A NULL schedule creates no automatic runs.

`Orchestration.Allowed_auto_restarts` in an environment's profile says what its controller may start
on its own: `SCHEDULE` for schedule ticks, run endings (`SUCCESS`, `SKIPPED`, `FAILURE`, or `ALWAYS`
for all three) for restarts, joined with `|`. The default allows everything. `NONE`, for example in
dev and test, turns every automatic start off for that environment only: its controller creates no
scheduled runs, while manual runs, `--init-only` runs and catalog builds continue. The same metadata
keeps its schedules and restart conditions, and still validates, in other environments. When
automatic starts are turned on again, each pipeline's `CATCHUP_FLAG` and `MAX_CATCHUP_RUNS` decide
which ticks from the off period run, as after a controller outage.

`SCHEDULE_TIMEZONE` is an IANA name. NULL uses `Orchestration.Timezone`, which defaults to
`UTC`. A missing wall-clock minute during a DST jump fires at the next valid minute; a repeated
minute fires once, at its first occurrence. Audit timestamps remain UTC. A scheduled run's
`RUN_DATE` is the tick's date in its schedule timezone; manual runs and stand-ins without an
explicit date use the project timezone.

Each tick gets `RUN_KEY = schedule:<UTC ISO instant>` and `TRIGGER_TYPE = SCHEDULE`. The key
prevents duplicate ticks after restart. `SCHEDULE_START_DATE` includes that local calendar date;
when absent, scheduling begins after the pipeline's creation timestamp.

With `CATCHUP_FLAG = 'N'` (default), only the latest due tick is queued. With `CATCHUP_FLAG = 'Y'`, up to
`MAX_CATCHUP_RUNS` latest ticks are queued, oldest first. Older missed ticks are recorded
`SKIPPED`, with reason `missed while no controller was running`. Each tick commits separately,
so long catch-up histories release the database writer lock between records.

`OVERLAP_POLICY = 'SKIP'` (default) starts nothing for a due tick while the pipeline already
has queued or active work: no run is recorded, and the controller remembers the tick in
`SYS_SCHEDULE_CURSORS` so the schedule moves past it (its log says the tick was skipped). `QUEUE`
preserves the tick for later admission. Only one run per pipeline can be `IN_PROGRESS`.
You can inspect or cancel a queued run by its exact `--run-id` or `--run-key`.
These columns govern the controller's catch-up.

### Business calendars

A pipeline may name a business calendar of its project (`CALENDAR_CODE` in `pipelines.csv`). A
calendar closes its `WEEKEND_DAYS`, such as `SAT|SUN`, and its listed holidays
([`calendars.csv` and `calendar_holidays.csv`](../guides/configuration-files.md#the-files)).
Without a calendar, schedules behave as described above.

The pipeline's `NON_BUSINESS_DAY_POLICY` decides what happens to a tick on a closed day:

- `SKIP` (default) records the tick `SKIPPED`, with a reason naming the calendar and the date,
  such as `calendar UK: 2026-12-25 is a holiday (Christmas Day)`.
- `NEXT_BUSINESS_DAY` moves the tick to the same wall time on the next business day, which is
  then its `RUN_DATE`. A moved tick that meets one already scheduled there is the same run, so a
  daily schedule runs once on the day after a long weekend.

`RUN_SCHEDULE` can also name business days in its day-of-month field: `3BD` is the third
business day of the month and `LBD` the last; combine them with commas, such as `0 6 1BD,LBD * *`.
The weekday field must then be `*`, and the pipeline must name a calendar.

Catch-up, `pipeline resume` and `--backfill` follow the same calendar. A backfill under `SKIP`
records each closed date as a `SKIPPED` backfill run; under `NEXT_BUSINESS_DAY` a closed date runs
once as the next business day, even when that day is after the range, and the result says so.
Manual runs keep the date they are given.

`etl-craft validate` fails a business-day rule without a calendar, a pipeline whose calendar is
missing or inactive, a schedule that would run on no date in the next year, and a holiday list
whose last holiday is within 30 days. `etl-craft doctor` warns 60 days ahead, so next year's
holidays can be added in time. Holidays apply as soon as they are applied: the scheduler reads
the calendar's current rows.

## Gate waits and dispatch

`SYS_GATE_WAITS` records gate waits. Each run and task has at most one current
wait; NULL `TASK_ID` identifies pipeline admission. `FIRST_CHECKED_AT`, `WAIT_UNTIL`, `CHECK_COUNT` and
`NEXT_CHECK_AT` preserve the budget across restarts. Completed checks clear `NEXT_CHECK_AT`,
retaining the last budget for inspection. Gate timings remain 70%, 80%, and subsequent fractions
of the upstream's average real run length, at least one second apart, limited by
`Gate_wait_minutes` and 30 looks. Stand-in and backfill runs do not influence that average.

The controller advances pipeline supervision from its main loop. It starts a task agent only after
a final gate judgement, passing that snapshot to the task runner for atomic decision recording.
A waiting task creates no attempt. Pauses, cancellation, ownership leases, process guards, SLA
checks and finalization hooks apply to the same exact execution identities as foreground runs.

## Leadership and recovery

Only one controller owns a deployment. PostgreSQL holds a schema-specific session advisory lock
on a dedicated connection. SQLite holds an OS file lock beside its database file, so all
controllers must reach the same file. A second controller exits with the current controller's id and host.
Leadership lasts until local agents have stopped and the lock is released.

A project's `ALLOWED_AUTO_RESTARTS` that excludes `SCHEDULE` stops its ticks without moving their
cursor, so allowing schedules again replays the ticks missed meanwhile as `CATCHUP_FLAG` says (one run, or up to
`MAX_CATCHUP_RUNS`), as after a controller outage; pause the pipeline instead when no replay is wanted.

`SYS_CONTROLLERS` records the process id, host, version, start, heartbeat and clean stop times, and the
`Orchestration.Allowed_auto_restarts` the controller runs with (shown by `about` and in the web interface).
The starting caller is recorded; background supervision and automatic shutdown use the system
actor. Heartbeats are refreshed every 15 seconds. An unclosed history row after a crash does
not constitute leadership and is not given an invented stop time.

The loop polls once per second. On PostgreSQL, committed changes to pipeline runs, task
attempts and pipeline pauses also wake it through `LISTEN etl_craft_events`. Rolled-back
changes send no notification. A restarted controller rebuilds its working set from queued and active runs;
it caches only their graphs, invalidating them on metadata edits or deletions.

A crashed controller's run and attempt leases must expire before another controller takes ownership.
Reconciliation records expired attempts as `LOST` and stops a local child only after verifying
its PID and process birth identity. It then releases expired run ownership and resumes the
same pipeline and task run, preserving successful or skipped tasks and earlier attempts. A task
that was still waiting for capacity keeps its attempt and its place in the queue.

Agents renew the leases of the tasks they run, so those tasks go on when the controller stops or
crashes. The next controller takes their runs over while they run and dispatches the rest.

### Watching the controller from outside

Monitor the controller listener's `GET /health/live` (port 8730 by default) from your uptime
monitoring. A refused connection, a timeout or any status other than 200 means the controller
did not answer healthy. A 200 says that the listener answers and that the controller's loop still
turns. A 503 says how long the loop has stood still: its last log lines show what it was waiting
for, and a restart takes its runs up again. In a split deployment, a
separate `etl-craft ui` has its own `GET /health/ready`, which checks the API's Engine DB and schema
and can return 503; an available UI does not mean a controller is leading.

`etl-craft doctor` reports leadership from the Engine DB: `Controller leadership` warns
"No controller leader renewed in the last 60 seconds. Check the controller service" when no
leader's heartbeat, written every 15 seconds, is that recent. When the Engine DB itself cannot
be reached, doctor reports `Engine DB connection` as failed and checks no leadership. etl-craft
adds no paging channel: route these to the monitoring you already run.

## Engine DB restarts and failovers

On a PostgreSQL Engine DB, the controller, its runs and their task processes wait out a restart or
managed failover of up to `Orchestration.Engine_db_outage_seconds` (default 120):

- Refused connections are retried once a process has reached the Engine DB. A database that was
  never reached, such as one with a wrong URL or password, fails at once.
- A run's step, a lease heartbeat or the controller's loop that loses its connection mid-statement
  is repeated when the Engine DB answers again. Each repeats from the recorded state.
- A failover can move the server to another address without closing its connections. etl-craft
  notices within 30 seconds. To allow longer, add `tcp_user_timeout` in milliseconds to `Jdbc_url`,
  for example `?tcp_user_timeout=60000`.
- One attempt to connect takes up to 10 seconds. An Engine DB that sleeps when idle and wakes more
  slowly needs a longer limit in `Jdbc_url`, for example `?connect_timeout=60`.
- The controller's session lock ends with its connection. After reconnecting, the controller takes the
  lock again before supervising anything. If another controller took it meanwhile, this one stops
  and says which controller is active.
- Task ownership leases last 60 seconds and are renewed every 15. An outage that outlasts a
  lease cannot be renewed through. The attempt is reconciled `LOST` and retried under its
  task's retry settings, like any other lost attempt. The controller goes on and takes the
  run up again.

Past the budget, the controller fails with the length of the outage and the setting's name. Restart
it once the Engine DB is back, or raise the setting for longer failovers. A SQLite Engine DB is
a local file and has no such outages.

## When the warehouse is away

The controller tests the warehouse before it starts the tasks of a run that uses it. While the
warehouse is away, that run waits and everything else goes on: runs that don't use the warehouse,
schedules, alerts and the heartbeat.

- **The warehouse refuses the connection:** the controller tests it again after 2 seconds, then at
  growing intervals of up to a minute.
- **It accepts the connection and does not answer,** as a paused server does: the controller asks
  once for all the runs that wait, and starts them when the answer comes. When the warehouse's
  driver gives up, or after 15 minutes at the latest, it asks again.

The log says why each run waits, for example `SALES: warehouse profile 'PROD' (host 10.0.0.5) has
not answered the connection test for 30 s; the run's tasks start once it does`, and repeats it every
few minutes while the warehouse stays silent. Until then the run stays `QUEUED`, or `IN_PROGRESS`
with no task running. See
[The warehouse was away](troubleshooting.md#the-warehouse-was-away) for tasks that were running.

## Refusals at start

`etl-craft controller` binds `Orchestration.Api_address` first. When the address is in use, it
stops with exit code 10 before taking leadership, naming the address. Stop the process
listening there, or choose a free port (port 0 picks one).

A task process starts only when its log folder under `Orchestration.Log_dir` can be written and
its disk has at least 64 MiB free. Otherwise the attempt is recorded `FAILED`, with the folder,
the free space found and the remedy, and the task does no work.

## Shutdown

SIGTERM or Ctrl-C immediately stops new dispatch. Tasks already running on this host may finish
within `Orchestration.Shutdown_grace_seconds`, which defaults to 60; zero stops them at once. When
the grace period ends, remaining task processes are stopped using the existing supervisor's process
guards and kill grace. With `CONTROLLER_AGENTS` there is no wait: agents keep running their tasks,
and the next controller takes the runs over. A task waiting on a cross-pipeline gate is interrupted
without starting it. The controller leaves unfinished runs `IN_PROGRESS` with their exact identities
for resumption; it does not mark a partial run successful or create a replacement run.

For example:

```yaml
Orchestration:
  Shutdown_grace_seconds: 60
```

Use a process manager to restart the controller after a failure. Give its stop policy the shutdown
grace plus 15 seconds, because a task process that ignores SIGTERM is killed 10 seconds later. The
[systemd unit](systemd/etl-craft-controller.service) allows 75.

## Updating an existing deployment

Stop the old scheduling process before upgrading. Run `etl-craft migrate` to preserve its
process history under `SYS_CONTROLLERS`, keyed by `CONTROLLER_ID`. Update process-manager
commands to `etl-craft controller`; there is no alias for the previous command. Choose
`laptop`, `controller` or `controller-agents` in `Deployment.Topology` and update any older
profile values. Agents execute tasks; the controller schedules and supervises them. Cluster
agents are introduced separately from this naming change.
