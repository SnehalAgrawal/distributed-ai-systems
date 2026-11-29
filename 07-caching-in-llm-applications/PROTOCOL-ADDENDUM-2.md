# Protocol addendum 2

Written on 2026-11-29 after the delegated review of v2 (a separate Claude agent, which reproduced v2 exactly) and before any code change. Its SHA-256 and that of `data/predictions-addendum-2.json` are recorded in `results/freeze-inputs-addendum-2.json` before the fix. PROTOCOL.md and addendum 1 are not edited. The v2 results are kept unchanged in `results/v2/`.

## Findings

1. **C3d's "read after own write" check could not fail.**
   - `c3_run_scope()` reported `last_status`, the last read of the second run. That run starts with a fresh cache, so it always reads billing.
   - u_42's fixture refund is already "pending" (INV-1002), so even a stale read would show "pending".
   - With the eviction removed, the reported field still read `pending INV-1003`. Run 1's read after its own write would have been the stale `pending INV-1002`.
   - The article's "2 billing reads instead of 4" (run 1 only) was not in the saved results, which give totals over both runs (3 and 5).
2. **A C5 label contradicted the documentation.** `data/config.json` labels the OpenAI 30-minute rule set "refresh on read ASSUMED (not stated in the parts read)". OpenAI's guide (GPT-5.6 and later) states: "A 30-minute read refreshes coverage to at least 30 minutes after that read." So:
   - `openai_30m_refresh` follows the documented rule;
   - `openai_30m_norefresh` is a counterfactual that contradicts it.

   The inputs are frozen, so the config is not edited. The README and the article will label the second case accordingly or drop it. Its computed numbers are unaffected.
3. **A unit test was misnamed.** `test_availability_rule` checked wave start times, not the availability rule.

## Fix

1. `c3_run_scope()` also returns `reads_per_run` and `read_after_own_write`: the first read made after the `request_refund` action, within run 1.
   - A module flag `EVICT_ON_OWN_WRITE` (default true) lets the negative control turn the eviction off.
   - `report.py` checks the new fields against `data/predictions-addendum-2.json`.
2. `promptcache.simulate()` is split, so that the rule loop (`simulate_starts`) can be tested on given start times. The numbers it produces don't change.
3. `test_demo.py` gains a real availability test: two requests at t=0 both write, and a third at t=1.0 reads.
4. `run.py --negative-control` adds control (c): the run-scope eviction is turned off.

## Predictions for v3

- **B1.** Everything in v2 is unchanged except `c3.run_scope`, which gains two fields:
  - the C1–C5 digest changes for that reason only;
  - the similarity digests (c43860e9…, 22365226…) and the analysis digest (dce63bd0…) are unchanged;
  - each run is still 53 PASS and 1 FAIL (P6.5). The C3d line is one check, with stricter conditions.
- **B2.** Scoped run: `reads_per_run` = [2, 1], and `read_after_own_write` is pending INV-1003. Uncached run: [4, 1].
- **B3.** The negative control also FAILS C3d: with the eviction off, the read after the app's own write is pending INV-1002. The other controls fail as in v2.
