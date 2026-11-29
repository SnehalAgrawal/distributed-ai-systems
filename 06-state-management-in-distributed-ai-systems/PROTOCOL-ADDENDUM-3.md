# Protocol addendum 3

Written on 2026-11-29, after the same reviewer's second round on v2 (published as commit d8f2584), and before any code change. PROTOCOL.md, the earlier addenda and every data file stay as they are. This addendum's hash, and the hash of `data/predictions-addendum-3.json`, go into `results/freeze-inputs-addendum-3.json` before the code is touched. v2's results move unchanged to `results/v2/`. The user asked for the re-probe findings to be applied.

## Findings this addendum acts on

The author re-read each one against the code and the reviewer's probe output.

- **R2-1: regenerating after a conflict still skips a write that lands during the regenerated call.** C4 re-read the transcript and called the model again, then wrote at `MAX(seq) + 1`. A turn added during that call was skipped. Probe q9b: the stored reply named the old address after a correction, with nothing flagged. The retry loop also had no cap.
- **R2-2: C2 took only the conversations the customer owns.** Probe q2: with `conversations.user_id` set to another user or to NULL, the lineage erasure found no conversation, and all 7 stores kept the number, although the customer's own turn held it.
- **R2-3: tombstones were found by searching for the number.** Probe q5: after an earlier transcript-only erasure, lineage wrote 0 tombstones, and a rebuild from the export brought the number back into the chunks.
- **R2-5: tests and fields that couldn't fail for the reason they were added.**
  - The erasure test doesn't cover C2.
  - The stream test doesn't cover the final conditional `completed`.
  - The `E2.stale_reply_*` rows report message fields for messages they don't send.

## Code changes (v3)

- **D1 (R2-1):**
  - After regenerating, the reply is written at the position it was generated for: `len(history) + 1` of the snapshot just read. A newer write therefore conflicts again.
  - Each further conflict regenerates again, up to the recompute cap (3 model calls by that writer, as in E3).
  - At the cap, nothing is written and the outcome is `gave_up`.
  - A gate named `regenerated` (active only when a scenario asks for it) sits after each regenerate call.
- **D2 (R2-2):** the lineage erasure takes the conversations the customer owns **or** wrote in: `conversations.user_id` together with `turns.user_id`.
- **D3 (R2-3):**
  - The lineage erasure writes one tombstone per conversation it erased (`seq = 0`, meaning the whole conversation), whatever the current text says.
  - A rebuild re-derives every chunk of a tombstoned conversation from the current transcript.
  - The tombstone still holds ids only, never the value.
- **D4 (R2-5):**
  - The stream writer gets a gate `before_complete` (active only when asked), before its final conditional `completed`.
  - `_e2_measure` takes the two messages a scenario actually sends, so the `a_message_held` and `b_message_held` fields are true to that scenario.
- **Tests:**
  - one where the conversation's owner isn't the customer, which fails if D2 is reverted;
  - one that sweeps at `before_complete`, which fails if the final condition is removed;
  - one where a write lands during the regenerated call, which fails if D1 is reverted.

## Predictions

- **The 184 v2 checks are unchanged and must all still pass.**
  - D1 changes no v2 order: in `stale_reply_regenerate` nothing is written during B's regenerated call.
  - D2 adds no conversation in any fixture (conv-42 is owned by, and written in by, u-birch-7).
  - D3 changes `rebuilt_from_source` (not a check) from 1 to 6 in `rebuild_tombstone`. Holders stay `["export"]`.
  - D4 changes only unchecked fields.
- **The negative control is unchanged** (C007, C105).
- **New checks: C185 onward, in `data/predictions-addendum-3.json`.**

### E2

- **`stale_reply_regenerate_twice`**, probe q9b's order. A0 sends tab A's message and A1 sends the correction; B asks the question.
  - Order: B stops at `model_done`. A0 writes turns 13–14. B conflicts, regenerates, and stops at `regenerated`. A1 writes 15–16. B is released, conflicts again, regenerates again, and writes 17–18.
  - B's reply (turn 18) names finance@birch.example.
  - 2 conflicts, B's final context 16 turns, 18 turns held, 5 model calls in all, B's outcome `written_after_conflict`.
- **`regenerate_cap`:** B stops at `model_done`, and at each `regenerated` gate a different writer adds an exchange. Writers A1, A2 and A3 send tab A's message.
  - B gives up after its third model call: outcome `gave_up`, B's message not held.
  - 18 turns held, 6 model calls in all (3 by B).

### E8

- **`owner_differs`:** the normal setup, but `conversations.user_id` is `agent-3`. The lineage erasure gives holders `[]`.
- **`rebuild_after_narrow`:** an export with the normal setup. The `transcript_only` erasure runs, then `lineage` with tombstones, then a rebuild from the export.
  - Holders `["export"]`.
  - 1 tombstone, conv-42 with seq 0.

### E9

- **`swept_before_complete`:** the `row` design. The writer stops at `before_complete` after sending all 6 chunks. The clock moves +20 s, a sweep runs, then the writer is released.
  - The sweep marks 1.
  - The writer reports `superseded`.
  - The client got 6 chunks.
  - Final status `interrupted`, with the full reply as content.
  - This documents the ambiguity R2-4 describes: `interrupted` means "not confirmed complete", and the customer may have seen everything.

## Not changed, documented instead

- **R2-4:** the article and README say what `interrupted` means, and that the row can be one chunk ahead of the client after a crash between update and send (read from the code; not run).
- **R2-5:** `echo_lineage` adds evidence only about the transcript step. This goes in the README.
- **R2-6:** D2's shutdown race can recur in a reproduction (2 of the reviewer's 5 runs). This goes in the README.
- **R2-7:** article wording.

## Runs

- Unit tests on 3.12.13 and 3.14.7.
- Three reported runs on Python 3.12.13, plus the negative control.
- A window is agreed with the #46 and #47 sessions first.
- A prediction that fails is reported as FAIL and is not adjusted.
