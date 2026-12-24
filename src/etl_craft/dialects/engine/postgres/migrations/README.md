# Engine DB migrations

`etl-craft migrate` applies the files in this directory to an existing Engine DB, as the
`ENGINE` stream, before a deployment's own `PROJECT` stream. The baseline, `baseline-0.9.0`, is
the 0.9.0 schema: `../schema.sql` holds every change up to 0.9.0, so this directory starts
empty. Every later change is a new file here, and `../schema.sql` is the baseline plus every
file here, so a new Engine DB equals an upgraded one. `init-db` applies it, records the baseline
with the SHA-256 of that `schema.sql`, and records every file here as applied.

An Engine DB created by a 0.9.0 alpha is refused before anything runs: recreate it with
`init-db` on the new version. Until 0.9.0 is tagged, change `../schema.sql` in place and record
`tests/fixtures/schemas/0.9.0` again instead of adding a file here.

- The first file after 0.9.0 is `0001_<description>.sql`.
- One file per change, `NNNN_short_description.sql`, applied in filename order.
- Every change is made in `../schema.sql` as well, so a new install and a migrated one end up
  the same.
- A file is never edited once released: `migrate` records its SHA-256 and refuses one that
  changed.
