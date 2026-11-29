# 06 · State management in distributed AI systems

The companion demo for [State Management in Distributed AI Systems](https://snehalagrawal.com/articles/state-management-in-distributed-ai-systems/) (Article #48).

It takes one support conversation, conv-42: org-birch was charged twice for its annual Pro renewal (INV-1203, charges CH-7201 and CH-7202, case-1203). The demo then lets several processes write that conversation's state at the same time, in orders forced on purpose.

- Every writer is a real OS process.
- The stores are SQLite files those processes share.
- The memory service and a provider-side conversation store run as separate processes on loopback HTTP.
- The model is a scripted stand-in.
- A fake clock decides when leases expire and when heartbeats go stale.

Each scenario compares a design that breaks with one that holds. Every prediction was written in [PROTOCOL.md](PROTOCOL.md) before any code existed.

It needs only Python 3.10+ (standard library) and runs in about six seconds. No model, no API keys, no network beyond 127.0.0.1.

## What it shows

Results from the three reported runs of v3, after two rounds of delegated review (D3, D4): 203/203 checks in each, with identical values for every check. v1 (156 checks) and v2 (184) are kept in [results/v1/](results/v1/) and [results/v2/](results/v2/).

| | Scenario | Design that breaks | Design that holds |
|---|---|---|---|
| E1 | A follow-up lands on another server | Conversation in process memory: server B sees 0 earlier turns and has no address for the confirmation. After a restart, A sees 0 | Conversation in a store: B sees 14 turns and answers with the corrected address; restarted A sees 16 |
| E2 | Two tabs, two messages, one conversation | Whole-transcript rewrite: 14 turns held, tab A's message gone, no error anywhere | Appended rows with a unique (conversation, seq): 1 conflict detected, 16 turns, seqs 1–16; but B's reply was written from 12 turns. One run per conversation: the second message is rejected (1 model call) or waits (context 14, at most 1 run at a time). **v2:** when the two messages depend on each other, re-filing B's reply after the conflict stores the old address right after the correction; regenerating it (a 3rd model call) gives the new one. **v3:** the regenerated reply is written at the position it was made for, so a correction that lands during the regenerated call conflicts again and the next regeneration names the new address (5 calls); a writer that keeps losing gives up at its cap of 3 calls and stores nothing. A run lease that expires under a slow run lets 2 runs overlap; the unique seq is the backstop |
| E3 | A summary rewrite finishes after a redaction | Blind write: the phone number is back in the summary | Version check: the stale write is refused. Then drop (1 model call), recompute (2 calls), or on a busy summary give up after the cap (3 calls, 3 refusals) |
| E4 | One extraction job delivered twice | Plain insert, or check before the model call: the job ran twice, 2 sets of notes held (5 notes) | A unique derivation enforced by the memory service: the job still ran twice, 1 set held (2 notes), the second write `already_derived` |
| E5 | A lock held across a model call | `BEGIN IMMEDIATE` held during the call: the redaction gets `database is locked` | Read, call, conditional write: the redaction goes through, the stale write is refused. A holder killed while holding SQLite's lock released it at once; a dead holder's lease blocked others until it expired (+29 s refused, +30 s ok, token 2) |
| E6 | A worker outlives its lease | Lease only: A's stale notes replace B's everywhere. A check on its own record (the "lease version"): the record refuses A, but the memory service accepts A's notes, so the two disagree | A fencing token checked by the memory service: A gets `stale_token`, and memory and record both say B. If A's write arrives before B's, it is accepted and visible until B's write replaces it. **v2:** if B dies before its first write, the memory service never sees token 2, accepts A's stale notes, and memory and record disagree |
| E7 | The next turn reads a lagging summary | Summary only: the confirmation goes to the old address | Summary plus the turns after its `covers_to` stamp: the new address |
| E8 | Erase a phone number held in 7 stores | Transcript only: 6 stores still hold it. By customer id: 4 (summary, chunks, eval set, provider copy). A summary writer that started before the erasure and wrote blind: the summary holds it again. Rebuilding the chunk index from an earlier export: chunks hold it again | By lineage (every derived record points to its source): 0 stores. A checked background writer: 0. A rebuild with tombstones: chunks stay clean. The export itself still holds the number (addendum 1). **v2:** with the assistant repeating the number, customer id leaves 5 (the transcript too) and lineage 0; lineage after an earlier transcript-only erasure: 0. What else went: lineage deleted the cached reply, the conversation's 2 memory notes and all 12 provider items; customer id deleted the notes and the cached reply, and left the provider items. **v3:** lineage starts from conversations the customer owns or wrote in (one owned by an agent: 0 left), and writes one tombstone per erased conversation, so a rebuild after an earlier narrow erasure stays clean (the export still holds it) |
| E9 | The app is killed after 3 of 6 streamed chunks | No turn row: the customer saw 3 chunks; the transcript has no trace of the reply | A `generating` row with a heartbeat: a sweep at +5 s marks nothing, at +20 s marks it `interrupted`, with the partial text "The confirmation will" kept. **v2:** a live writer paused past the limit is swept too; its next conditional update fails, it stops and reports `superseded`. **v3:** swept after all 6 chunks were sent, the turn still ends `interrupted` with the full text: `interrupted` means "not confirmed complete", so compare what was delivered before retrying |
| E10 | The provider commits a turn but the reply is lost | Blind retry: 2 copies of the turn in the provider's conversation | List, then add: 1 copy. Deleting the provider's conversation leaves its 12 items (the stand-in follows OpenAI's documented rule), so deletion has to remove items first |

An observation that wasn't predicted: in E8, after a lineage erasure removed the number from every store's logical contents, the raw database files still contained it on Python 3.14.7 / SQLite 3.53.4, where `secure_delete` defaults to 0. On Python 3.12.13 / SQLite 3.51.0, where it defaults to 2 (FAST, which overwrites deleted content when that costs no extra I/O), they didn't. See [results/after-freeze-py314.txt](results/after-freeze-py314.txt).

## How to run

```bash
cd python
python3 run.py                  # all scenarios; writes runs/<UTC timestamp>/results.json and report.txt
python3 report.py ../runs/<timestamp>/results.json --negative-control   # must FAIL C007 and C105, exit 1
python3 -m unittest test_demo   # 17 tests
python3 freeze.py               # checks the inputs and code against the freeze files
```

`run.py` refuses to start if any frozen file changed or if ports 8671–8672 have a listener. The tests use 8676–8677.

## Setup that produced the reported numbers

- Python 3.12.13, SQLite 3.51.0 (the `sqlite3` module's library), macOS 26.7.3, Apple silicon.
- Inputs frozen at 2026-11-29T06:10:14Z (`results/freeze-inputs.json`). Addendum 1 frozen at 06:12:13Z (`results/freeze-inputs-addendum-1.json`). Addendum 2 frozen at 06:38:10Z (`results/freeze-inputs-addendum-2.json`).
- Addendum 3 frozen at 07:22:56Z (`results/freeze-inputs-addendum-3.json`).
- **v3 (reported):** code frozen at 07:24:57Z (`results/freeze.json`, 12 files).
  - Three runs, 20261129T072457Z, 20261129T072504Z and 20261129T072511Z: all 203/203.
  - The PASS/FAIL lines are identical in all three (`4f6880e4…`).
  - `results.json` is identical in runs 1 and 3 (`ea4751e0…`); run 2 differs only in D2's unpredicted field.
  - The copies are in [results/](results/): `report-run{1,2,3}.txt`, `results-run{1,2,3}.json`, `negative-control.txt` and `compare.txt`.
  - Negative control: 201/203, FAIL C007 and C105, exit 1.
- **v2 (kept):** code frozen at 06:48:14Z. Three runs, all 184/184, with byte-identical `results.json` (`e53e4c61…`). Everything is in [results/v2/](results/v2/), unchanged.
- **v1 (kept):** code frozen at 06:19:42Z. Three runs, all 156/156; run 3's `results.json` differed in one unpredicted field (D2). Everything is in [results/v1/](results/v1/), unchanged.
- Unit tests: 17, passing on Python 3.12.13 and 3.14.7. Each of the three added in v3 fails when its fix is reverted (mutation-checked). Ruff 0.17.6 check and format clean.
- After the v3 freeze, one run on Python 3.14.7 / SQLite 3.53.4 with the same code: 203/203. This is an observation, not a reported run.
- Expect the same shape on another machine. Every check depends only on the forced order, not on timing.

## What is real and what is simulated

- **Real:**
  - separate OS processes, SQLite's locks, unique constraints and conditional updates;
  - `SIGKILL`;
  - a connection the provider stand-in closes after committing.
- **Simulated:**
  - **The model.** It returns different notes and summaries on odd and even calls, by rule. That stands in for a sampled model; it isn't one.
  - **The clock**, advanced only by the harness.
  - **The memory service and the provider stand-in**, whose rules are their own. The provider's "deleting a conversation leaves its items" matches OpenAI's Conversations API documentation as read on 2026-11-29.
  - **Deliveries.** In E4 the harness hands the job to two workers; there is no broker. Queues are [04](../04-queues-and-workers-for-ai-workloads/)'s subject (Article #46).
- **Forced:** every interleaving, with gates the harness releases in a fixed order. The results show what each design allows, not how often it happens under real load.
- No number here describes a real database, lock service, model or provider at scale.

## Layout

```text
PROTOCOL.md, PROTOCOL-ADDENDUM-{1,2,3}.md   design, questions, predictions (each written before the code it covers)
data/        config.json, conversation.json (conv-42, its summary, scripted messages), predictions.json (+ addendum 1 overrides, addenda 2 and 3 additions)
python/      actor.py (one writer process; its ops are the designs), harness.py (gates, services, holder search),
             scenarios.py (E1–E10), store.py (schema), model.py (scripted model), memory_service.py,
             provider_standin.py, run.py, report.py, freeze.py, test_demo.py
results/     freeze files, v3 reported runs, negative control, compare.txt, after-freeze-py314.*; v1/ and v2/ hold earlier results unchanged
runs/        raw runs (not committed)
```

## Deviations

- **D0, before the code: addendum 1.** While planning the code I found that the frozen E8e predictions contradicted the protocol's own definition of `holders`: the export snapshot sits in the scenario directory and holds the number. [PROTOCOL-ADDENDUM-1.md](PROTOCOL-ADDENDUM-1.md) corrects C131 and C132 (the snapshot is listed as a holder) and adds the unpredicted `raw_bytes_in` field. It was hashed before any code was written.
- **D1: addendum 1's statement about `secure_delete` was wrong for the reporting runtime.**
  - A2 says `secure_delete` "isn't [on] here". Python 3.12.13's SQLite 3.51.0 defaults it to 2 (FAST); Python 3.14.7's SQLite 3.53.4 defaults it to 0.
  - Found right after the addendum was hashed, and before any code. The addendum was not edited, and results record the setting.
  - No check depends on it; it explains why `raw_bytes_in` differs between the two runtimes.
- **D2: the byte-identical prediction failed.**
  - PROTOCOL.md predicted three byte-identical `results.json` files. Runs 1 and 2 are identical; run 3 differs in one place: E8 `before`'s `raw_bytes_in` has no `provider.db-wal`.
  - Every check is identical in all three runs.
  - Likely cause (not verified): the harness stops the provider stand-in with SIGTERM right after its last reply. That reply is sent before the request thread closes its SQLite connection, and closing the last connection is what checkpoints the WAL and removes it. So whether `-wal` still holds the bytes depends on timing.
  - The holder search reads through SQLite, which sees the WAL either way, so no logical result is affected.
  - A fix would stop the services gracefully. It was not applied (the user's decision). It recurred: v2's three runs agreed, v3's run 2 differs in the same field, and the reviewer's reproductions differed in 2 of 5 runs. A reproduction can differ in that field; no check can.
- **D3: delegated review of v1 and addendum 2.**
  - **The review.** A separate Claude agent re-ran v1 from a scratch copy (checked by a second model, not by a person). It reproduced 156/156, matching run 3's file exactly, and probed outside the scenarios.
  - **Bugs and gaps it found in the frozen code:**
    - the lineage erasure redacted only the customer's turns, so a number the assistant repeated survived (F1);
    - it found conversations by searching for the value, not from the user's conversations (F3);
    - a sweeper and a live streaming writer overwrote each other (F5).
  - **Behaviour it found the scenarios didn't show:**
    - a run lease that expires under a slow run (F2);
    - a fenced write accepted when the new holder dies before writing (F6);
    - a re-filed reply that ignores the turn before it (F7).
  - **Addendum 2.** [PROTOCOL-ADDENDUM-2.md](PROTOCOL-ADDENDUM-2.md) was hashed at 06:38:10 UTC, before any code change. It lists the fixes (C1–C4), 28 new checks (C157–C184) and an unpredicted observation of what each erasure removed. v1 is kept unchanged in [results/v1/](results/v1/).
- **D4: the same reviewer's second round on v2, and addendum 3.**
  - It reproduced v2 at 184/184 and re-ran its seven probes. Four fixes held: F1, F5, F2 and F6 as scenarios. The C1 and C3 unit tests failed when their fixes were reverted.
  - Three new real bugs:
    - R2-1: the regenerated reply was written at the next free number, so a write during the regenerated call was skipped, and the retry had no cap;
    - R2-2: lineage took only the conversations the customer owns, so one owned by an agent was missed entirely;
    - R2-3: tombstones were found by searching for the number, so after an earlier narrow erasure none were written, and a rebuild brought the number back.
  - Also R2-4: `interrupted` doesn't say whether the customer saw everything. And R2-5: two tests and some unchecked fields that couldn't fail for the reason they were added.
  - [PROTOCOL-ADDENDUM-3.md](PROTOCOL-ADDENDUM-3.md) was hashed at 07:22:56 UTC, before any code change: fixes D1–D4, 19 new checks (C185–C203), three new tests. v2 is kept in [results/v2/](results/v2/).
  - D3 changes the unchecked `rebuilt_from_source` in `rebuild_tombstone` from 1 to 6, because the whole conversation is now re-derived.
  - Not changed: `echo_lineage` adds evidence only about the transcript step (chunks 3–4, the evaluation case and the provider item already held the number through turn 3).
- **Checks that pass by construction (review finding F11).** They stay in the count, but they aren't measurements:
  - E4's `deliveries` and `executions` are counted by the harness;
  - E2 `rewrite`'s `conflicts = 0` is fixed by that code path, which has no way to detect a conflict;
  - E9's `partial_content` equals what the client saw because of where the gate sits.
- **Development changes before the v1 code freeze** (none after it):
  - the port check now ignores TIME_WAIT (it bound without `SO_REUSEADDR`, unlike the servers, and refused a second run);
  - actor and service pipes are closed and their reader threads joined (ResourceWarnings in the tests);
  - Ruff format applied.
  - Development runs on both Pythons passed 156/156 before the freeze and were deleted; they are not reported.

## Limitations

- One machine, one SQLite file per store, a handful of processes. A networked database, a distributed lock service or a real queue adds failure modes this demo doesn't have, such as clock skew between machines, partitions, and replicas that lag.
- Fencing is checked by one receiving service, the memory service. Systems that can't check a token (an email provider, a payment API without such a field) need idempotency keys instead; see [production-ai-patterns/06-reliable-workflow](https://github.com/SnehalAgrawal/production-ai-patterns/tree/main/06-reliable-workflow).
- A unique derivation (E4) catches only an exact repeat of (conversation, turn range, extractor). A reviewer's probe sent a job for turns 1–14 after one for 1–12, and it landed as a second set. Whether a longer range replaces the older set is a decision the key has to make.
- The streaming writer updates its row before sending each chunk, so a crash between the two leaves the row one chunk ahead of what the customer saw (read from the code; not run). Together with D4's R2-4, `interrupted` means "not confirmed complete": compare what was delivered before retrying.
- The holder search finds the number as written. A paraphrase in a model's summary ("their number ends in 0142") would escape it, and so would anything outside the scenario directory.
- How a multi-step run resumes (checkpoints, or history and replay) is not here; that is [05](../05-designing-long-running-ai-workflows/)'s subject (Article #47).
