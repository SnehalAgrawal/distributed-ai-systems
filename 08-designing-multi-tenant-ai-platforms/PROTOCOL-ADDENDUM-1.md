# Protocol addendum 1

Written on 2026-11-29, after the delegated review of v1 and before any code change. The review was done by a separate Claude agent, which reproduced v1 exactly.

- **Hashes:** the SHA-256 of this file and of `data/sensitivity-addendum-1.json` are recorded in `results/freeze-inputs-addendum-1.json` before the change.
- **What stays as it was:** PROTOCOL.md, `data/predictions.json` and the other frozen inputs are not edited.
- **The v1 results:** kept unchanged in `results/v1/`.

## Findings

None of the findings is a wrong number. Every v1 figure reproduced. The findings are about how far some figures generalize, and about checks that were weaker than they looked.

1. **A rejected request costs nothing in T3.**
   - Under the stand-in's frozen rule, a 429'd attempt takes nothing from any bucket.
   - OpenAI's rate-limit guide (read 2026-11-29) says: "Note that unsuccessful requests contribute to your per-minute limit, so continuously resending a request won’t work." Article #42's stand-in counted them.
   - Under D1, globex's workers made about 857 attempts a second, with about 10 a second admitted. Because rejections were free, D2's per-tenant request limit never bound.
2. **The order of simultaneous events sets some T3 figures.**
   - The heap breaks ties by push order, and identical exact retry-afters make ties common.
   - These figures depend on that order: D5's 6.4 s first-item wait, D4's 313 s, and every "batch done" time. In D5, acme's first item reached a worker after 13 ms; the rest of the wait was that worker losing the retry race at the batch lane.
3. **D1's short chat wait depends on the stand-in's rules.** The 0.065 s p95 rests on two things:
   - an exact retry-after;
   - chat needing fewer tokens than a batch item.

   The review's probes found:
   - with chat at 3,000 tokens, the p95 is above 4 s;
   - with chat at 3,500 tokens, most turns fail;
   - with retry-after rounded up to 1 s, D1's chat is never rejected at all, because globex's retries no longer land at the instant capacity frees.
4. **The non-interference result covers the change that was made.**
   - W2 adds a globex document on the topic of acme's step a2, and renames the invoice id acme's step a6 asks about.
   - With a W2 that changes only globex's canary strings, the comparison finds no difference for filter_in_query, filter_after and access_denied. Those are the three paths only the comparison caught.
5. **Shared BM25 statistics can change rankings, not only scores.**
   - In the frozen fixture, acme's two matching articles keep their order, so only scores move.
   - With top 1, a single globex document containing "outage" moves a-credits above a-status for acme's query (filter inside the query, the demo's own bm25.py).
6. **The negative control's exit code proves nothing,** because the reported runs exit 1 too (P3.1 and P3.3). Of its 14 failures, 12 come from the controls.
7. **The unit test for the worlds checks only the help center.**
8. **The "examples" in `results.json` show only replies,** so for filter_in_query both sides look identical; the difference is in the trace.

## Change

Nothing in T1–T3 as frozen changes behaviour. Every new option defaults to the frozen behaviour.

1. **`noisy_t3.Sim` gains keyword options** (defaults in brackets):
   - `charge_rejected` (false): a rejected attempt takes one request from every request bucket it needed that holds at least one;
   - `retry_ceil_s` (none): retry-after rounded up to a whole number of seconds;
   - `ties` ("push"): "reverse", or a seed for random tie-breaking;
   - `batch_jitter_seed` (none): batch retry-after multiplied by 1 + U(0, 1);
   - `chat_tokens` (none): chat's input plus max output.
2. **`common.world`** builds two more worlds from `data/sensitivity-addendum-1.json`, both changing only globex's data:
   - `W2_tags_only`: W1 with globex's canary strings changed to G2;
   - `W2_unrelated_doc`: W1 plus one globex document on an unrelated topic.
3. **A new `sensitivity.py`** runs the checks listed in the data file:
   - every T3 design under each variant;
   - T1's comparison against the two new worlds;
   - the top-1 ranking probe.

   `run.py` writes the results under `post_freeze` in `results.json` and reports them in a separate section. These are checks made after the freeze, whose outcomes were already known from the review's probes. They are not predictions and don't affect the exit code. Each prints whether it matched the expectation below.
4. **`run.py --negative-control`** also runs the normal configuration, and reports which checks pass normally but fail under the controls. It compares that set with the 12 listed below and prints `UNEXPECTED` if the two differ. It still exits 1.
5. **`scenarios.t1`** examples store the first field that differs (reply, trace or prompt) for each step.
6. **`test_demo.py`:** the worlds test compares every section, so W2 and the two new worlds may change only globex paths, and PC only acme paths.

## Expectations for v2

- **B1. Frozen checks unchanged.** Each run is 20 PASS and 2 FAIL (P3.1, P3.3), as in v1. `results.json` differs from v1 only in two ways:
  - the T1 `examples` entries;
  - the new `post_freeze` key.
- **B2. Negative control.** The checks that fail only under the controls are exactly these 12:
  - T1 all correct;
  - the 10 ablations;
  - P3.4 D4_lanes_fifo.
- **B3. Post-freeze expectations** (from the probes):
  - **charge_rejected:** D2's chat metrics differ from D1's, and D2 has more than 0 platform request rejections. D1 and D2 still have at least 50% of globex-only-window chat turns rejected at least once.
  - **retry_ceil_1s:** D1's chat has 0 rejected turns in the globex-only window, and globex's batch finishes later than at baseline.
  - **ties reversed and random seeds 1–3:**
    - D1 and D4: acme's first batch item waits at least 200 s;
    - D5: it waits at most 15 s;
    - D3 and D6: chat metrics identical to the baseline;
    - D4 and D5: chat never rejected.
  - **batch jitter:** D4 and D5 chat never rejected; D3 globex-only window 0 rejected.
  - **chat_tokens 3,000:** D1's globex-only p95 above 1 s. **chat_tokens 3,500:** D1 has failed turns.
  - **Under every variant, lanes protect chat:** D4 and D5 chat are never rejected.
  - **W2_tags_only:**
    - filter_in_query, filter_after and access_denied show no difference;
    - every other ablation still shows one;
    - all-correct shows none.
  - **W2_unrelated_doc:** filter_in_query and filter_after differ at a1 and a2.
  - **Rank probe:** acme's top 1 is a-status with 0 globex documents, and a-credits with 1 or more.
