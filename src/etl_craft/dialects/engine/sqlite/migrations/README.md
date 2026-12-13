# Engine DB migrations

`etl-craft migrate` applies the files in this directory to an existing Engine DB, as the
`ENGINE` stream, before a deployment's own `PROJECT` stream. The baseline, `baseline-0.9.0`, is
the v0.9.0a1 schema; every later change is a new file here. `../schema.sql` is the baseline plus
every file here, so a new Engine DB equals an upgraded one. `init-db` applies it, records the
baseline with the SHA-256 of that `schema.sql`, and records every file here as applied.

0.9.0a1 to 0.9.0a4 recorded only the baseline label. `migrate` recognises which of them created
a database from its catalog, records the files that schema already contains, and applies the
rest; a database that matches none of them is refused unchanged.

- One file per change, `NNNN_short_description.sql`, applied in filename order.
- Every change is made in `../schema.sql` as well, so a new install and a migrated one end up
  the same.
- A file is never edited once released: `migrate` records its SHA-256 and refuses one that
  changed.
