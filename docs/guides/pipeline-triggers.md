# Pipeline trigger tasks

A `RUN_PIPELINE` task starts a child pipeline through the controller. Use
ordinary task dependencies to sequence children or fan them out. Run the controller while using
trigger tasks, including when starting the parent with `etl-craft run` locally.

| Task parameter | Value |
| --- | --- |
| `TRIGGER_PIPELINE_CODE` | Required active pipeline code, different from the parent |
| `TRIGGER_MODE` | `WAIT` (default) or `DETACH` |
| `TRIGGER_TIMEOUT_MINUTES` | `WAIT` only: `NONE` (default), or a finite positive duration; zero is refused |

In `WAIT` mode the attempt creates the child and hands its wait to the controller atomically.
The attempt ends `HANDED_OFF`, its agent slot becomes free, and the task remains `IN_PROGRESS`.
The controller restores the wait after a restart. Child `SUCCESS` and `SKIPPED` become the same
task outcome; child `FAILED` and `CANCELLED` also transfer unchanged, with child failure
details. Child row counts are not aggregated into the trigger task. A timeout fails the task
and leaves the child running. The failure message names the child and the next action. Child outcome
failures are permanent for `RETRY_ON`; only `ANY` can retry them within the configured budget,
and those attempts find the same child instead of launching another.

In `DETACH` mode the task succeeds once the child is durably admitted as `QUEUED`, freeing
its worker slot. It does not wait for the child to start. The child's eventual outcome does
not change the trigger task or parent. The child runs independently under its own dependencies, gates and
SLA. It queues behind an existing non-terminal run of its pipeline.

A trigger never waits on a pause. If the child pipeline is paused, in either mode, the trigger
starts no child and its task fails at once; the message names the child, its pause mode and
reason, and the remedy: resume the child, then recover the parent run, which fires the trigger
again. A DRAIN pause of the parent does not stop a trigger already running: it admits its child
as usual.

The child inherits the parent run's logical date and initiating actor. Its audit row records
`TRIGGER_TYPE=PIPELINE_TASK` and `TRIGGERED_BY_TASK_RUN_ID`. A run the controller started because the
previous run ended in a status the pipeline's `AUTO_RESTART_CONDITION` names has `TRIGGER_TYPE=RESTART`. The child's key is
`trigger:<task_run_id>:<generation>`: an automatic retry retains that generation, and an
explicit `run --task-code ... --rerun --reason ...` increments it while retaining the task
summary's identity. A crash before the atomic admission commits leaves no partial child;
a committed handoff is resumed instead of launching a second child. On an agent, the supervisor
records process exit separately from child admission. Recovery uses this observation to preserve
the completed trigger when downstream work needs another attempt.

Stopping or aborting the parent also stops or aborts its waiting `WAIT` children, with a
separate intervention naming the parent run. Detached children continue. Marking a waiting
trigger closes its wait and leaves its child running. Pipeline pauses retain the ordinary DRAIN or FINISH policy. `status` and `explain` name the child and the controller-held wait; run-detail JSON
exposes `parent_run_id`, `triggered_by_task_run_id` and `child_run_ids`. The catalog shows
labelled trigger edges. The parent run and its trigger task show **Triggered runs** links to
the exact recorded child runs. A child run's **Parent run** link returns to the run that
started it.

Run `etl-craft validate` before deployment. Missing, inactive and self targets fail, as do
cycles involving trigger tasks and pipeline dependencies. Children retain their own schedules;
usually leave their `RUN_SCHEDULE` empty so the parent controls when they start.

## Configuration file example

Create the parent and child in `pipelines.csv`, then add a parent task in `tasks.csv`:

```csv
PIPELINE_CODE,TASK_CODE,TASK_TYPE,ACTIVE_FLAG
PARENT,launch_child,RUN_PIPELINE,Y
```

Add its rows in `task_parameters.csv`:

```csv
PIPELINE_CODE,TASK_CODE,PARAMETER_NAME,PARAMETER_VALUE,ACTIVE_FLAG
PARENT,launch_child,TRIGGER_PIPELINE_CODE,CHILD,Y
PARENT,launch_child,TRIGGER_MODE,WAIT,Y
PARENT,launch_child,TRIGGER_TIMEOUT_MINUTES,30,Y
```

Apply through the ordinary
[configuration-file workflow](configuration-files.md), validate, then initialize the parent:

```bash
etl-craft config plan
etl-craft deploy
etl-craft validate
etl-craft run --reason "requested data load" --pipeline-code PARENT --init-only
etl-craft status --pipeline-code PARENT
```

A target pipeline pause blocks new automatic/restart admissions. DRAIN also pauses dispatch
inside already-admitted runs, without changing their identity or recorded consumption. FINISH
allows admitted work to complete. RUN_PAUSED permission remains an explicit one-run exception.
