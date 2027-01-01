# Operating a server from your own installation

Install etl-craft on your laptop or CI runner and operate an existing server by its URL.
You need an account on that server and access to the project, but no Engine DB or warehouse
credentials, drivers or network access to those databases. The server holds those credentials
and executes the work.

## Install and sign in

```bash
pip install etl-craft
etl-craft login --api https://etl.example.com
```

Use the server's base URL, without `/ui` or `/api/v1`. Enter your account name and password
at the prompts. If the server offers SSO, answer yes to **Sign in with SSO?**, open the
verification URL and enter the displayed device code in your browser. The CLI waits for the
server to verify the sign-in. Your administrator must have configured device flow with the
identity provider.

Sign-in stores credentials privately for that server URL. Access tokens last one hour;
the CLI renews them using a refresh token lasting `Auth.Refresh_days` (default 30 days).
A service token already set in `ETL_CRAFT_TOKEN` takes precedence over a stored user session;
unset it when signing in as yourself.

Name the server once for the shell session, and select the server's project code explicitly:

```bash
export ETL_CRAFT_API=https://etl.example.com
etl-craft whoami --project SALES
etl-craft pipelines --project SALES
```

`--api` overrides `ETL_CRAFT_API` for one command. `--project` selects the metadata namespace
on that server, not a local directory. If a local `craft-connector.yml` selects a different
project, use that project's own directory instead; conflicting selections are refused.
Read-only commands need no local connector file when you pass `--project`.

## Who deploys

| | Working alone, or on a local setup | Enterprise team |
|---|---|---|
| Who deploys | you, from your laptop | CI, with its own service account |
| What a deploy carries | code and connector together | CI: `--only code`. An administrator: `--only connector` |

In an enterprise team, access control decides what an engineer can change. Give each one only
what the work needs:

| Who | Development projects | Production projects |
|---|---|---|
| Engineers | `CAN_RUN`, and the action `pipelines re-parse` | `CAN_RUN`, or `CAN_VIEW` |
| CI's service account | the action `deploy` | the action `deploy` |
| Administrators | deployment role `admin` | deployment role `admin` |

```bash
etl-craft access grant --group engineers --role CAN_RUN --project sales_dev --reason "Development"
etl-craft access grant --group engineers --action "pipelines re-parse" --project sales_dev --reason "Try SQL changes"
etl-craft access grant --account ci --action deploy --project sales_dev --reason "Deploys"
```

Add `--pipeline SALES_DAILY` to the second grant to allow refreshing that pipeline alone.

Engineers cannot deploy with these grants, and `pipelines re-parse` works only in `RELAXED`
projects, which a production project can never be.

### Trying a change in development with SQL

On a PostgreSQL Engine DB, an engineer can change the config rows of a `RELAXED` project directly
and refresh the pipeline with `etl-craft pipelines re-parse --pipeline SALES_DAILY`. The controller
also picks the change up on its own. What happens at the next deploy:

| Change made with SQL | After the next deploy |
|---|---|
| a value that the config files hold | the file's value is back |
| a row deactivated that the files keep active | active again |
| a row added that no file has | stays, since a deploy never retires a row that is missing from the files |

To keep a change, put it in the config files; `etl-craft config export` writes the current rows to
copy from. Remove an experiment by setting its `ACTIVE_FLAG` to `N`.

## Plan and deploy from a laptop

This is for someone working alone, or for a local setup. In an enterprise team, CI
[deploys](#deploy-from-ci).

Start with your team's checked-out project directory, containing `craft-connector.yml` and
its `config/`, scripts and any `seeds/`. Connection secrets in the connector remain variable
names; you do not need their values locally. You need
`CAN_MANAGE` on the project, and a server project configured with `Artifacts.Store`.
Remote deploy requires that store; without it, deploy reads the server's host directory and
refuses API deployment. Changing the approved connection contract requires an admin.

```bash
etl-craft deploy --project SALES --project-dir ./sales-project --plan
etl-craft deploy --project SALES --project-dir ./sales-project
```

To deploy the connector and project code from separate repositories, pass `--only`:

```bash
# Administrator: publish craft-connector.yml while keeping currently deployed code
etl-craft deploy --project SALES --project-dir ./connectors/SALES --only connector --plan
etl-craft deploy --project SALES --project-dir ./connectors/SALES --only connector

# Project CI: publish code and config while keeping the last published connector
etl-craft deploy --project SALES --project-dir ./sales-project --only code --plan
etl-craft deploy --project SALES --project-dir ./sales-project --only code
```

Omitting `--only` publishes both code and connector (the default). `--only code` ignores any
local `craft-connector.yml` and reports `connector left unchanged`; if the project has never
had a connector published, it fails and asks an administrator to deploy the connector first.
Changing the approved connection contract still requires the admin role in every mode. See
[keeping the connector private](configuration-files.md#keeping-the-connector-private) for the
two-repository workflow layout.

Review the plan before applying it. `--plan` checks the uploaded files, validates and rolls
back config changes, and lists seed tables; it publishes nothing and changes nothing.
Deploy uploads the project, then applies config files, publishes a bundle to the configured
store and re-parses pipelines in one Engine DB transaction: any refusal or failure there,
including a failed publication, changes nothing. Seeds load after that commit. A project
without `config/` skips the config files. See [configuration files](configuration-files.md)
for the CSV format and merge rules.

Project migrations are different: `migrate` is host-only and must run on the controller's
host. Deploy does not send or apply `migrations/`. Have the deployment administrator apply
reviewed migrations there using the [migration guide](configuration-migrations.md).

## Deploy from CI

Have an administrator issue a SERVICE account token and grant that account the action `deploy` on
the project, plus `run` if the job starts runs. Add `--only code` when administrators publish the
connector ([who deploys](#who-deploys)).
Store it in your CI secret store and inject it as `ETL_CRAFT_TOKEN`; never put its value in the
repository or a command argument. Service tokens do not refresh. Rotate them before expiry.
With the project checked out and the token injected, the job runs:

```bash
export ETL_CRAFT_API=https://etl.example.com
etl-craft deploy --project SALES --project-dir ./sales-project --plan --yes
etl-craft deploy --project SALES --project-dir ./sales-project --yes
etl-craft run --project SALES --pipeline-code SALES_DAILY --reason "CI deployment" --yes
```

Use a reviewed plan as your deployment gate. `--yes` supplies the production project
confirmation for unattended commands; it does not bypass authorization or validation.

## Run, watch and step in

An operator with the appropriate pipeline grant can submit a run. A whole-pipeline run over
the API submits work for the controller; a successful submission does not mean the load has
finished. Copy the returned run identity and use it for later commands. The numbers below
stand for identities returned by your server:

```bash
etl-craft run --project SALES --pipeline-code SALES_DAILY --reason "daily load"
etl-craft history --project SALES --pipeline-code SALES_DAILY --all
etl-craft status --project SALES --pipeline-code SALES_DAILY --run-id 42
etl-craft steps --project SALES --pipeline-code SALES_DAILY --run-id 42
etl-craft history --project SALES --pipeline-code SALES_DAILY --task-code load_orders --all
etl-craft logs --project SALES --attempt-id 4812
```

Watch progress by repeating `status` for that exact run, or open the server's browser UI.
`steps` shows task status and parameters; task history lists attempts. Use an attempt id
for its log. To step in, inspect the failure
and record a reason for the intervention:

```bash
etl-craft stop --project SALES --pipeline-code SALES_DAILY --run-id 42 --reason "bad source file"
etl-craft run --project SALES --pipeline-code SALES_DAILY --run-id 42 --recover --reason "source repaired" --request-key repair-42
```

Recovery prepares unfinished work and keeps successful/skipped tasks and checkpoints. Follow
its returned execution identity explicitly when resuming; see [stepping in](run-control.md)
for recovery, marks and reruns. These actions retain the server's role, grant and governance
checks and audit records.

## Connection failures and host work

Use HTTPS. Plain HTTP is accepted only for this machine (`localhost`, `127.0.0.1`, `::1`),
for example the [package demo's local server](https://github.com/etl-craft/etl-craft/blob/main/examples/demo/README.md#operate-the-local-server).
Redirects are refused, so use the server's final address.

An unreachable server, or a response that is not etl-craft JSON, exits **27**. Check the URL,
network and server health before retrying. Connections and request sends keep a 60-second socket
timeout. Long operations such as deploy, full validation, erasure and warehouse maintenance wait
for the server without a client read deadline. Other actions exit **33** if the response stalls for
60 seconds after the request was sent. The server may still be completing it. Check its audit
record or the action's read command before retrying. For deploy, run `deploy --plan` to see which
config changes remain and check the audit for the deployment outcome. For a run, check `status`
using the exact run identity. Other refusals keep their own exit codes and explain the remedy.

Engine DB setup and migrations, local diagnostics and exports, and starting server processes
are host work. The [generated actions reference](../reference/actions.md) is the authority for
where each action runs and which role it needs; the CLI refuses host-only actions over
`--api` with the action's remedy. This includes project migrations even though deploy can
apply config remotely. Paths in a remote request name the server's files, so `generate-docs`
over `--api` writes the server's `Docs_site.Output` and refuses `--output`.

When finished with your user session:

```bash
etl-craft logout
```

Logout, account disabling or refresh-token revocation ends that session. See
[server security](../deploying/security.md#operating-a-server-from-your-own-installation)
for the token and transport policy.
