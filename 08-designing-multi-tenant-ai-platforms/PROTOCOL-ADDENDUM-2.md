# Protocol addendum 2

Written on 2026-11-29, after the v2 runs and before any code change.

- **Hashes:** the SHA-256 of this file and of `data/sensitivity-addendum-2.json` are recorded in `results/freeze-inputs-addendum-2.json` before the change.
- **What stays as it was:** PROTOCOL.md, addendum 1 and every frozen input are not edited.
- **The v2 results:** kept unchanged in `results/v2/`.

## Why

In v2's post-freeze checks, rounding retry-after up to 1 s (`retry_ceil_1s`) removed every chat rejection, in every design.

An exploratory run made after v2 (not reported as a result) suggests the cause:
- the whole-second retry-after bunches globex's retries onto the same instants;
- chat turns that arrive at those instants are ordered by the simulator's tie rule.

With ties reversed, 168 of 240 D1 turns were rejected. With random ties (seed 1), 176 were rejected and 19 failed. Shifting chat's arrivals by 0.37 s still gave 0, so alignment with whole seconds alone doesn't explain it.

So the "no rejections" result belongs to the frozen tie rule, not to whole-second retries. This addendum adds the combinations, so that the reported material covers them.

## Change

1. **`data/sensitivity-addendum-2.json`** lists four more T3 variants:
   - `retry_ceil_1s` with ties reversed;
   - `retry_ceil_1s` with random ties, seeds 1, 2 and 3.
2. **`sensitivity.py`** runs the variants from both data files, and adds the expectation checks below.
3. **No other code changes.** The frozen T1–T3 checks and the v2 post-freeze checks are unchanged.

## Expectations for v3

- **C1. v2 unchanged.** Everything in v2 is unchanged, including the one v2 post-freeze mismatch ("ties reversed and random", from D6's whole-run count). `results.json` differs from v2 only by the four variants and their check lines. Each run is still 20 PASS and 2 FAIL.
- **C2. retry_ceil_1s with ties reversed:** at least 50% of D1's globex-only-window chat turns are rejected at least once. This is known from the exploratory run.
- **C3. retry_ceil_1s with random ties:**
  - in every seed, at least 50% of D1's globex-only turns are rejected at least once;
  - in at least one seed, at least one D1 turn fails.

  Seed 1 is known from the exploratory run. Seeds 2 and 3 have not been run.
- **C4. Lanes still protect chat:** D4 and D5 chat are never rejected under the new variants either.
