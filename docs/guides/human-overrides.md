# Protecting human SCD edits

An authenticated human admin can correct or insert values in an existing SCD1 or SCD2
merge target through the shared service or HTTP API. The first successful edit enables
protection for that target. Ordinary tables keep their existing behavior and may omit actor
columns. Protected SCD targets require their full audit columns, including `EC_CREATED_BY` and
`EC_UPDATED_BY`. `UPLOAD_ID` is read-only file provenance, retained by manual edits; it is not
a business-value lock or an editable value.

## Writers and locks

- A human insert protects the whole business row. A human update protects each changed
  business value; `row_lock: true` also protects the whole row.
- A permitted human can edit a locked value. Its protection remains until an explicit unlock.
- ETL and authenticated service-account integrations create no human locks. They preserve
  existing locks, even when the pipeline was started by a person.
- Row locks prevent ETL updates and SCD2 closure. A source row they keep out is saved in
  [`<target>__rejects`](stewardship.md#finding-the-source-rows-a-lock-kept-out) with the reason. Any active value or row lock prevents both
  hard and soft deletion. Locks follow the ordered, typed `MERGE_KEY`, across versions.
- Column locks preserve the effective value while other columns change. Hashing and normal
  insert/update counts use the effective values. Input that differs only in a protected value
  creates no new SCD2 version. `PROTECTED_ROWS` and `PROTECTED_VALUES` in the task log report
  prevented changes separately from normal unchanged rows; `PROTECTED_VALUES` counts business
  values only, never `UPLOAD_ID`.

SCD1 keeps the original creation attribution, and so does every upload: a write that changes,
closes or deletes a row updates `EC_UPDATED_BY` and never `EC_CREATED_BY`. A deliberate SCD2 change closes the previous
version and creates a new attributed version, including edits outside `MERGE_COMPARE_COLUMNS`.
A deliberate edit has no execution run: its affected audit run/task IDs are NULL, and its
warehouse evidence records a unique request ID instead. ETL writes retain their execution IDs.

## HTTP requests

Sign in through the server's [password or SSO flow](../deploying/security.md) and use its
access token as `$ACCESS_TOKEN`. Set `$PROJECT` to the project code and substitute an
existing pipeline, merge task, key and column:

```bash
curl --fail-with-body "$SERVER/api/v1/projects/$PROJECT/values" \
  -H "Authorization: Bearer $ACCESS_TOKEN" -H 'Content-Type: application/json' \
  -d '{"pipeline_code":"SALES","task_code":"customers","key":{"customer_id":42},"values":{"name":"Correct name"},"reason":"Verified with customer"}'

curl --fail-with-body "$SERVER/api/v1/projects/$PROJECT/values/provenance" \
  -H "Authorization: Bearer $ACCESS_TOKEN" -H 'Content-Type: application/json' \
  -d '{"pipeline_code":"SALES","task_code":"customers","key":{"customer_id":42}}'

curl --fail-with-body "$SERVER/api/v1/projects/$PROJECT/values/unlock" \
  -H "Authorization: Bearer $ACCESS_TOKEN" -H 'Content-Type: application/json' \
  -d '{"pipeline_code":"SALES","task_code":"customers","key":{"customer_id":42},"columns":["name"],"reason":"Return ownership to the feed"}'
```

These edit and unlock endpoints require admin. Provenance reads require viewer. Service accounts with admin
may use the write endpoint for automated integrations, with their own identity and no automatic
locks; only USER admins may request a row lock or unlock through these endpoints. A permitted
USER steward can also release row and value locks through an upload with `LOCK_LEVEL=NONE`;
[stewardship permissions](stewardship.md) govern those files.

Supply exactly the non-NULL key columns. Key and engine-managed columns cannot be edited.
An insert supplies every business column; an update retains omitted columns. Values are bound
parameters cast to the warehouse's declared types; use ISO strings for dates and timestamps.
Explicit NULL is a value, including when the ETL task uses `PRESERVE_TARGET`. An empty unlock
`columns` list releases every active lock for the key; `"*"` selects just its row lock. Unlock
changes no business data: the next merge may apply source values.

The response schema is `etl-craft/scd-values/1`, containing the target, protection-enabled
state, request ID, current per-column records and at most 100 recent events for the key.
`writer`/`writer_kind` describe the value's writer; `actor` describes the event's requester,
including an unlock. Pre-existing values have an explicitly unknown writer (`null`); actor
strings on the business table are never interpreted as proof. An untracked target returns
`enabled: false`. Evidence remains readable by key after deletion. Upload history includes the
verified `upload_id` and a derived `reason`, including `upload <id>: LOCK_LEVEL=NONE` for releases.

## Python service

Use an `OperationContext` holding the authenticated account and current role, as for other
[service operations](service-operations.md):

```python
from etl_craft.services.operations.values import (
    ValueEdit,
    ValueUnlock,
    provenance,
    unlock_values,
    write_values,
)

result = write_values(
    ctx,
    "SALES",
    "customers",
    ValueEdit(
        key={"customer_id": 42},
        values={"name": "Correct name"},
        reason="Verified with customer",
    ),
)
locks = provenance(ctx, "SALES", "customers", {"customer_id": 42})
unlock_values(
    ctx,
    "SALES",
    "customers",
    ValueUnlock(
        key={"customer_id": 42},
        reason="Return ownership to the feed",
        columns=("name",),
    ),
)
```

## Atomicity, outside writers and recovery

Protection lives in each target row: `EC_PROTECTION` is canonical versioned JSON containing
per-cell writers and locks, `EC_ROW_FINGERPRINT` hashes the typed business values and that
metadata, and `EC_PROTECTION_REQUEST_ID` identifies the committing mutation. An SCD1 or SCD2
write changes business values and protection in one target MERGE on PostgreSQL, DuckDB,
Trino/Iceberg, DuckDB/Iceberg, Snowflake and Databricks. PostgreSQL before 15 uses its
same-transaction update/insert fallback. No warehouse side table is authoritative.

Edits, uploads, unlocks, rehash and ETL hold the same Engine DB target lock through commit.
Before the MERGE, `AUD_PROTECTION_EVENTS` records PENDING hash-only intent; after commit it
appends COMMITTED. There are no business values in these events. Each upload file commits its
own mutation before the next file, preserving per-cell attribution for mixed uploaders.
An unchanged cell keeps its actual writer; unlocking changes lock ownership without
inventing a new value writer. Rehash preserves locks and publishes its hash version only
after commit.

Recovery runs before a target mutation, on a provenance read and at controller start. A
request stamp present on a target row proves COMMITTED; no stamp means ABANDONED. For
HARD_DELETE and ERASURE, every affected key must be absent to prove COMMITTED. A live creating
attempt cannot be recovered by another attempt. An expired lease must first be reconciled
LOST. Recovery keeps the creating attempt and request id and records the recovering attempt
and actor separately; repeating it changes nothing.

Pending requests retain their creating attempt's history until recovery resolves them.
After finalization, ordinary run-history retention can remove attempts; the permanent
hash-only event log keeps their original creator/recoverer identifiers.

Agents recover through the fenced internal report protocol, without Engine DB credentials.
Controller startup recovers projects whose warehouse it can open. If it cannot open a
project's warehouse it logs that project once and defers recovery to the next mutation;
it does not fail startup or permit a write without recovery.

Warehouse permissions are the trust boundary. Before a protected operation, fingerprints
detect changed business values or protection metadata, including closed SCD2 history.
Doctor separately reports logged locked-key hashes missing from the target after an outside
deletion, naming the target and remedy. This membership check does not gate writes.
Restrict warehouse write credentials to authenticated integrations; these checks cannot
prevent a warehouse administrator bypassing permissions.

Back up the Engine DB audit log together with the target. Restore a consistent backup after detected outside writes. Merge keys, comparison columns and
business shape must match the stored contract. Replacement, append and drop remain refused
for protected targets. Unlocking releases values, not the protection contract.

Fingerprint validation scans all physical versions of an enabled table; account for this
cost when choosing protected targets.


Adopt an existing table with [`etl-craft adopt-target`](sql-tasks.md#adopting-an-existing-table),
which also rehashes it and initializes fingerprints, before enabling protection.

Protection requires a canonical scalar hash for every business column, including columns
outside `MERGE_COMPARE_COLUMNS`. Ordinary unprotected merges can retain nested columns;
their whole-row fingerprint stays NULL when a business type cannot be hashed. The first edit,
lock or upload is refused before writing that target, naming its column and type: cast the
value to a scalar type in the SELECT. No locked column is omitted from the fingerprint.
`validate` and pipeline re-parse report the same problem earlier for declared columns of
stewardable merge targets.

Stewards can also release an existing row lock and all value locks through a USER upload row
with `LOCK_LEVEL=NONE`. Its uploaded values still belong to that uploader.
TRUE, NULL or an absent column locks as usual; service-account uploads never release locks.
See [stewardship](stewardship.md) for file validation and landing requirements.

## Private audit identities and deletion

Configure `Privacy.Hmac_secret` with the name of a project secret variable before activating
protection or using erasure. Rehash and deletion operations that append protection events
also require it. The host converts typed warehouse fingerprints to HMAC-SHA-256
under separate key/value domains before recording events. Keys also bind the target, and
values bind the target and column, preventing matching against unrelated live values.
Agents never receive the secret.
The immutable project key check refuses rotation: restore the original secret if it differs
from the one the history uses.

Ordinary hard deletion respects human locks; unlock the key before deleting it. Personal-data
erasure overrides locks so corrected identifiers are removed too. Provenance retains the
erasure event, without a stale row lock, and doctor accounts for authenticated deletion.
See [erasure](erasure.md#human-locks-and-physical-retention) for Iceberg/Delta time-travel
retention and the S7.AL.6 follow-up; no snapshot is implicitly expired.

Pending deletion recovery scans only rows with non-NULL protection state, once per key shape,
using bounded warehouse cursor batches.
The fenced host matches transient candidate fingerprints against that request alone and
returns event identities, never hashes. A complete scan with no match commits the intent;
all keys present abandons it. A mixed result refuses recovery with the request and count;
an interrupted scan appends no outcome and the next recovery starts again. This work runs
only for pending HARD_DELETE/ERASURE intents and adds no ordinary merge round trips.
