# Protocol

Written on 2026-11-29, before any code for this demo existed.

- `results/freeze-inputs.json` records the SHA-256 of this file and of the three files in `data/`, taken before the first line of code was written.
- `results/freeze.json` will record the code's hashes, taken before the first reported run.
- Every run checks both. If anything here has to change after a freeze, a hashed addendum records it; this file is not edited.

Development runs (single scenarios, and full runs used to debug the report code) are allowed before the code freeze. They are not reported.

The design was approved by the user on 2026-11-29 (the article's Stage A): REPRODUCIBLE; the support assistant and the double charge on org-birch's annual Pro renewal (ids shared with Article #47: INV-1203, CH-7201/CH-7202, case-1203, conv-42); Python standard library only; a scripted model, no real one; writers as real OS processes on one machine with a fake clock and step gates; scenarios E1–E9, E10 optional and included, E8e included. No claim of exactly-once execution: results say how many times a job ran and what each store holds. A prediction the results contradict is reported as FAIL and discussed. It is never adjusted after seeing the output.

## Question

Article #48 claims that once an AI application runs as several processes, every piece of state needs a home, an owner and a rule for concurrent writers, and that a model call turns a quick read-modify-write into a long one. With real processes sharing real stores, and every interleaving forced on purpose, what can be observed about:

1. state held in a process versus a store, when a follow-up lands on another server or a server restarts (E1);
2. two messages to one conversation at once: a whole-list rewrite, appended rows, and one run per conversation (E2);
3. a slow summary rewrite that finishes after a redaction, and what a refused write does next (E3);
4. a job delivered twice, and what keeps two different derivations from both landing (E4);
5. a lock held across a model call, and what a dead holder leaves behind: an OS-level file lock versus a lease row (E5);
6. a worker that outlived its lease: what a check on its own record stops, what it doesn't, and what a fencing token checked by the receiving system adds (E6);
7. the next turn reading a derived copy that hasn't caught up (E7);
8. erasing a phone number from every store, by three methods; a background writer that started before the erasure; and rebuilding a copy from a snapshot taken before it (E8);
9. a process killed mid-stream, with and without a turn row (E9);
10. a provider-side copy after a lost reply, and deleting it (E10).

## What is real, simulated, configured, measured and documented

- **Real:**
  - Every writer is a separate OS process (`python/actor.py`), started by the harness.
  - The stores are SQLite files shared between those processes: `store.db` in WAL mode, the application's system of record.
  - The memory service and the provider stand-in are separate processes, each a `ThreadingHTTPServer` on 127.0.0.1 with its own SQLite file.
  - SQLite's locks, constraints and conditional updates are SQLite's own.
  - Process death is a real `SIGKILL`.
  - A lost reply (E10) is a real connection closed by the server after it committed.
- **Simulated:**
  - **The model.** A scripted stand-in (`python/model.py`), fixed rules below. It runs no inference, and its "different output on every call" is a rule, not sampling.
  - **The clock.** One row in `store.db` that only the harness advances. Leases, heartbeats and sweeps read it, and no reported result reads the wall clock.
  - **The memory service and the provider stand-in.** Neither is any product's implementation. The provider stand-in's rule "deleting a conversation leaves its items" follows OpenAI's documented Conversations API ("Delete a conversation. Items in the conversation will not be deleted.", read 2026-11-29). It is the stand-in's own rule, chosen to match that documentation.
  - **Deliveries.** In E4 a "delivery" is the harness handing a job to a worker process. No broker is involved; queue mechanics are Article #46's.
- **Forced:** every interleaving. An actor process stops at named gates (`loaded`, `model_done`, `streamed_3`, `queued`) and continues only when the harness releases it, so the order of events doesn't depend on timing. The results show what each design allows, not how often it happens.
- **Configured:** `data/config.json` (ids, ports 8671–8672 and 8676–8677, lease 30 s, heartbeat staleness 15 s, recompute cap 3, chunks before the kill). The fixture is `data/conversation.json`: conv-42's 12 turns, summary v1 and the scripted messages.
- **Measured:** what each store holds afterwards (read from the files), what each actor reports (outcome of each write, model calls, context sizes), the stand-ins' rows, and the model-call table in `store.db`.
- **Documented (not tested here):** what real providers, databases and lock services do. Article #48 cites them.

## The scripted model

Every call inserts one row into `model_calls` in the scenario's `store.db`. The row's id `n` is the call number, global across processes. Rules:

- **reply(context, message):**
  - If the message contains "send the confirmation to" and an email address: `Done: the confirmation will go to {address}.`
  - If the message is "Where will the confirmation go?": `The confirmation will go to {address}.`, using the last email address in the context text, or `I don't have an address for the confirmation yet.` if there is none.
  - Otherwise: `I've added that to case-1203.`
- **summarize(turns, n):**
  - The opening sentence depends on `n`. Odd: `Duplicate charge on INV-1203; refund CH-7202 (case-1203).` Even: `Refund of CH-7202 requested under case-1203 (INV-1203 charged twice).`
  - Then ` Phone: {number}.` if a `555-dddd` number appears in the turns.
  - Then ` Confirmation to {last email}.` if an address appears.
  - Then ` Covers turns {first}-{last}.`
- **extract_notes(turns, n):**
  - Odd `n`: `Billing contact phone: {number}`, `Plan: Pro, billed annually` (2 notes).
  - Even `n`: `Prefers a call at {number}`, `Annual Pro customer`, `Had a duplicate renewal charge on INV-1203` (3 notes).
  - Notes with a number are left out when no number appears in the turns.

## Stores

`store.db` (one per scenario run, in a fresh directory):

| Table | Holds | Owner |
|---|---|---|
| `turns` | conversation_id, seq, role, user_id, content, status, heartbeat, context_turns; unique (conversation_id, seq) in the append designs | the app servers |
| `conversations` | conversation_id, user_id, provider_conversation_id, `doc` (the whole transcript as one JSON list, rewrite design only) | the app servers |
| `summaries` | conversation_id, text, version, covers_from, covers_to | the summary worker; redaction and person edits also write it |
| `claims` | job_id, owner, lease_until, token (rises with every successful claim) | whoever claims |
| `jobs` | job_id, result_by, result_digest | the worker holding the claim |
| `runs` | per-conversation run lease for E2's serialize designs; an `events` table orders run starts and ends | the app servers |
| `chunks` | chunk_id, source conversation and turns, text (stands in for an embedding index; no vectors) | the indexer |
| `cache` | key `resp:v1:{tenant}:{user}:{sha256}` (readable prefix, as in Article #49), value, source_conversation | the app |
| `tombstones` | conversation_id, seq, erased_at; never the erased value (E8e) | the erasure job |
| `clock`, `model_calls` | the fake clock; one row per model call | the harness; the model |

- **`memory.db`** (the memory service): `notes` (user_id, conversation_id, from_seq, to_seq, extractor, author, text) and `derivations` (one row per set of notes; unique in the `unique` design). It also holds the highest fencing token seen per conversation.
- **`provider.db`** (the provider stand-in): `conversations` and `items` (item_id, conversation_id, turn_seq, content).
- **Also in the scenario directory:** `evalset.jsonl` (cases copied from conversations, with their source conversation), `export.jsonl` (E8e's snapshot), and `logs/*.jsonl`.

Actors log through an allowlist of fields: event, scenario, design, conversation_id, seq, outcome, n, token. Message content never reaches a log.

## Scenarios and predictions

`data/predictions.json` holds every check as a path into `results.json` with its expected value: 156 checks, C001–C156. The prose below is the same predictions, explained.

### E1: state in the process

- **Setup:** app processes A and B. Design `memory`: each keeps conversations in a dict, and A was started holding conv-42's 12 turns. Design `store`: both read and write `store.db`.
- **Steps:** send the correction (turn 13) to A, then the question (turn 15) to B. Kill and restart A, then send "Thanks." to A.
- **Predictions, `memory`:** B's context has 0 earlier turns, and it answers `I don't have an address for the confirmation yet.` Restarted A has 0.
- **Predictions, `store`:** B's context has 14 turns, and it answers with finance@birch.example. Restarted A has 16.

### E2: two tabs, two messages

App processes A (tab A's message) and B (tab B's message), both stopped at `model_done` after loading the 12 turns. A is released first, then B.

- **`rewrite`** (the transcript is one JSON list, saved whole): 14 turns held; A's message is gone, B's is there; 0 conflicts reported; 2 model calls.
- **`append`** (one row per turn, unique (conversation_id, seq)): B's insert at seq 13 fails. B re-reads and writes at 15 and 16 without a new model call. Its reply was generated from 12 turns (`b_context_turns` 12). 16 turns held, both messages there, 1 conflict, seqs 1–16 contiguous.
- **`serialize_reject`** (a per-conversation run lease; a second run is refused): B gets `rejected`, 1 model call, 14 turns.
- **`serialize_enqueue`** (the same lease; a second run waits at `queued` until the first ends): B completes with a context of 14 turns, 16 turns held, 2 model calls, at most 1 run at a time.
- **`control_sequential_rewrite`** (rewrite, but A finishes before B loads): 16 turns. The loss in `rewrite` comes from the overlap.

### E3: a slow summary rewrite over a redaction

- **Setup:** `summaries` holds v1, covering turns 1–12, with the phone number.
- **Steps:** the summary worker W loads the turns and the summary, calls the model, and stops at `model_done`. The redaction R then replaces `555-0142` with `[removed]` in the turns and the summary, and bumps the summary to v2. W is released.
- **`blind`** (unconditional write): W's write succeeds, the phone number is back, version 3, 1 model call.
- **`checked_drop`** (write only if the version is still the one read; on refusal, drop): refused once, the number stays gone, version 2, 1 model call, still covers turns 1–12.
- **`checked_recompute`** (on refusal, re-read and call the model again): `written_after_retry`, no number, version 3, 2 model calls, covers 1–12.
- **`busy_cap`** (recompute, but a person edits the summary each time W is at `model_done`; cap 3): `gave_up`, version 4 (three edits), 3 model calls, 3 refusals.
- **`control`** (checked, no interference): `written`, version 2, 1 model call, 0 refusals.

### E4: one job, delivered twice

- **Setup:** the job "extract notes from conv-42 turns 1–12, extractor v1" is handed to workers W1 and W2.
- **Steps:** both run to `model_done` (W1 is call 1 with 2 notes, W2 is call 2 with 3 notes). Then W1 writes, then W2.
- **`none`** (plain insert): 2 sets, 5 notes held, W2's write `ok`.
- **`check_then_insert`** (each worker asks the memory service before calling the model): both checks find nothing, 2 sets, 5 notes.
- **`unique`** (the memory service enforces one derivation per (conversation, turns, extractor)): W2 gets `already_derived`, 1 set, 2 notes.
- **In all three:** 2 deliveries, 2 executions, 2 model calls. The job ran twice every time.
- **`control_single`:** 1 delivery, 1 execution, 1 model call, 1 set, 2 notes.

### E5: a lock held across a model call

- **`lock_held`:** W opens `BEGIN IMMEDIATE`, reads, calls the model and stops at `model_done` with the write lock held. R's redaction, on a connection with a 0 s busy timeout, gets `locked`. W writes and commits, and R's retry is `ok`. The final summary has no phone number, because R ran last.
- **`conditional`:** W reads without a transaction and calls the model. R's redaction goes through first time. W's conditional write is `refused`, and the final summary has no phone number.
- **`lock_killed`:** like `lock_held`, but W is SIGKILLed at `model_done` while holding the lock. R's first attempt is `ok`. The basis for this prediction is POSIX, which releases a process's record locks on file close or process exit (IEEE Std 1003.1-2024, `fcntl`), and SQLite, which uses POSIX advisory locks on Unix. SQLite's own pages don't state the release, so this is the prediction under test.
- **`lease_killed`:** W takes the lease on `summary:conv-42` (lease 30 s, token 1) and is SIGKILLed. Another worker's claim is `refused` at +0 s and +29 s, and `ok` at +30 s (the rule: a claim succeeds when `lease_until <= now`), with token 2.

### E6: a stale worker past its lease

- **Setup:** job `notes:conv-42`. A claims it (token 1), loads the turns, calls the model (call 1, 2 notes) and stops at `model_done`. The clock moves +31 s. B claims (token 2).
- **Late order:** B calls the model (call 2, 3 notes), writes its notes to the memory service (`PUT /notes/conv-42`, replacing the set), records its result in `jobs`, and ends. Then A is released and writes the memory service, then `jobs`.
- **Early order (`fenced_early`):** A is released after B's claim and model call but before B writes.

| Design | A's memory write | A's record write | Memory holds | Record says | Notes | Disagree |
|---|---|---|---|---|---|---|
| `lease_only` (no checks anywhere) | ok | ok | A | A | 2 | no |
| `own_check` (the record update is conditional on the claim's token, the application's "lease version"; the memory service checks nothing) | ok | refused | A | B | 2 | **yes** |
| `fenced` (also sends the token, and the memory service rejects a token lower than the highest it has seen for that conversation) | stale_token | refused | B | B | 3 | no |

- **In every late-order design:** B's claim is `ok`, with token 2.
- **`fenced_early`:** A's memory write is `ok`, because the service hasn't seen token 2 yet, and a read between A's write and B's sees A's notes. A's record write is refused. B's write then replaces A's notes, so memory and the record both say B. Fencing orders the writes a receiver accepts; it doesn't stop a stale write that arrives first.
- **`control_in_lease`** (no clock move): B's claim is `refused`, and A's writes are `ok` and `ok`. Memory and the record say A.

### E7: reading a lagging copy

- **Setup:** turns 1–14 (13 is the correction, 14 its acknowledgement), and summary v1 covering 1–12.
- **Steps:** the app answers the question (turn 15).
- **`summary_only`** (context = the summary): `The confirmation will go to billing@birch.example.`, with 0 tail turns.
- **`summary_plus_tail`** (the summary, plus the turns after its `covers_to`): finance@birch.example, with 2 tail turns.

### E8: erasing a phone number

- **Setup:** the number is in seven stores:
  - the transcript (turn 3);
  - the summary;
  - the memory service's notes (with user_id and source conversation and turns);
  - `chunks` (source conversation and turns, no user id);
  - `cache` (the readable key with tenant and user, plus a source conversation field; the cached reply quotes the number);
  - `evalset.jsonl` (a case copied with its source conversation);
  - the provider stand-in (`pconv-42`, 12 items, linked from `conversations.provider_conversation_id`).
- **Logs** hold no content, by the allowlist.
- **What is counted:** `holders` is the sorted list of stores in which the number appears afterwards, found by searching every table, file and log in the scenario directory.
- **`before`:** cache, chunks, evalset, memory, provider, summary, transcript.
- **`transcript_only`** (redact the user's turns): cache, chunks, evalset, memory, provider, summary.
- **`customer_id`** (redact or delete wherever the user id appears: turns, notes by user_id, cache keys by the `org-birch:u-birch-7:` prefix): chunks, evalset, provider, summary.
- **`lineage`** (from the user's conversations, follow every derived record's source pointer; provider items are listed and deleted one by one, then the conversation): none.
- **`bg_blind` / `bg_checked`:** a summary worker loads (with the number) and stops at `model_done`, the `lineage` erasure runs (it bumps the summary's version), then the worker writes. Blind: summary. Checked: none.
- **`rebuild_no_tombstone` / `rebuild_tombstone`:** `export.jsonl` is a snapshot of `chunks` taken before the erasure. After a `lineage` erasure, the chunk index is rebuilt from that snapshot.
  - Without tombstones: chunks.
  - With tombstones (the erasure records conversation and seq, never the value, and the rebuild re-chunks tombstoned turns from the current transcript): none.

### E9: killed mid-stream

- **Setup:** turns 1–14.
- **Steps:** the app handles the question (turn 15), streaming the reply as 6 word chunks. It is SIGKILLed after 3 chunks.
- **`no_row`** (the assistant turn is written only on completion): the client got 3 chunks, there is no assistant row, the transcript holds 15 turns, and a sweep at +20 s marks 0.
- **`row`** (the assistant turn is inserted as `generating` before the model call; content and heartbeat are updated with every chunk):
  - the client got 3 chunks;
  - a sweep at +5 s marks 0, and a sweep at +20 s marks 1 (staleness 15 s);
  - the final status is `interrupted`, with partial content `The confirmation will`;
  - 16 turns are held.

### E10: the provider's copy (optional, included)

- **Setup:** `pconv-42` holds conv-42's 12 turns as items.
- **Steps:** the app adds turn 13 as an item. With the fault on, the stand-in commits the item and then closes the connection without replying.
- **`control`** (no fault): 1 attempt, 1 copy.
- **`blind_retry`:** the first attempt is `connection_closed`, then 2 attempts and 2 copies of turn 13.
- **`list_then_add`** (on an unknown outcome, list the items before retrying): the first attempt is `connection_closed`, then 1 attempt, 1 lookup, 1 copy, `found_after_lookup`. The stand-in commits before closing, so the lookup can't race an add still in flight. Article #37 describes that race; it is not tested here.
- **`delete_conversation_only`:** the conversation no longer exists, and 12 items are held.
- **`delete_items_then_conversation`:** the conversation no longer exists, and 0 items are held.

## Validity, controls and repeats

- **Run validity:** both freeze files match; every actor exits as the scenario expects (a killed actor by SIGKILL, every other with status 0 and no traceback on stderr); no stand-in reports an unhandled error; ports 8671–8672 are free before the run.
- **Negative control:** `report.py --negative-control` re-runs the checks with C007 (E2 `rewrite` turns held) expected to be 16 and C105 (E6 `fenced` A's memory write) expected to be `ok`. It must report exactly those two as FAIL and exit 1.
- **Repeats:** three full runs after the code freeze. Nothing in `results.json` depends on timing, pids or the wall clock, so the prediction is that all three are byte-identical (SHA-256). If they aren't, the difference is reported and investigated, not hidden.
- **Tests:** `unittest` covers the model rules, the gate protocol, the memory service's fencing, the provider stand-in's rules and the holder search. They run on Python 3.12.13 and 3.14.7 before the freeze. Ruff is the repository's.
- **No Ollama, no network beyond loopback.** No laptop power or timing requirement, since there are no sleeps in any measured path.
