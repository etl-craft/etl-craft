# Checking a deployment: `doctor` and `setup`

## `etl-craft doctor`

`doctor` checks a configuration end to end and reports every problem it finds, not only the
first. Each line is one check:

```text
[OK  ] Configuration: /srv/etl-craft/craft-connector.yml (project /srv/etl-craft)
[OK  ] Settings: 6 from variables, 3 as written
[WARN] Setting used as written: Engine.prod.user is 'ETL_USER': no variable of that name is set in the environment source, so the text itself is the value
[OK  ] Engine DB secret: resolved from ENGINE_PROD_SECRET
[OK  ] Engine DB connection: PostgreSQL, schema etl_craft
[FAIL] Engine DB migrations: 1 pending: project/0003_owner.sql; run `etl-craft migrate`
[OK  ] Warehouse connection: Trino, schema analytics exists
[OK  ] Warehouse catalog: an Iceberg catalog
[OK  ] Email relay: smtp.example.com:587 answers
[OK  ] Project folders: sql_scripts, migrations in /srv/etl-craft
8 ok, 1 warning(s), 1 failed
```

Without a project, `doctor` checks erasure coverage for every active project and names
the project in each finding. Use `--project CODE` or `Orchestration.Project` to check one.
The deployment-wide check uses each project's approved bundle to reach its warehouse.
If a project has active erasure entries but no usable approved connector, doctor reports
that failure and continues checking other projects.

It exits 1 when any check fails, so it can gate a deployment. It checks:

| Check | Fails when | Warns when |
|---|---|---|
| Settings | | a value used as written reads like a variable name that is not set |
| Secrets | a profile's secret variable is not set | |
| Auth | | an `Auth_mode` has not been verified against a live service |
| Engine DB connection | the database cannot be reached, or its `Schema` does not exist | — |
| Engine DB distance | | one call to PostgreSQL takes 20 ms or more from this host, which delays every task; [run the API, UI and controller near the Engine DB](engine-db.md#keep-the-engine-db-close) |
| Engine DB tables and migrations | there are no Engine DB tables, a migration is pending, or an applied migration file has changed | |
| Active admin | no active admin exists; run setup interactively with writer credentials | |
| Engine DB write access | PostgreSQL grants writes to another login or PUBLIC | the SQLite file is writable by group or others |
| Warehouse | the database cannot be reached, its `Schema` does not exist, it is an in-memory DuckDB, or a Trino catalog is not Iceberg | |
| Email | the relay does not answer, TLS certificate or hostname verification fails, the CA file is unreadable, a login uses `Tls_mode: NONE`, or the `sendmail` program cannot be run | |
| Engine DB connection budget | the registered deployment total (or proposed first controller) exceeds 80% of PostgreSQL `max_connections`; lower pools/local slots or raise the server limit | |
| Resources and sizing | | a CPU or memory measurement is unavailable, so a stated fallback applies, or the topology is `CONTROLLER_AGENTS` |

The resource lines show the CPU and memory this process may use, where each was measured, the
`Deployment.Topology` (or the recommended one when none is set) and every size it implies; see
[deployment topologies](sizing.md). Doctor and setup only report: they never write
`craft-connector.yml`.

The relay check uses the configured TLS mode and CA certificate and sends `NOOP` without logging
in, so it never spends a login attempt against a relay that locks accounts out. Its output shows
the mode and trust source.

## `etl-craft setup`

If the project has migration files, set `Orchestration.Project` or run
`etl-craft --project CODE setup`. This applies even when all those files have already
been applied. Without a project, setup exits 32 before making changes.

`setup` is the one command for a new deployment and after every upgrade. It runs the same checks,
apart from the Engine DB's tables and migrations, and then:

- on a database with no Engine DB tables, creates them (as `init-db` does);
- applies every pending migration, packaged and your own (as `migrate` does);
- when no active admin exists, asks interactively for a new admin name and password
  (12–1024 characters), or binds `--oidc-subject SUBJECT` for SSO-only sign-in.

Run `etl-craft login` afterwards. A CI job that has no terminal signs in the same way, with the
password on stdin: `printf '%s\n' "$ADMIN_PASSWORD" | etl-craft login --name owner --password-stdin`
(terminal stdin and a lone `--name` are refused; it is a password sign-in, not SSO). The same local writer-credential boundary supports admin
recovery if every admin was disabled or demoted. It creates a distinct identity and never
restores old credentials or exposes recovery over HTTP. With an existing active admin,
setup requires a signed-in admin; unattended deployments supply `ETL_CRAFT_TOKEN`.

If any check fails, `setup` changes nothing and exits 1: every connection a run needs must work
before it builds anything. On an Engine DB that is up to date it changes nothing and says so, so
it is safe to run on every deployment.

`setup` creates only the Engine DB's own tables. The Engine DB's schema, the warehouse database and
schema, and the email relay must already exist; the failed check names what is missing. A SQLite
Engine DB is the exception: etl-craft creates its file, and the folder holding it.

To check the pipelines themselves, run [`validate`](../guides/validating.md).

`init-db` and `migrate` run on the controller's host for doing either step alone; see
[Engine DB setup and upgrades](engine-db.md).

Doctor also checks each configured key, certificate, CA and sendmail file for readability,
reporting the absolute path. Relative paths, including PostgreSQL's `sslrootcert`, `sslcert`
and `sslkey` URL parameters, start beside `craft-connector.yml`, regardless of the working
directory. Symlinked configs use the link's directory.

`setup --print-grants` prints PostgreSQL owner, engine and reader role statements for review and
executes nothing. On SQLite it explains the file-permission boundary. See
[Actors and write guards](engine-db.md#actors-and-write-guards) for deployment privileges.

## Unattended first admin

Without a terminal, setup refuses to leave an installation without an administrator. Pipe one
password line from your secret manager (never put the value in an argument):

```sh
printf '%s\n' "$BOOTSTRAP_ADMIN_PASSWORD" | etl-craft setup --admin-name owner --password-stdin
```

The existing password policy applies. This works only while no active admin exists; afterwards
use `account add` or `account reset-password`. Terminal stdin is refused with --password-stdin,
so passwords cannot accidentally be typed visibly. Interactive setup retries a password that
fails the policy up to three times.

`doctor --format json` and `setup --format json` report the declared deployment as `topology`.
