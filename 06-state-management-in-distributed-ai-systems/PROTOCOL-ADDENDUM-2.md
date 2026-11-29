# Protocol addendum 2

Written on 2026-11-29, after the delegated review of v1 (a separate Claude agent, working on a scratch copy; checked by a second model, not by a person) and before any code change. PROTOCOL.md, addendum 1 and every data file stay as they are. This addendum's hash, and the hash of `data/predictions-addendum-2.json`, are recorded in `results/freeze-inputs-addendum-2.json` before the code is touched.

v1 (code frozen at 06:19:42 UTC, three reported runs) is kept unchanged in `results/v1/`. The user asked for the review findings to be applied.

## Findings this addendum acts on

The reviewer's probes used the frozen ops unchanged and changed only the interleavings and the fixture rows. The author re-read each one against the code before writing this.

- **F1: the lineage erasure redacted only the customer's turns.** `op_erase` ran `UPDATE turns ... WHERE user_id = ?`, and assistant turns have no user id. Probe p1 made the assistant echo the number in turn 4, and the lineage erasure left it there (`holders: ["transcript"]`). v1's "lineage: 0" held only because no assistant turn repeated the number.
- **F3: the lineage erasure found conversations by searching for the value**, not from the user's conversations as PROTOCOL.md E8 says. If the transcript had already been redacted (by an earlier, narrower erasure), it found no conversation and erased nothing downstream. This comes from reading the code; no probe was run.
- **F5: the sweeper and a live streaming writer both wrote one row with no check.** Probe p2: a sweep marked a live turn `interrupted`, and the writer then overwrote it as `completed`. Also, the row was updated after the chunk was sent, so after a crash the row could hold one chunk less than the client saw.
- **F7: after an append conflict, the demo re-filed the reply it had already generated.** Probe p7: with tab A sending the address correction and tab B asking where the confirmation goes, the stored turn 16 named the old address right after the correction.
- **F2: a per-conversation run lease expires like any lease.** Probe p3: with A's model call outlasting the 30 s run lease, B was not rejected, and two runs overlapped. There is no code change; this becomes a scenario.
- **F6: fencing only rejects a token lower than one the receiver has seen.** Probe p4: when the new holder died before its first write, the stale write was accepted, and memory and the record disagreed. There is no code change; this becomes a scenario.

## Code changes (v2)

- **C1 (F1):** the `lineage` erasure redacts every turn of each conversation it finds, whatever the role. `transcript_only` (the user's turns) and `customer_id` (wherever the user id appears) are unchanged by design: they are the narrower methods being compared.
- **C2 (F3):** the `lineage` erasure takes its conversations from `conversations.user_id`, the user's conversations. Tombstones (E8e) are written for every turn in those conversations that held the number before redaction, whatever the role. They still hold ids, never the value.
- **C3 (F5):** the streaming writer updates its row before sending each chunk, only `WHERE status = 'generating'`, and marks `completed` under the same condition. If an update changes no row, it stops without sending that chunk and reports `superseded`.
- **C4 (F7):** `app_turn` gains an `on_conflict` option. `refile` is v1's behaviour and stays the default for the `append` design. `regenerate` re-reads the transcript and calls the model again before writing.
- **Unpredicted observation (F4):** each E8 result records `remaining`: memory notes, provider items and cache entries left after the erasure, to show what each design removed besides the number. It is not a check.
- **Harness change for the new scenarios:** `report.py` reads `data/predictions-addendum-2.json` and appends its checks after C156.

## Predictions

- **The 156 v1 checks are unchanged and must all still pass.**
  - C1 and C2 change no v1 outcome, because in the v1 fixture only turn 3 (the customer's) holds the number and conv-42 belongs to u-birch-7.
  - C3 changes no v1 outcome, because the kill happens at the gate after chunk 3 has been both written and sent.
  - C4 doesn't apply to v1's designs.
- **The negative control is unchanged** (C007, C105).
- **The new checks are C157 onward, in `data/predictions-addendum-2.json`.**

### E2, new designs

- **`stale_reply_refile`**, the probe p7 order on the `append` design. A sends the correction, B asks the question, both stop at `model_done`, A writes first.
  - B's stored reply (turn 16) is `The confirmation will go to billing@birch.example.`
  - 16 turns, 1 conflict, B's context 12 turns, 2 model calls.
- **`stale_reply_regenerate`**: the same, with `on_conflict=regenerate`.
  - Turn 16 names finance@birch.example.
  - 16 turns, 1 conflict, B's final context 14 turns, 3 model calls.
- **`serialize_reject_expired`**, probe p3: `serialize_reject`. A stops at `model_done`, the clock moves +31 s, then B runs. Then A is released.
  - B completes and is not rejected.
  - At most 2 runs at once.
  - 16 turns, 1 conflict, 2 model calls.

### E6, new design

- **`fenced_new_holder_dies`**, probe p4: the `fenced` design. A stops at `model_done`, the clock moves +31 s, B claims (token 2), calls the model and is SIGKILLed at `model_done`. Then A is released.
  - A's memory write is `ok`, and its record write is `refused`.
  - Memory holds A's notes, the record holds no result, and the two disagree.

### E8, new designs

- **Echo setup:** the normal E8 setup, but assistant turn 4 also says ` We'll call you at 555-0142 if needed.` everywhere turn 4 is copied: the transcript, the chunk covering turns 3–4, the evaluation case and the provider's items.
  - **`echo_customer_id`:** holders `["chunks", "evalset", "provider", "summary", "transcript"]`. The assistant's turn has no user id.
  - **`echo_lineage`:** holders `[]`.
- **`lineage_after_transcript_only`:** the normal setup. The `transcript_only` erasure runs first, then the `lineage` erasure.
  - Holders `[]`. With v1's code it would have found no conversation and left 6.

### E9, new design

- **`live_swept`:** the `row` design, stopped after chunk 3 and not killed. The clock moves +20 s, a sweep runs, then the writer is released.
  - The sweep marks 1.
  - The writer reports `superseded`.
  - The client got 3 chunks.
  - Final status `interrupted`, with partial content `The confirmation will`.

## Not changed, documented instead

- **F11, checks that pass by construction.** They stay in the count and are named in the README:
  - E4's `deliveries` and `executions` are counted by the harness;
  - E2 `rewrite`'s `conflicts = 0` is fixed by that code path;
  - E9's `partial_content` equals what the client saw because of where the gate sits.
- **F14:** a unique derivation catches only an exact repeat of (conversation, turn range, extractor). A job for a longer range lands a second set (probe p5). This is documented in the article as a reviewer probe; there is no new scenario.
- **F8, F9, F10, F12, F13, F15:** article and README wording.
- **D2 (the shutdown race):** documented, as the user decided.

## Runs

- Unit tests on 3.12.13 and 3.14.7.
- Three reported runs on Python 3.12.13, plus the negative control.
- Runs start only after the parallel #46 session confirms its timed runs aren't affected.
- A prediction that fails is reported as FAIL and is not adjusted.
