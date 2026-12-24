# Troubleshooting a first deployment

etl-craft fails rather than guesses, so a new deployment usually stops on a message that names
what it found and what it expected. These are the messages a first install meets most often,
in the order a deployment reaches them. `etl-craft doctor` checks many of them before anything
starts (see [Checking a deployment](doctor-and-setup.md)).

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
