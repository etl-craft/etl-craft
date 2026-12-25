# Troubleshooting a first deployment

etl-craft fails rather than guesses, so a new deployment usually stops on a message that names
what it found and what it expected. These are the messages a first install meets most often,
in the order a deployment reaches them. `etl-craft doctor` checks many of them before anything
starts (see [Checking a deployment](doctor-and-setup.md)).

## The image build needs BuildKit

```text
DEPRECATED: The legacy builder is deprecated and will be removed in a future release.
...
the --mount option requires BuildKit
```

Docker's buildx component is missing, so it fell back to its old builder, which cannot build the
[project Dockerfile](Dockerfile). With `DOCKER_BUILDKIT=1` set, Docker says `BuildKit is enabled
but the buildx component is missing or broken` instead. Install the package,
`docker-buildx-plugin` in Docker's own repositories and `docker-buildx` in some distributions,
and check it with `docker buildx version`.

## The project image build finds two versions

```text
BASE_IMAGE has etl-craft 0.9.0a2, but ETL_CRAFT_REQUIREMENT (etl-craft[duckdb]==0.9.0a1)
installs etl-craft 0.9.0a1. Use the same version in both.
```

The [project Dockerfile](Dockerfile) adds your warehouse's extra to the base image, so both build
arguments must name the same version. Change them together when you upgrade.

An older copy of this Dockerfile does not check. Given two versions it still builds, and the image
reports the base image's version while it runs the other version's code. This command lists one
folder for a good image and two for a mixed one, which you need to build again:

```sh
docker run --rm --entrypoint sh IMAGE \
  -c 'ls -d /opt/etl-craft/lib/python3.11/site-packages/etl_craft-*.dist-info'
```

## The Engine DB schema does not exist

```text
error: the Engine schema 'etl_craft' does not exist in database 'etl_craft'; create it first
(CREATE SCHEMA etl_craft) — etl-craft does not create PostgreSQL schemas
```

etl-craft creates its tables, never the PostgreSQL database or schema that holds them. Create
the schema named by `Engine.Schema` as the database owner before `etl-craft setup`, in the
same step of your deployment that creates the database:

```sql
CREATE SCHEMA etl_craft;
```

Warehouse schemas work the same way: create every schema your tasks write to before the first
deploy. Only SQLite files are created by etl-craft.

## The connector names an unknown warehouse

```text
error: craft-connector.yml: Warehouse.Name 'PostgreSQL' must be one of ...
```

`Warehouse.Name` takes the spellings the message lists (`Postgres`, `DuckDB`, `Trino`,
`Snowflake`, `Databricks`), not the database's own product name.

## A connector variable is not set

```text
error: craft-connector.yml: Secrets.Profile: no variable named ETL_CRAFT_PROFILE is set;
defined profiles are ['prod']; set the variable to a defined profile
```

Every process that reads `craft-connector.yml` resolves it in full: the controller, the UI
server, each agent and the CLI that runs `etl-craft deploy` or `validate`. Each of them needs
`ETL_CRAFT_PROFILE` and every variable the selected profile names, including settings read from
a variable such as `Orchestration.Allowed_auto_restarts`. When one process starts and another
refuses, compare their environments.

## The project directory is read-only

```text
PermissionError: [Errno 13] Permission denied: '/etc/project/.catalog.build.lock'
```

The directory holding `craft-connector.yml` is the [project directory](project-layout.md), and
the controller writes there: the catalog site and its build lock, and task logs under
`Orchestration.Log_dir`. Mounting the connector file alone into a read-only folder, as a
Kubernetes ConfigMap or a `:ro` Docker volume does, leaves no place to write. Mount the project
directory writable for the controller's user, or copy the connector into one at start.

## A server command has no account

```text
error: no signed-in account for postgresql+psycopg://engine:5432/etl_craft#etl_craft; run
`etl-craft login`, or set ETL_CRAFT_TOKEN for a service account
```

Every command except `login`, and `setup` on a new Engine DB, acts as an account. People sign
in with `etl-craft login`; long-running processes (`controller`, `ui`) and scripts take a
service token in `ETL_CRAFT_TOKEN`. Create one with `etl-craft token create` after setup, and
give it to the UI server as well as the controller.

The variable wins over a saved sign-in. When it is set, the message names it instead:

```text
error: ETL_CRAFT_TOKEN is not an active token for ...: unknown, expired or revoked; ...
error: ETL_CRAFT_TOKEN is set but empty; ...
```

A rebuilt Engine DB does not know the tokens of the old one, and a container environment often
sets the variable to an empty placeholder until the token exists. Create a new token, or unset
the variable for administrator commands that should use your own sign-in.

With `--api`, a sign-in belongs to one server address, so the message names that instead:

```text
error: not signed in to https://etl.example.com; run `etl-craft login --api https://etl.example.com`
```

Sign in with the exact address the command uses. A container keeps no saved sign-in after it is
replaced; give it `ETL_CRAFT_TOKEN`.

## A production command stops for confirmation

```text
error: project 'SALES', environment PRODUCTION: clone requires confirmation; type 'SALES' at a
terminal, or pass --yes for unattended execution
```

A command that changes a project whose environment is `PROD` asks for the project's code. Without
a terminal, or with `CI` set, nobody can answer, so it refuses before changing anything. Pass
`--yes` in scripts, scheduled jobs and CI. Test and development environments never ask, so a
script that passes there can still stop on its first production run.

## An agent is refused plain HTTP

```text
error: --api 'http://ui:8730': plain HTTP is refused except to localhost; use https://
```

Agents send their token on every request, so they reach the API over TLS unless it runs on the
same host. Put TLS in front of the UI server ([Behind a load balancer](load-balancer.md)), and
point `ETL_CRAFT_API` at the `https://` address. With a private certificate authority, give
the agent its certificate through `SSL_CERT_FILE`.

## An agent's token is bound to another pool

```text
error: agent 5: token pool='warehouse', requested pool='default'; expected its bound pool; use
a token created with --role agent --pool default
```

An agent token is created for one pool (`etl-craft token create --role agent --pool
warehouse`), and the agent must ask for that pool: `etl-craft agent --pool warehouse`. Without
`--pool` an agent asks for `default`. See [Agents and the queue](agents.md).

## Scheduled pipelines never start

```text
INFO etl_craft.controller.supervisor: Orchestration.Allowed_auto_restarts=NONE: no scheduled
pipeline runs
```

The controller logs this once when it starts. Its profile's `Orchestration.Allowed_auto_restarts`
leaves out `SCHEDULE`, so no schedule starts a run, while manual runs still work. Set it to
`SCHEDULE|ALWAYS`, the default, where schedules should run, and restart the controller.

When the profile reads the setting from a variable, check the value the controller received, not
the one in your file. Docker Compose takes a variable exported in the shell before the same
variable in `--env-file` or `.env`; `docker compose config --environment` prints the values it
uses. When automatic starts are allowed again, each pipeline's `CATCHUP` decides which missed
ticks run (see [Running the controller](controller.md)).

## A SQL script writes a managed table

```text
[FAIL] SI_REPAIR.repair_input: SQL_SCRIPT sql_scripts/repair.sql statement 1 (UPDATE ...)
writes managed target lnd.transactions, owned by managed task SI_LOAD.load (SQL_ACTION=
OVERWRITE_TABLE); expected managed targets to change only through managed SQL actions; ...
```

A table that a managed SQL task writes changes only through managed SQL actions, so its audit
columns, hashes and lineage stay true. Write the change as a managed task on the same target:
a SELECT that returns the corrected rows, under `SQL_ACTION=OVERWRITE_TABLE`, `SCD1_MERGE` or
`DELETE_ROWS`. `SQL_SCRIPT` may still run statements that change no rows, such as `ANALYZE`,
`VACUUM` or `GRANT`.

## The Engine DB was created by an alpha

```text
error: this Engine DB was created by etl-craft 0.9.0a13 or a later alpha (...); Engine DBs from
0.9.0 alphas are not supported: ... Nothing was changed. Create a new, empty Engine DB with
`etl-craft init-db` (or `setup`) and deploy the project to it again; ...
```

Upgrades in place start with 0.9.0; alphas have no upgrade path. Create a new Engine DB and deploy
the project's files to it. Run history stays in the old database, so keep that database if you
still need to read it. See [Setting up and upgrading the Engine DB](engine-db.md).

## After an upgrade, sign-in is refused

```text
error: Engine DB postgresql+psycopg://engine:5432/etl_craft#etl_craft is at migration 0001, this
etl-craft needs 0002; run `etl-craft migrate` as an admin
```

A new package refuses an Engine DB it has not migrated, `login` included. Upgrade in this order:
install the new package, run `etl-craft migrate` (it asks for an administrator's name and
password when no session is valid), then sign in and start the controller, UI and agents. See
[Upgrading etl-craft](operations.md#upgrading-etl-craft).

## After an upgrade, the cloned audit tables drift

```text
source aud_mirror.aud_task_attempts: schema drift: warehouse adds column run_label (VARCHAR);
add it to columns.csv
```

When a release adds a column to an audit table, [cloning](cloning.md) adds it to the warehouse
copy too. A project that declares its copies in `columns.csv` then declares the new column, as
the release notes list it.

## Probes restart a healthy server, or agents exit at start

The controller and UI answer `/health/live` while the process runs and `/health/ready` once the
Engine DB is reachable and migrated ([Cluster layouts](cluster.md)). Point liveness probes at
`/health/live`: a liveness probe on `/health/ready` restarts the server whenever the Engine DB is
briefly away. An agent exits when the API does not answer, so start agents after the UI server
reports ready, or let the supervisor restart them.
