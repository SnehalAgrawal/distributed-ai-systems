# Protocol addendum 1

Written on 2026-11-29, after `results/freeze-inputs.json` (06:10:14 UTC) and still before any code existed. PROTOCOL.md and `data/predictions.json` are not edited. This addendum's hash is recorded in `results/freeze-inputs-addendum-1.json`. Its overrides are in `data/predictions-addendum-1.json`, which `report.py` applies on top of `data/predictions.json`.

## A1: the snapshot is a store too (E8e)

PROTOCOL.md defines `holders` as the stores in which the number appears, found by searching every table, file and log in the scenario directory. It also puts E8e's snapshot, `export.jsonl`, in that directory, taken before the erasure. Read together, the snapshot still holds the number after either rebuild, so the frozen predictions for C131 and C132 (E8e) contradict the protocol's own definition. I noticed this while planning the code, before writing any.

The snapshot is a real lesson, not an artefact: a backup or export taken before an erasure keeps the erased value until its own retention or erasure rule removes it. Tombstones stop a rebuild from bringing the value back into the live index. They don't clean the snapshot.

Corrected predictions:

- C131 `E8.rebuild_no_tombstone.holders`: `["chunks", "export"]`.
- C132 `E8.rebuild_tombstone.holders`: `["export"]`.

No other scenario creates `export.jsonl`, so no other prediction changes.

## A2: what "appears in a table" means

`holders` is a logical search: the SQL contents of every table in every SQLite file, every line of every text file, and every log. A row that was updated or deleted can still leave its old bytes in SQLite's free pages or its `-wal` file until they are overwritten, unless `secure_delete` is on, which it isn't here.

Each E8 result therefore gets one extra, unpredicted field, `raw_bytes_in`: the sorted list of database files (`store.db`, `store.db-wal`, `memory.db`, `memory.db-wal`, `provider.db`, `provider.db-wal`) whose raw bytes contain the number.

- It is not a check, and it is reported as an observation.
- It is read after every actor and service has exited, without opening the files through SQLite, so a checkpoint can't change it.

## Unchanged

Everything else in PROTOCOL.md: 156 checks, of which C131 and C132 now carry the values above; the negative control (C007, C105); the repeats.
