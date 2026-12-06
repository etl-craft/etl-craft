# Release evidence

A version is releasable only when every suite in [required-suites.toml](required-suites.toml)
has passing evidence recorded on the commit being released.

Run `make regressions` before recording evidence: every stabilization defect must have
a named, collected test in `regressions.toml`.

The installed-wheel suites and the Quick Start use the small package project in
`examples/demo`, on both Engine DBs and all four local warehouses. Pip and uv
installation and wheel/sdist checks remain required PR checks. S7.I supplies the
one-week endurance runner for the S8 deployment; the retired 0.4 soak is not reused.

## Recording evidence

```bash
make services-up                                   # the local services most suites need
python scripts/run_suite.py unit                   # or: make suite SUITE=unit
python scripts/run_suite.py package --wheel dist/etl_craft-0.1.0-py3-none-any.whl
```

Each run writes `release/evidence/<version>/<suite>.json`: the commit, whether the working
tree was clean, the exact marker expression, the full list of collected test ids, the recording
platform (`sys.platform`), the wheel's sha256 for suites that test the wheel, and each test's outcome.
The evidence format is schema 2; rerun suites to replace older evidence for a new release.
No failure text is recorded. Run suites from a clean, committed tree; evidence from a dirty
tree is rejected.

Evidence runs accept only reporting and early-stop arguments after `--` (`-q`, `-v`, `-x`,
`--maxfail=N`, `--tb=short`, and similar output options). Test selections (`-k`, `-m`, node ids,
`--deselect`, `--ignore`, last-failed), plugin and configuration overrides are refused. Unset
`PYTEST_ADDOPTS` before recording evidence. The runner and collector override configuration
`addopts` and enable strict marker/configuration checks so hidden selections cannot shrink a suite.
Use pytest directly for a selected development test, then run the complete suite for evidence.
Early-stop runs still record every collected id; missing outcomes refuse the release.

The cloud suites (`where = "local"`) need credentials and run in a local session:

```bash
cp .env.acceptance.example .env.acceptance     # gitignored; fill in the Databricks and Snowflake values
make services-up                               # Mailpit, for the demo's alerts
make acceptance-cloud                          # or: make acceptance-cloud ENV_FILE=path/to/file
```

`acceptance-cloud` reads the file with etl-craft's parser, builds the wheel, and runs both
cloud suites concurrently. Each uses `-n 6 --dist loadgroup` by default, including when called
through `scripts/run_suite.py`. Required PR CI keeps its existing marker shards.
The suites cover vendor SQL on Databricks Delta and UniForm and Snowflake native and Iceberg.
Tables have unique names; fencing cases share an xdist group. Missing credentials fail.
Only the pytest controller writes evidence, merging worker collections and outcomes under the
original test IDs, including grouped tests.

Keep `-n` at or below warehouse query concurrency: Snowflake XS normally permits eight
concurrent queries (`MAX_CONCURRENCY_LEVEL`); a small Databricks SQL warehouse permits about ten.
In Snowflake Query History inspect `QUEUED_OVERLOAD_TIME` and `QUEUED_PROVISIONING_TIME`;
in Databricks Query History inspect waiting-for-compute and waiting-at-capacity durations.
For recent Databricks runs, the Query History API can be fresher than the system table;
`overloading_queue_start_timestamp` marks a wait at capacity.
Increasing workers while these grow is queueing, not faster execution. Measure wall time and
queueing before increasing the default. Do not change warehouse or account settings in tests.

## Chaos stability

The `chaos` release suite includes both Engine DB dialects. Run it with the local services up:

```bash
ETL_CRAFT_REQUIRE_SERVICES=1 python scripts/run_suite.py chaos
```

Release evidence records the complete suite once, using the same evidence rules as other suites.
The Release gate workflow separately requires twenty consecutive passes on SQLite and twenty on
PostgreSQL, after the evidence check passes. It runs on release branches or manual dispatch,
keeping repeated stress checks out of pull-request CI. Each iteration uploads its JUnit results;
any failure stops that dialect's job.

## Catalog load acceptance

The catalog timing benchmark is explicit manual/release validation, alongside repeated chaos
checks. Query-count and incremental-page correctness remain ordinary pull-request tests.
With local PostgreSQL running, execute:

```bash
ETL_CRAFT_REQUIRE_SERVICES=1 uv run pytest -q tests/acceptance/catalog_scale.py --junitxml=catalog-scale.xml
```

It seeds 300 pipelines × 10 tasks × 50 runs in isolated Engine DBs on SQLite and PostgreSQL.
Each cold and incremental collection plus site build must complete within 60 seconds; JUnit
properties record each duration. The incremental phase also checks that unchanged pages retain
their modification time. This measures generated metadata/history, without a warehouse query
or executing synthetic tasks. The Release gate workflow runs it after the evidence gate and
uploads its JUnit artifact; it adds no job to pull-request CI and does not replace suite evidence.

The same file holds the one-project size target: 5,000 pipelines and 50,000 SQL tasks with
thirty retained runs each and trigger-link history, on SQLite and PostgreSQL. It requires a cold
catalog build within 365 seconds, a warm rebuild within 335 seconds (the 0.9.0 measurement plus
25%) and a one-pipeline re-parse within 10 seconds. Its statement count must grow only by bind batches of 400 between a tenth of the size
and the full size. JUnit properties record each count and the durations of re-parse, lineage,
validate, config export and deploy. It takes about half an hour per Engine DB and writes a large
catalog site. Locally, give it a temporary directory on disk, since `/tmp` is often memory-backed:

```bash
ETL_CRAFT_REQUIRE_SERVICES=1 uv run pytest -q tests/acceptance/catalog_scale.py -k size_target \
    --basetemp="$HOME/.cache/etl-craft-gate" --junitxml=catalog-size-target.xml
```

## Controller load, backup and upgrade acceptance

S6.G's [manual benchmark](../benchmarks/README.md) generates 100 projects × 100 pipelines ×
10 ordinary tasks and drives the existing controller and agents. Its reference cluster is a
4-vCPU/12-GiB controller, ten 2-vCPU/8-GiB agents and 4-vCPU/16-GiB PostgreSQL in the same zone.
Budgets and report evaluation live in `benchmarks/budgets.py`; the runner scrapes admission,
queue and tick metrics and reads CPU, live sessions and resident memory from explicit probes.
Use an isolated deployment and the tested candidate wheel. No benchmark is discovered by PR CI.

Owner decision, 2026-10-26: the 24-hour reference run and other long-running validation wait
until the S8 Support Insights demo completes without failures. This item delivers the harness
and restore regression. A two-project, few-minute smoke report proves only the harness and
belongs in the PR description. Do not commit workstation reports to `release/benchmarks/`.
After S8, qualifying release results go in `release/benchmarks/<version>.md`, with allocation,
commit/wheel identity, at least 200 active runs, duration and every measured budget. A nonzero
runner exit or an unqualified deployment is not passing reference evidence.

The ordinary PostgreSQL suite runs the bounded dump/restore regression using client tools
inside the compose PostgreSQL container. It kills a real interrupted deployment, restores into
a new database, runs `doctor`/`reconcile` and verifies recovery without losing or repeating
committed work. It does not repeat a sustained benchmark in CI. See
[Operations](../docs/deploying/operations.md) for schema/role/store backups, managed snapshots,
restore order and the supported non-rolling upgrade procedure.

## Checking the gate

```bash
python scripts/release_gate.py                     # or: make release-gate
```

The gate prints one line per suite and ends with `releasable` or `not releasable`. It exits 0
only when every suite:

- has evidence for this version, recorded from a clean tree on an ancestor of HEAD;
- used exactly the marker expression in the suite manifest;
- recorded the complete, duplicate-free list of tests, matching a fresh collection on HEAD;
- has exactly one outcome per collected id and matching summary counts;
- ran at least one test, and every test passed (no failures, errors, skips or xfails);
- has only evidence, changelog or release-note changes on top of its commit;
- tested the same wheel as the other wheel suites, and the one passed with `--wheel`.

The release working tree must also be clean (evidence files are excluded). Collection executes
no tests and needs no running services, but needs the suite's dependencies. Collection errors,
empty collections, and timeouts refuse the release. No failure text is copied into evidence.

## Platform-specific tests

Tests common to Linux and macOS need no declaration. For tests that can run only on particular
platforms, list the complete node ids under that suite's `platform_only` table, keyed by
`sys.platform` (`linux`, `darwin`, or `win32`). For example:

```toml
[suites.unit.platform_only]
linux = ["tests/unit/test_platform.py::test_linux"]
darwin = ["tests/unit/test_platform.py::test_macos"]
```

A node may be listed for several platforms. The suite runner and collector deselect nodes
listed only for other platforms; unlisted tests always remain required. The gate compares the
common tests and the tests declared for the evidence's platform. It never infers exemptions
from skip reasons, paths, or the free-form platform description. Declared tests for the gate's
own platform must appear in the fresh collection; skips still refuse the release.

CI runs the gate on every `release/**` branch.

## Tagged deployment images

The Release gate workflow builds the base and UI images from the wheel on exact `v<version>`
release and release-candidate tags. Its image job runs the published Compose template and
applies the Kubernetes manifests to pinned k3d after server-side dry runs, with a disposable external PostgreSQL database.
The smoke checks headless probes, sign-in on both UI copies, and successful API-only work
on the Compose agent and both Kubernetes agents with distinct credentials.

The publishing job requires the evidence gate, catalog scale, chaos, compatibility and
image smoke jobs to succeed. It loads the tested images and pushes only the exact version
and its `-ui` tag to GHCR. Branch and PR runs do not push images. PyPI publishing and
announcements are separate.

The first successful gated push creates the GHCR package. GitHub initially makes it private.
In the organization package settings, set visibility to Public and verify anonymous pulls
of both exact-version tags before announcing them.

The release build enforces uncompressed image limits of 280 MB for core and 295 MB
for UI. The current measured images are 262.4 MB and 278.0 MB. These limits include
about five percent headroom, rounded up to the next 5 MB.

## Support Insights evidence

The package gate reads `release/example.toml` locally; it never checks out, installs or
runs the external demo. `repository` identifies the public repository, `commit` pins one
lowercase 40-hex demo commit, and `checks` and `scenarios` list the exact S8.F and S8.H
IDs. Both lists must be nonempty and duplicate-free to release, including 0.9.0 candidates.
They are initially empty: S8.F and S8.H add each ID alongside its producing check.

S8.E's manual/pre-release workflow produces the JSON manifest. The release PR copies it to
`release/evidence/<version>/example-support-insights.json`; feature PRs use fixtures only.
The manifest is a JSON object with these fields:

- `demo_commit`: the pinned lowercase 40-hex commit.
- `wheel_sha256`: the candidate wheel's lowercase SHA-256.
- `started_at`, `ended_at`: ISO 8601 UTC timestamps, with `Z` or `+00:00`.
- `checks`, `scenarios`: arrays of objects, each containing `id`, `outcome`, `counts`,
  and `evidence`. Each expected ID appears exactly once, with no extra IDs.
  `outcome` must be `passed`; failed, skipped or unknown outcomes refuse release.
  `counts` is a nonempty object of named, nonnegative integer measurements (for example,
  rows reconciled). `evidence` is a nonempty array of absolute HTTPS links to uploaded
  logs, reconciliation results, screenshots or catalog artifacts.

Pass the actual release wheel to the gate:

```bash
python scripts/release_gate.py --wheel /path/to/etl_craft-<version>-py3-none-any.whl
```

The wheel's filesystem modification time is its build time for this contract. Preserve it
when transferring the candidate (for example, archive it with its mtime before uploading).
A download's new mtime is not a build timestamp. The gate requires wheel mtime <= manifest
start <= manifest end <= current UTC time. Missing wheel, malformed data, missing evidence,
empty inventories, identity mismatches and incomplete results all refuse release. Rebuilds
require a new demo run against the new candidate. The gate validates links, not their remote
contents; release reviewers must retain and review those artifacts.
