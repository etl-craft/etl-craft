# Alerts

An alert is a task with `HANDLER = 'ALERT'` that names a project **channel**. There are two
kinds, and the task's `RUN_CONDITION` decides which one it is:

- An **end alert** has no `RUN_CONDITION`. It names the **events** it reports in `ALERT_ON`.
  The controller runs it inside the pipeline run it reports on, using the normal task pool.
- A **condition alert** has a `RUN_CONDITION` and no `ALERT_ON`. It is an ordinary task of its
  run: when its condition is true it sends, and when it is false it is `SKIPPED`.

Email, HTTPS webhooks and Slack work the same way for both.

```text
end alert:        source run commits its ending  ──►  ALERT task sends inside that run
condition alert:  load.FAILED is true            ──►  ALERT task sends inside that run
```

A final status alert waits for the run to commit its outcome. It is skipped when the ending
does not match `ALERT_ON`. A failed send is recorded on the alert task. The data run keeps
its committed status. Live SLA, lost-attempt and gate events can alert while the run is active.

## Condition alerts

A condition alert reports on specific tasks, with the condition grammar every task uses
([Dependencies](dependencies.md)):

| `RUN_CONDITION` | Sends when |
|---|---|
| `load_a.FAILED OR load_b.FAILED` | either load fails |
| `load_a.SUCCESS AND load_b.SUCCESS` | both loads succeed |
| `load.SUCCESS AND load.REJECTED > 0` | the load succeeds with rejected rows |
| `AT_LEAST(2, a.FAILED, b.FAILED, c.FAILED)` | at least two of the three fail |
| `NOT load.HAS_DATA` | the load found nothing to load |

A failure is read only once it is final, so a task that fails and then succeeds on a retry sends
nothing. Each delivery is recorded in `AUD_ALERT_EVENT_DELIVERIES` with trigger `CONDITION` and the
run as its source, once per run: a retried alert task does not send again after a send was
accepted. The built-in body names the condition and the values that made it true, such as
`condition [load.FAILED] is met: load.FAILED=true`; `$$condition` gives the same text to
`ALERT_SUBJECT` and `ALERT_BODY`.

A task with both a `RUN_CONDITION` and `ALERT_ON` is refused by `validate` and `deploy`. A
condition alert ignores its channel's default events.

## Channels

Deployment administrators own routing. A channel belongs to one project and has one kind:

| Kind | Delivers to | Set with |
|---|---|---|
| `EMAIL` | recipients, through the `Email` relay in `craft-connector.yml` | `--recipients` |
| `WEBHOOK` | an HTTPS receiver, as signed JSON | `--url-secret`, `--signing-secret` |
| `SLACK` | a Slack incoming webhook | `--url-secret`, `--signing-secret` |

Open **Administration → Alert channels**, or use the CLI or API:

```bash
etl-craft alert-channel set --project sales --name ops --kind EMAIL \
  --recipients 'ops@example.com|oncall@example.com' --reason "Operations mailbox"
etl-craft alert-channel set --project sales --name hooks --kind WEBHOOK \
  --url-secret OPS_WEBHOOK_URL --signing-secret OPS_WEBHOOK_KEY \
  --default-alert-on 'FAILURE|SLA_BREACH|LOST|GATE_WAIT_OVER_5' --reason "Incident receiver"
etl-craft alert-channel list --project sales
etl-craft alert-channel disable --project sales --name hooks --reason "Retire receiver"
```

`set` creates or replaces the whole definition and enables it. An `EMAIL` channel takes only
recipients; `WEBHOOK` and `SLACK` take only the two secret variable names. Mixing them is
refused. `--default-alert-on` is the event list a task uses when it sets no `ALERT_ON`; it
defaults to `FAILURE`. API routes are `GET/POST /api/v1/alert-channels` and
`POST /api/v1/alert-channels/disable`, all admin-only. Channels are not config files:
`deploy` and `config export` neither change nor export them. Before deploying a task that names
a channel, have an administrator create or enable the channel with `etl-craft alert-channel set`.
Deploy and validate report the task and channel when the channel is missing or inactive.

`URL_SECRET` and `SIGNING_SECRET` are **variable names**, resolved through the secrets provider
when the alert sends, never literal values. The signing key must contain at least 32 UTF-8
bytes. The URL must use HTTPS with a valid certificate and no user information; redirects are
not followed. Reads show the names, never the values. `ACTIVE_FLAG=N` stops new admissions and
delivery starts.

## The alert task

| Parameter | Value |
|---|---|
| `ALERT_CHANNEL` | the project channel's name; required |
| `ALERT_ON` | end alerts: events separated by `\|`; the channel's default when absent, none when empty |
| `ALERT_SUBJECT` | the subject or headline; built in when absent |
| `ALERT_BODY` | the message; built in when absent |
| `EMAIL_TEMPLATE`, `EMAIL_TEMPLATE_TEXT` | `EMAIL` channels: HTML and plain-text templates under `email_templates/` |
| `EMAIL_PIPELINES` | `EMAIL` channels: `ALL`, or pipeline codes separated by `\|`, adds each one's latest run |

The events an end alert reports:

| Event | When |
|---|---|
| `FAILURE` | a run ends `FAILED` |
| `SUCCESS` | a run ends `SUCCESS` and every non-alert task succeeded cleanly: no error message, one attempt, and the run within its SLA |
| `COMPLETED_WITH_ERRORS` | a run ends `SUCCESS`, but a task was skipped, needed a retry or succeeded with an error message, or the run missed its SLA |
| `SLA_BREACH` | a run of a pipeline with `SLA_IN_HOURS` passes its SLA, at that moment if still running; only where `Orchestration.Enforce_sla` is `true`, so each environment decides whether a missed SLA alerts |
| `LOST` | an attempt is reconciled as `LOST` |
| `GATE_WAIT_OVER_<minutes>` | a run has waited at a gate for longer than that many minutes |

For different wording per event, use one alert task per event. Unknown or duplicate events are
refused. `validate` checks that the channel exists and is active, the events, the tokens, and
that email-only parameters name an `EMAIL` channel, whose project needs an `Email` relay.

A subscription covers events from the moment it took its current form: the task's creation, or
the latest change to its `ALERT_CHANNEL`, `ALERT_ON` or channel. Adding an alert, or re-enabling a
channel, does not replay the pipeline's history.

Subjects and bodies may use these tokens:

| Token | Becomes |
|---|---|
| `$$trigger` | the event, such as `FAILURE` or `GATE_WAIT_OVER_30`; `CONDITION` for a condition alert |
| `$$condition` | a condition alert's condition and the values that made it true; empty for end alerts |
| `$$status` | the source run's status |
| `$$pipeline_id`, `$$pipeline_run_id` | the pipeline definition and the source run |
| `$$task_run_id` | this alert task's execution |
| `$$pipeline_code`, `$$task_code` | the pipeline's and the alert task's codes |
| `$$error_message` | the source run's error message, empty when it has none |
| `$$duration` | how long the source run took, or has run so far, such as `2m 05s` |
| `$$tasks_succeeded`, `$$tasks_failed`, `$$tasks_skipped` | the source run's non-alert tasks by outcome |
| `$$rows_read`, `$$rows_written`, `$$rows_rejected` | the totals its tasks recorded, such as `1,200`; `not recorded` when no task recorded the count, never `0` |
| `$$load_rule_counts` | per-task load-rule counts from the run's latest attempts (including `TRIM` and `SET_NULL`), formatted with exact commas; empty when no load rule acted |

Any other `$$` token is refused. On every channel the subject then starts with the project's
environment, `[PRODUCTION]` for PROD or `[<TYPE>]` otherwise, collapses whitespace, removes other
control characters and is limited to 200 characters, ending in `…` when shortened. Without
`ALERT_BODY`, the built-in body is the event line, a figures line (duration, task outcomes and
rows), a `Load rules:` line when any load rule acted, the incident handoff and the error message
on its own line:

```text
Environment: PRODUCTION
Failed: load try 2 (attempt 77, FAILED): PERMANENT, ProgrammingError, 42P01
SLA deadline: 2026-11-30 08:30 UTC (BREACHED)
```

The `Failed` line names the source run's latest failed, timed-out or lost attempt, its failure
class, its error class and the error code the database driver reported, where each was
recorded. The `SLA deadline` line is the run's start plus the pipeline's `SLA_IN_HOURS`. The
handoff never carries row data, SQL text or parameter values; the error message is masked as
every log line is.

## Delivery and recovery

Run a controller to deliver recorded alerts. A selected final status produces one delivery
per committed ending. If a run fails and Recover later succeeds, its alert task records two
deliveries under the same run ID, failure first and then the successful repair. Live events
that match `ALERT_ON` each have a separate delivery.

The Engine DB records the final status, statistics, and up to 50 task rows with an omitted-row
count in the same transaction as the ending. This snapshot keeps the report accurate even
if a recovery changes the run before it sends. The controller renders the configured template
at send time.

A delivery has four attempts: at once, then after 5, 30 and 120 seconds. An HTTP attempt has a
ten-second timeout; transport failures, HTTP 408, 429 and 5xx retry, and other non-2xx responses
fail at once. An email attempt that the relay refuses retries; a refusal of only some recipients
is logged with each refused address and counts as sent. Configure a task timeout that covers the
full schedule.

`AUD_ALERT_EVENT_DELIVERIES` appends the admission, each attempt's start and its outcome: event and run
identities, channel, attempt number, status, HTTP code or a controlled error class, actor and UTC
time. It holds no endpoint values, keys, response bodies or raw network errors. The pipeline
Overview and **Administration → Projects** show the newest hundred visible records, and the API's
pipeline and project documents, `pipeline --json` and `project list --json` include them.

Delivery is **at least once**. A crash after the receiver accepts a message and before
the Engine DB records `SENT` can cause a duplicate. Each email is recorded as `SENDING`
before transport. Retrying an interrupted `SENDING` appends a `RETRY` record with
`UncertainSend` as the error class. Every retry reuses the delivery's `Message-ID`, which
allows relays and clients that deduplicate by Message-ID to collapse copies. Webhook retries
carry the same `event_id` for receivers to deduplicate. A recorded `SENT` prevents another
send for that event. A terminal delivery failure stays in audit history.

Alerts use their own task capacity. A paused source pipeline can still send recorded alerts. An
alert that may no longer start, for example because its run was aborted first, is recorded as
`FAILED` with `PreflightError`. Its alert task and the controller's log say why. When the cause may
pass, such as a bundle store that does not answer, the controller tries again every minute for an
hour first; other alerts do not wait for those tries.
An alert task whose settings are wrong
[sends nothing](../deploying/troubleshooting.md#a-pipeline-does-not-start-by-itself-or-sends-no-alerts).

## Email

The `Email` block of the active `Orchestration` profile says how email is sent:

| `Transport` | Sends through | Settings |
|---|---|---|
| `smtp` (the default) | an SMTP relay | `Host`, `Port`, `From_address`, `From_name`, `Tls_mode`, optional `Ca_file`, and `Auth_mode`: `NONE`, `PASSWORD` (`User`, `Secret`) or `OAUTH` (SMTP XOAUTH2: `User`, `Client_id`, `Secret`, `Token_url`) |
| `sendmail` | the host's own `sendmail` program | `From_address`, `From_name`, and `Sendmail_path` when it is not `/usr/sbin/sendmail` |

`From_address` is the sender's address and `From_name`, optional, the name shown with it. With
`sendmail`, host, port, TLS and login settings are refused, since the host's mail system owns
delivery. `Tls_mode` is `STARTTLS` (the default), `SSL` for implicit TLS (usually port 465), or
`NONE` for an unauthenticated internal relay; both TLS modes verify the certificate and hostname.
`Ca_file` names a CA certificate file relative to the project directory. Password and OAuth
logins require `STARTTLS` or `SSL`. `doctor` checks the relay without logging in.

A failed attempt is logged naming the relay, the step (`connect`, `start TLS`, `log in`, `send`
or `build headers`) and the relay's answer, or the `sendmail` program's exit status and output:

```
email to ops@example.com was not sent: the relay smtp.example.com:587 failed at log in: SMTPAuthenticationError: (535, b'5.7.8 Authentication failed')
```

Every subject begins with the environment, as on every channel. The built-in HTML uses a
640px table layout, inline CSS, status symbols and colors, complete wrapped errors and a footer
saying which channel chose the recipients. To design your own, copy
`etl_craft/handlers/email_templates/default.html` and `default.txt` from the installed package
into your project's `email_templates/`, and set `EMAIL_TEMPLATE`=`email_templates/team.html` and
optionally `EMAIL_TEMPLATE_TEXT`=`email_templates/team.txt`. Templates ship in the project bundle.

```html+jinja
<!doctype html><html lang="en"><body>
<h1>{{ environment.label }} · {{ project.code }} · {{ pipeline.code }}</h1>
<p>{{ subject }}</p><div style="white-space:pre-wrap">{% for line in body_lines %}{{ line }}<br>{% endfor %}</div>
<p>Run {{ run.id }}: {{ run.status }} — {{ run.start }}</p>
{% for error in errors %}<pre style="white-space:pre-wrap;word-break:break-word">{{ error }}</pre>{% endfor %}
<p>etl-craft {{ version }} — {{ recipient_reason }}</p>
</body></html>
```

### Template context

| Field | Value |
|---|---|
| `environment.type`, `.name`, `.label` | project environment type, optional name, display label (PRODUCTION for PROD) |
| `project.code`, `pipeline.code` | project and pipeline codes |
| `run.id`, `.logical_date`, `.start`, `.end`, `.duration`, `.status` | the source run; ISO dates, UTC timestamps (end may be null), elapsed seconds and status (`COMPLETED_WITH_ERRORS` for that event) |
| `run.symbol`, `.color` | status symbol and color |
| `task` | the alert task's code, run_id, status and attempt |
| `errors` | complete task error strings, not HTML |
| `watched_tasks` | the source run's non-alert task rows: code, status, error, attempts, symbol, color |
| `statistics` | the source run's `duration_seconds`, `duration`, `tasks` (`succeeded`, `failed`, `skipped`) and `rows` (`read`, `written`, `rejected`); a count no task recorded is null |
| `tasks`, `tasks_more` | up to 50 non-alert tasks, failed first, then those that rejected rows: code, status, attempts, duration_seconds, duration, rows_read, rows_written, rows_rejected, error, symbol, color; and how many more there are |
| `pipelines` | `EMAIL_PIPELINES` rows: code, run_id, status, start, end, tasks (same task-row shape) |
| `sla` | null, or hours, elapsed_hours and message when the run passed its SLA |
| `subject`, `body`, `body_lines` | the subject and body after `$$` substitution, and the body as lines |
| `version` | installed package version |
| `recipients`, `recipient_reason` | the addresses, and the channel that chose them |

Templates use Jinja's sandbox with strict undefined values and automatic HTML escaping; only
primitive data is exposed, with no attributes, calls, includes or loaders. Absolute paths,
traversal and symlinks leaving `email_templates/` are refused. `validate` renders referenced
templates and reports file, line and remedy. A rendering error fails the alert before any
attempt; nothing partial or substituted is ever sent.

## Webhook JSON and signature

A `WEBHOOK` body has `schema: "etl-craft/alert/1"`, `event_id`, `trigger`, `subject`, `body`,
`run`, `task`, `status`, `error`, `statistics`, `tasks`, `tasks_more`, `pipeline`,
`environment`, `failure`, `sla` and `links`, with `statistics` and `tasks` shaped as in the
email template context. Source status and error are read from the recorded history at delivery
time.

| Field | Holds |
|---|---|
| `pipeline` | `id` and `code` |
| `environment` | `type`, `name` and `label`, such as `PRODUCTION` |
| `failure` | the latest failed attempt's `task`, `attempt_id`, `attempt_number`, `status`, `failure_class`, `error_class` and `code`; `null` when no attempt failed |
| `sla` | `hours`, `deadline` (ISO 8601, UTC) and `status` (`MET`, `BREACHED` or `null` while running); `null` without `SLA_IN_HOURS` |
| `links` | `run`, the source run's page; `audit`, its pipeline's audit log; `deliveries`, its pipeline's alert deliveries |

Links are paths on the etl-craft server, such as `/ui/projects/default/runs/SALES/42`: join them
to the address your receiver already uses for etl-craft. No address is configured, and none is
taken from a request's `Host` or forwarding headers.

```text
Content-Type: application/json
X-ETL-Craft-Timestamp: <Unix seconds>
X-ETL-Craft-Signature: v1=<lowercase hexadecimal HMAC>
```

Compute HMAC-SHA256 with the signing key over the ASCII timestamp, a literal period (`.`) and the
**exact transmitted UTF-8 body bytes**, in that order, and compare in constant time. Reject
timestamps outside a five-minute window and deduplicate accepted `event_id` values; event IDs are
scoped to the sending Engine DB.

`SLACK` receives a plain `text` body, the subject and body, with mention expansion and
link/media unfurling disabled. The signing headers are included, but Slack does not check them;
its secret URL is the credential.

## Trust boundary

Administrative channel ownership keeps routing and secret reference names out of developer
configuration. It does not isolate credentials from executable project code: Python tasks run
with the host's access, as the [security guide](../deploying/security.md) explains. A local alert
process receives only its channel's credentials through the private pipe; agents receive none
and ask the server to deliver.
