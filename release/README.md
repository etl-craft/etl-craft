# Release workflow and cloud evidence

Pull-request CI runs every local suite (unit, Engine DB, warehouse, browser, chaos, package,
docs, installed-wheel demos, and Python/OS compatibility) on every commit that reaches `main`.
The release workflow does not repeat pull-request CI; it checks only what CI cannot run.

- **Alphas (`0.9.0aN`):** need neither cloud evidence nor the Support Insights example manifest.
  Engine DBs created by an alpha are refused; each alpha needs a new Engine DB (`init-db`).
- **Release candidates (`X.Y.ZrcN`) and final releases (`X.Y.Z`):** require passing evidence for
  both cloud suites in [required-suites.toml](required-suites.toml) (`cloud-databricks` and
  `cloud-snowflake`) and the Support Insights example manifest configured in
  [example.toml](example.toml) (S8.G), checked by `make release-gate`.

Run `make regressions` before cutting a release: every stabilization defect must have a named,
collected test in `regressions.toml`.

## Starting a release

0. **Prepare the release commit on `main`.** Start the local services, then run:

   ```bash
   make services-up
   make release-prepare VERSION=0.9.0a1
   ```

   This moves the entries under `## [Unreleased]` in `CHANGELOG.md` into
   `## [0.9.0a1] - <today>`, updates `[project].version` in `pyproject.toml`, and refreshes
   `uv.lock`. It also records the version's Engine DB fixture in
   `tests/fixtures/schemas/<release>/` (a pre-release such as `0.9.0a14` or `0.9.0rc1` shares
   the folder of the release it precedes, `0.9.0`, and finds it already recorded): the packaged `schema.sql` of each dialect and the
   `SCHEMA_MIGRATIONS` rows `init-db` stores in a fresh SQLite file and a fresh PostgreSQL
   database. The release gate refuses a release branch whose fixture is missing or differs from
   the packaged schema. Commit and merge that change to `main` (through a pull request so CI runs on it)
   before cutting the release branch.

1. Cut a branch named `release/<version>` (for example `release/0.9.0a1`) from that commit on
   `main` and push it. Pushing to any other branch does not start a release.

The Release workflow (`.github/workflows/release.yml`):

1. verifies the `release/<version>` branch name matches `pyproject.toml` (`X.Y.Z`, `X.Y.ZaN`,
   or `X.Y.ZrcN`), that `HEAD` is an ancestor of `origin/main`, and that `CHANGELOG.md` has a
   non-empty section for `<version>`;
2. for `rc` and final versions, runs `make release-gate` over the two cloud suites' evidence and the
   Support Insights example manifest;
3. builds one wheel and one sdist, builds both images (`ghcr.io/etl-craft/etl-craft:<version>`
   and `<version>-ui`) from that wheel, enforces the image size caps (280 MB base, 295 MB UI),
   and runs `scripts/deployment/smoke.sh --k3d` against those images;
4. waits in the `pypi` GitHub environment for the owner's approval;
5. publishes the wheel and sdist to PyPI via trusted publishing (no stored token), then pushes
   only the exact version tags (`<version>` and `<version>-ui`, never `latest`) to GHCR;
6. tags `v<version>`, creates the GitHub release (marked pre-release for `aN` and `rcN`) with
   the `CHANGELOG.md` section, and deploys the versioned documentation site.

GitHub release notes over 120,000 characters link to the tagged CHANGELOG section and PyPI.
Rerunning the GitHub release job accepts an existing tag on the release commit and leaves an
existing release intact. A tag on another commit fails with both commit IDs.

The first successful push to GHCR creates the package as private. Set its visibility to Public
in the organization package settings and verify anonymous pulls of both exact-version tags.

## Recording cloud evidence (`rc` and final versions)

The two cloud suites (`cloud-databricks` and `cloud-snowflake`, `where = "local"`) need
credentials and run in a local session:

```bash
cp .env.acceptance.example .env.acceptance     # gitignored; fill in Databricks and Snowflake values
make services-up                               # Mailpit, for the demo's alerts
make acceptance-cloud                          # or: make acceptance-cloud ENV_FILE=path/to/file
```

`acceptance-cloud` reads the file with etl-craft's parser, builds the wheel, and runs both
cloud suites concurrently with `-n 6 --dist loadgroup`. You can also record one suite directly:

```bash
python scripts/run_suite.py cloud-snowflake --wheel dist/etl_craft-<version>-py3-none-any.whl
```

Each run writes `release/evidence/<version>/<suite>.json` (schema 2): the commit, whether the
working tree was clean, the exact marker expression, the full list of collected test ids, the
recording platform, the wheel's SHA-256, and each test's outcome. Run suites from a clean,
committed tree with `PYTEST_ADDOPTS` unset.

Keep `-n` at or below warehouse query concurrency: Snowflake XS normally permits eight
concurrent queries (`MAX_CONCURRENCY_LEVEL`); a small Databricks SQL warehouse permits about
ten. Inspect query history for queueing before increasing workers.

## Running the gate

```bash
python scripts/release_gate.py                     # or: make release-gate
```

For an alpha version (`X.Y.ZaN`), the gate succeeds without cloud evidence or the Support
Insights example manifest. For an `rc` or final version, every suite in `required-suites.toml`
must have a schema-2 evidence file under `release/evidence/<version>/` recorded from a clean
ancestor commit (with only evidence, changelog, or release-note changes since), matching the
current suite collection with all tests passing, and matching the same wheel SHA-256 across both
cloud suites, alongside the Support Insights example manifest (below).

## Manual catalog scale benchmark

The 5,000-pipeline catalog budget is run by hand before `0.9.0` and when catalog loading
changes, with local PostgreSQL running:

```bash
make services-up
make catalog-scale
```

## Support Insights evidence

`release/example.toml` pins the Support Insights demo repository, commit, and expected S8.F/S8.H
inventories. `scripts/release_gate.py` requires
`release/evidence/<version>/example-support-insights.json` by default for `rc` and final
versions (alphas skip it). Pass `--wheel /path/to/etl_craft-<version>-py3-none-any.whl` to
validate the manifest against that pin and the wheel's SHA-256 and build time.
