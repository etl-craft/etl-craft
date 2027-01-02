# Compatibility policy

The compatibility baseline is **0.9.0**. Alphas (`0.9.0aN`) are unsupported once 0.9.0 ships;
surfaces introduced in an alpha may be removed or renamed before 0.9.0 with no deprecation
window. Version 1.0.0 follows user feedback; it does not reset these guarantees.

This page states the release contract, not a claim that unreleased compatibility gates
already pass. The package currently identifies itself as 0.9.0a1 in
[`pyproject.toml`](https://github.com/etl-craft/etl-craft/blob/main/pyproject.toml).
Engine DBs created by alphas (`0.9.0aN`) are refused and recreated; the upgrade test starts
from the 0.9.0 schema fixture and every later published version's. The rolling checks below are unit-level until 0.9.0 is cut; the release gate then certifies
actual mixed-version controller, UI, agent and CLI deployments and previous binaries against
the upgraded database. No released 0.9.x binary exists to run that acceptance today.

## Versioning and public surfaces

The package uses `MAJOR.MINOR.PATCH`. Patch releases fix defects without breaking contracts;
minor releases add compatible features. Every later 0.x and 1.x release must continue to read
Engine DBs, `craft-connector.yml`, configuration CSVs, CLI invocations, JSON documents and the
version-one HTTP API from 0.9.0 on. **Removal waits until 2.0.0**, after at least one complete
minor release with a warning. Moving from 0.x to 1.0 is not permission to break this contract.
Names in the Engine DB and in config files have one exception, [below](#names-that-mislead).

| Surface | Breaking changes that cannot ship in a compatible release | Compatible evolution and existing evidence |
| --- | --- | --- |
| CLI | Removing/renaming flags or commands, changing accepted values or established meanings/defaults, reassigning exit codes, or changing machine-readable output contracts | Add optional features without changing old invocations. Human-readable text may gain explanation, but promised columns/streams and JSON remain contracts. The parser lives in [`cli/__init__.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/cli/__init__.py) and command modules; [`test_core_errors.py`](https://github.com/etl-craft/etl-craft/blob/main/tests/unit/test_core_errors.py) checks released exit-code numbers and distinct codes per error. |
| HTTP | Removing/changing version-one routes, methods, authorization requirements, request/response fields, types or meanings; adding a required input to an existing request | Keep `/api/v1/` contracts additive; a new major API path does not remove v1 before the package's removal boundary. [`actions.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/services/operations/actions.py) and [`api/routes.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/api/routes.py) supply the registered action/route contract; [`test_action_routes.py`](https://github.com/etl-craft/etl-craft/blob/main/tests/unit/test_action_routes.py) checks their agreement. |
| JSON documents | Removing/renaming fields, changing types or meanings, making optional fields required, or silently changing a document's incompatible shape | Documents identify their contract as `"schema": "etl-craft/<kind>/<n>"`. Add optional response fields; readers tolerate unknown additive output fields. An incompatible document needs a new schema number and retained old readers/contracts until removal is permitted. [`serialization.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/services/operations/serialization.py) emits schema identifiers, rejects mismatches and checks required fields; it is not a complete cross-release test. |
| YAML and configuration CSVs | Removing/renaming keys or columns, changing accepted types/units/default meanings, adding required input without an old-input path, or silently ignoring unsupported input | Old files continue to work, except for a [renamed column](#names-that-mislead). New-only keys, columns and task parameters must be refused, never silently ignored. Name the required release only when the installed registry knows it; otherwise name the binary version, input and upgrade remedy. Current unknown-key checks are in [`loader_helpers.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/config/loader_helpers.py); config-file contracts live in [`services/config_files`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/services/config_files.py). Installed registry refusals are unit-tested; actual released mixed-version acceptance waits for 0.9.0. |
| Engine DB | Dropping/renaming tables or columns, narrowing types, making an existing column required, or changing meaning so supported older binaries cannot run | Post-0.9 migrations add tables, nullable columns or indexes only, except for a [rename](#names-that-mislead). Both dialect schemas/migrations must agree. Existing checks in [`engine/migrations.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/engine/migrations.py) protect the migration ledger and checksums; they do not by themselves prove old binaries run on a new DB. |
| Documented Python contracts | Removing public scripting/configuration/operation names or changing their established signature or behavior | Keep the documented entry points and explicitly exported names; private implementation details are not new promises merely because their source can be browsed. See the [Python API](../api/etl_craft/index.md) and [service-operation guide](../guides/service-operations.md). |

Bug fixes can correct behavior that contradicts a documented contract; their user-visible
impact still belongs in the changelog. Security fixes do not authorize silently reinterpreting
inputs. If a safe fix cannot preserve a promised contract, the maintainer must record the
conflict and obtain an explicit release decision.

## Names that mislead

A minor release may rename an Engine DB table, an Engine DB column or value, a config-file column
or a column etl-craft adds to warehouse tables when the old name misleads people. Names may
change; data is never lost:

- `etl-craft migrate` renames in place in the Engine DB and keeps every row.
- A config file with the old name is refused, and the message names the new one. There are no
  aliases: two names for one thing would stay forever.
- The changelog marks the release **Breaking** and lists every old and new name.
- Stop every etl-craft process, upgrade them together and run `migrate`. Such a release does not
  support a rolling upgrade, and an older version does not run on the upgraded Engine DB: restore
  the backup you took before the upgrade to go back.

CLI flags, the HTTP API, JSON fields and `craft-connector.yml` are not part of this exception.

## Supported Python surface

The [generated supported-contract list](../api/etl_craft/index.md#supported-python-contracts)
is the single inventory: the explicit `__all__` exports of `etl_craft`, `etl_craft.config`,
`etl_craft.services.operations`, `etl_craft.dialects.engine` and
`etl_craft.dialects.warehouse`, plus `ScriptTask`, `ScriptResult`, `Offset` and `ValidationTask`
from `etl_craft.scripting`. It is generated from the source exports on each build.
Everything else is implementation detail with no Python compatibility promise, including
names visible in the browsable reference but absent from that list. This does not remove
separate CLI, HTTP, JSON or Engine DB guarantees above.

## Forward upgrades and rolling operation

Engine DB migrations are forward-only. Every release after the baseline must upgrade every
earlier supported released baseline, including every earlier 1.x release once such releases
exist. There is no promise about nonexistent past 1.x releases and no down-migration path.

Every Engine DB starts from the 0.9.0 baseline, which `init-db` records in
`AUD_MIGRATIONS` with the SHA-256 of the `schema.sql` it applied; every later change is a
packaged migration numbered from `0001`. The alpha migrations are folded into that baseline:
an Engine DB whose ledger an alpha wrote is refused unchanged, naming the alpha, and is
recreated with `init-db`. The upgrade tests start from each
published version's schema and migration ledger in `tests/fixtures/schemas/`, as that version's
`init-db` stored them, and check upgraded structure against
fresh initialization and retained data by named columns on SQLite and PostgreSQL. Released
migration files remain immutable; corrections ship forward.

From 0.9.0, rolling upgrades across controller, UI, agent and CLI use declared same-major
compatible ranges and additive API contracts instead of exact-version equality. The explicit
0.9.0-to-1.x baseline guarantee above also holds; “same major” cannot cancel it. Each release
must document its compatible ranges and exercise old/new role combinations and the previous
suite on the upgraded database in the **release gate**, not by repeating suites on every PR.
No untested version range is implied by the Python package's installation metadata.

Except in a release that [renames](#names-that-mislead), post-0.9 migrations must leave supported
older binaries usable against the upgraded database.
Rollback is reinstalling a compatible previous binary, **not** reversing the migration.
This additive rule concerns package Engine DB migrations; it does not permit destructive
team metadata edits or warehouse writes without their own controls. New features may need
new settings/columns/parameters, but older binaries must refuse unsupported inputs rather than ignoring them. They name a
required release only when their installed registry knows it, as detailed below. Back up and follow the [deployment guide](../deploying/index.md)
for the installed release.

### Implemented checks and their limits

[`require_peer_version`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/core/compatibility.py)
is the one package peer rule: a local `M.x.y` accepts `>=M.0.0,<(M+1).0.0`, including newer
minor and patch peers. A different major or malformed version is refused, naming both versions,
the expected range and the component to upgrade. Agent admission calls this function instead
of comparing package versions for equality. Controller heartbeats only record versions; the
UI and CLI do not currently negotiate package versions. They retain their additive response
readers. A required field must not be added to an existing wire document without a default;
the existing JSON schema checks still refuse a different document generation or a missing
required field. The same-major rule is not permission to change `/api/v1` or schema contracts.

[`verify_ledger`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/engine/migrations.py)
keeps known migration checksums immutable. From package 0.9.0 onward it accepts later Engine
migration filenames, while still refusing missing earlier files, changed known files and
missing project files. Newer binaries still require their own migrations to have been applied.
Pre-0.9 binaries retain strict ledger verification. Future Engine entries rely on the additive
release gate and the actor-guarded ledger, not on an older binary understanding future SQL.

The [additive SQL check](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/dialects/engine/compatibility.py)
allows only new tables, indexes and nullable columns; drops, renames, type changes, data
rewrites, Python conversion markers and non-null column additions (including those with defaults) are refused. Its
[repository test](https://github.com/etl-craft/etl-craft/blob/main/tests/unit/test_additive_compatibility.py)
scans migrations absent from the `v0.9.0` tag once that tag exists (fetch the baseline tag in
the gate checkout). Until then it exercises
synthetic allowed/refused SQL.

### Release-aware input refusals

The installed [`INTRODUCED` registry](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/core/compatibility.py)
records settings, config-file columns, built-in task/pipeline parameters and CLI options.
Existing names are registered at their first stable contract baseline, 0.9.0, rather than
claiming their historical pre-stable creation dates. Every release adding a name must add
its introducing release to this module. The
[inventory test](https://github.com/etl-craft/etl-craft/blob/main/tests/unit/test_rolling_compatibility.py)
compares it with the accepted loader, CSV, handler and CLI inventories and refuses an
unregistered addition. Python scripts' own argument names belong to the team, not this registry.

An unsupported name known to the installed registry names its required release. An unknown
future name **cannot** name a release the binary has never heard of: it instead names the
installed binary version, the input name and the remedy, “upgrade the component to a release
that supports this input”. There is no external manifest or future-release lookup. YAML and
CSV readers, CLI option parsing and parameter validation use that shared refusal. Built-in
handlers also refuse unknown task parameters before local or agent execution; validation no
longer warns and proceeds. Unknown additive **response** fields remain accepted, as required
for rolling API compatibility; this rule concerns inputs, not response extensions.

## Deprecation warnings

A removal announced in a minor release remains available for at least the next complete
minor release with warnings; removal is no earlier than 2.0.0. Every warning names the
surface, replacement/remedy, first deprecated release and earliest removal release. Release
notes and the reference page carry the same information.

| Kind of surface | Where a deprecation warning must appear |
| --- | --- |
| CLI command/flag or exit/output contract | CLI logging at WARNING on standard error when used, keeping JSON/standard output parseable; document exit-code changes before the removal release. |
| HTTP route/request/response field | The affected HTTP response's `Deprecation` header, plus a server operation-log warning; the API reference names the replacement. Do not add warnings to a JSON body's unrelated data fields. |
| JSON schema/field | The consuming CLI's standard-error warning or the HTTP response header/server log, according to transport; Python consumers use `DeprecationWarning` at the documented entry point. |
| YAML key, CSV column or task parameter | The shared loading/validation operation logs WARNING when it encounters the deprecated input: CLI standard error or server logs, plus the configuration reference. |
| Documented Python helper | `DeprecationWarning` at the caller-visible entry point with the replacement named. |
| Engine DB contract | Migration/startup operation logging and release/upgrade notes; retain additive compatibility. A warning is not permission to remove a DB object before 2.0.0; a [rename](#names-that-mislead) needs none. |

This table specifies how future deprecations must be delivered; it does not claim these
channels are already installed on every surface. No new deprecation or warning is introduced
by this documentation change. Current logging/output separation is implemented in
[`core/log.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/core/log.py) and
[`cli/output.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/cli/output.py).

## Supported and tested matrix

Entries below describe the checked-in matrix, not every version a driver might accept.
A code path for an older database does not establish that version as tested. Recheck these
source files for each release; a newer unbounded installer match is not additional test evidence.

| Runtime/Engine DB | Repository-backed coverage | Evidence |
| --- | --- | --- |
| Python 3.11, 3.12, 3.13 | Release matrix on Linux (`ubuntu-latest`) and macOS (`macos-latest`); each runs applicable tests without local services. Linux service suites are separate. Windows is not a supported release-matrix entry. | [Release workflow](https://github.com/etl-craft/etl-craft/blob/main/.github/workflows/release.yml), job `python-platform`; [`pyproject.toml`](https://github.com/etl-craft/etl-craft/blob/main/pyproject.toml) declares `requires-python = ">=3.11"` and these three classifiers. The open-ended lower bound is not a claim of tested Python 3.14+. |
| PostgreSQL 16 (Engine DB); PostgreSQL 11, 12, 14 and 16 (native warehouse) | Engine DB local/CI service runs PostgreSQL 16 (including a TLS instance). Native warehouse load-rules, rejects and SCD lifecycle suites are tested on PostgreSQL 11, 12, 14 and 16; CI runs 16. No wider tested major-version range is inferred. | [`docker-compose.yml`](https://github.com/etl-craft/etl-craft/blob/main/docker-compose.yml) defaults to `postgres:16` (selectable via `ETL_CRAFT_TEST_POSTGRES_IMAGE` for warehouse tests); [CI workflow](https://github.com/etl-craft/etl-craft/blob/main/.github/workflows/ci.yml) starts these services on 16. |
| SQLite supplied with the tested Python runtime | Engine DB suite; no independent SQLite version range is asserted. | [`required-suites.toml`](https://github.com/etl-craft/etl-craft/blob/main/release/required-suites.toml), `engine-sqlite`, and [engine dialect registry](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/dialects/engine/__init__.py). |

PostgreSQL before 15 has documented transactional UPDATE/INSERT/DELETE fallbacks rather
than MERGE for merges, protection and erasure. Before 16, PostgreSQL warehouses use a
session-scoped temporary helper (`pg_temp.etl_input_is_valid`, requiring the database
`TEMPORARY` privilege) instead of `pg_input_is_valid`; CI runs 16, and input checks before
16 are slower (about 7.5 s per million values).
Sources: [human overrides](../guides/human-overrides.md#atomicity-outside-writers-and-recovery),
[erasure](../guides/erasure.md) and [SQL tasks](../guides/sql-tasks.md).

The warehouse dialect list comes from the
[registry](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/dialects/warehouse/registry.py),
[format descriptions](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/dialects/warehouse/__init__.py)
and [connection specifications](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/config/auth.py).
Extras and driver constraints are in
[`pyproject.toml`](https://github.com/etl-craft/etl-craft/blob/main/pyproject.toml).

| Warehouse | Tested table format | Installation and coverage evidence |
| --- | --- | --- |
| PostgreSQL | Native | Core psycopg/SQLAlchemy driver; local `warehouse_postgres` and `warehouse-local` CI shard. |
| DuckDB | Native | `duckdb` extra (`duckdb-engine`, `duckdb`); local `warehouse_duckdb` and `warehouse-local` CI shard. |
| DuckDB | Iceberg through the local REST catalog | Same `duckdb` extra; `warehouse_duckdb_iceberg`, `warehouse-iceberg` CI shard. |
| Generic | Native | no extra: the database's SQLAlchemy dialect and driver, installed by the team. CI runs the SQL actions, landings, load rules, business rules, seeds, uploads, locks and erasure on PostgreSQL 16 and DuckDB as `jdbc:generic:`; MySQL 8.4 runs locally before a change to it. Other databases are untested. |
| Trino | Iceberg | `trino` extra (`trino[sqlalchemy]`); `warehouse_trino_iceberg`, `warehouse-iceberg` CI shard. Local fixture pins Trino 483 and Iceberg REST fixture 1.10.1 in the compose file. No native Trino format is claimed. |
| Snowflake | Native and Iceberg | `snowflake` extra (`snowflake-sqlalchemy`); credentialed live-cloud `cloud_snowflake` acceptance, outside PR CI. [Iceberg dialect](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/dialects/warehouse/snowflake_iceberg.py) defines managed/external volume behavior; writes to externally managed catalogs depend on the integration. |
| Databricks | Delta, and Delta with UniForm readable as Iceberg | `databricks` extra (`databricks-sqlalchemy`, `databricks-sql-connector`, SQLAlchemy constraint); credentialed live-cloud `cloud_databricks` acceptance, outside PR CI. [UniForm dialect](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/dialects/warehouse/databricks_iceberg.py) enables Iceberg metadata; this is not a claim of a separate native Iceberg writer. |

Every row's coverage classification is backed by
[`release/required-suites.toml`](https://github.com/etl-craft/etl-craft/blob/main/release/required-suites.toml)
and [`scripts/ci_shards.py`](https://github.com/etl-craft/etl-craft/blob/main/scripts/ci_shards.py).
Snowflake/Databricks have live acceptance suites; availability and results belong to each
candidate's evidence, not a timeless promise that today's cloud credentials/compute work.
DuckDB, PostgreSQL and Trino/Iceberg are covered by local/CI services, not cloud-provider
acceptance. A declared dialect/driver alone does not certify every vendor server release.

## Pre-0.9.0 cleanup inventory and release notes

Before the 0.9.0 public surface freezes, remove aliases, compatibility branches and exports
that have no retained contract or runtime purpose. Do not invent compatibility layers for
unreleased APIs. Once a name becomes a 0.9.0 contract, keep it under the rules above.
The [changelog](https://github.com/etl-craft/etl-craft/blob/main/CHANGELOG.md) starts at
`0.9.0a1` and records each alpha and subsequent release.

This inventory removes **no public names and no dependencies**. There is no evidence-backed
unused runtime dependency to delete. A repository search cannot establish whether downstream
users call a documented/exported name; lack of an in-repository caller alone does not authorize
breaking it. The following candidate families are retained rather than silently deleted:

| Candidate family | Evidence and disposition |
| --- | --- |
| Package/configuration/operation/dialect exports | Explicit `__all__` exports in [`etl_craft`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/__init__.py), [`config`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/config/__init__.py), [`operations`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/services/operations/__init__.py) and both dialect package initializers. All 31 export entries were inventoried; these include active internal callers and documented entry points, not proven unused aliases. `load_config`, `OperationContext`, JSON converters and scripting contracts appear in the Python/service guides. Retain; any public removal needs contract-specific evidence and an owner decision. |
| Exact agent-version and current-schema checks | Retain current pre-0.9 safeguards while the rolling contract is implemented and tested. Deleting a check alone would allow unverified combinations, not implement compatibility. |
| SQL type aliases, PostgreSQL pre-15 fallbacks and SQLite legacy ALTER handling | Warehouse type normalization and dialect-specific data preservation are active database behaviors, not obsolete CLI aliases. Retain; removal changes supported operations or upgrades. |

Earlier CLI/config renamings already removed their aliases, as recorded in Unreleased
changelog entries and [`test_cli.py`](https://github.com/etl-craft/etl-craft/blob/main/tests/unit/test_cli.py).
This inventory does not repeat those removals or claim all public implementation helpers can
safely be deleted. No removal decision for the retained candidates is made here.

The core runtime dependency list is unchanged before and after this inventory:

| Dependency (constraint retained) | Direct runtime role and evidence |
| --- | --- |
| `jinja2>=3.1.6,<4` | Sandboxed email templates: [`handlers/email_templates.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/handlers/email_templates.py). It is not just the removed browser template renderer. |
| `psutil>=6.0,<8` | Resource accounting and process identity: [`core/agent_resources.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/core/agent_resources.py), [`core/resources.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/core/resources.py). |
| `psycopg[binary]>=3.3.6,<4` | Engine DB PostgreSQL connections and leadership: [`controller/leadership.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/controller/leadership.py), [`dialects/engine/postgres`](https://github.com/etl-craft/etl-craft/tree/main/src/etl_craft/dialects/engine/postgres). |
| `pyyaml>=6.0.3,<7` | Connector loading: [`config/loader.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/config/loader.py). |
| `sqlalchemy>=2.0.54,<3` | Engine/warehouse database access: [`dialects/engine/base.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/dialects/engine/base.py). |
| `sqlglot>=30.22,<30.23` | SQL parsing and validation: [`dialects/business_rules.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/dialects/business_rules.py). |
| `watchdog>=6,<7` | Runtime file-event observation: [`execution/file_events.py`](https://github.com/etl-craft/etl-craft/blob/main/src/etl_craft/execution/file_events.py). |

Optional drivers/plugins remain extras, not silently promoted into core. Their explicit roles
are warehouse drivers above, `excel` upload/workbook support, `ui` HTTP/browser service and
OIDC cryptography, `aws` object-store integration, and `publish` ngrok hosting, as listed in
[`pyproject.toml`](https://github.com/etl-craft/etl-craft/blob/main/pyproject.toml).
Development/docs packages stay in their dependency groups. **Before = after:** jinja2, psutil,
psycopg, pyyaml, sqlalchemy, sqlglot, watchdog. **Deleted public names: none.**
