# Protocol addendum 3

Written on 2026-11-29 at about 07:10 UTC. This is after the three reported runs (20261129T064858Z, 20261129T065508Z, 20261129T070118Z) and before any change to the frozen code. PROTOCOL.md and addenda 1 and 2 are not edited. This addendum is hashed into `results/freeze-inputs-addendum-3.json` before `report.py` is changed.

## The finding

PROTOCOL.md defines the stable digest as "results, statuses, counts in stand-ins, stable event-type sequences with workflow-task events removed, Replayer outcomes, the W2b branch, and the W5 range check. Timings and the W5/W8c exact counts are not part of it."

The frozen code doesn't follow that definition for W5:
- `scenarios.py` stores each W5 arm's total model calls in the scenario's `stable` section.
- `report.digest()` hashes the whole `stable` section.

In W5a, that count is 21 + 40 − the resume chunk, and the resume chunk depends on heartbeat throttling, which is timing. Across the three reported runs it was 15, 16 and 15, so W5a's count was 46, 45 and 46. The second run's digest therefore differs from the first and third. In those two runs, the digests are identical.

`compare.py` shows that W5a is the only stable section that differs. The raw observations were hashed into `results/observations-sha256.txt` before this addendum was written:

| Run | SHA-256 of `observations.json` |
|---|---|
| 064858Z | `69d43f43…` |
| 065508Z | `8a0a00b4…` |
| 070118Z | `16088d9c…` |

This is an error in the implementation of the digest, not a difference in behaviour. Every firm and timing check gave the same verdict in all three runs: 58/59, with the same FAIL, W7h. All three uncertain predictions held in all three runs.

## The change

1. `report.digest()` leaves out `model_calls` for W5a and W5c, the two arms whose count depends on the heartbeat lag. W5b's count, 61, is not timing-dependent; it is firm prediction W5.1 and stays in. The W5 range check (`resume_in_1_to_20`) stays in, as the protocol says. Nothing else changes in `report.py`. The checks of W5.1 and W5.2 still read `model_calls` from the observations, exactly as before.
2. No other file changes. `scenarios.py` is not changed, so the observations format of future runs stays the same.
3. The code is re-frozen (`results/freeze.json`). The v1 freeze is kept as `results/freeze-v1.json`.
4. No scenario is re-run. `report.py` is a pure function of the saved observations, so the three runs are reported again from the same files. Before the new reports are written, their SHA-256 values are checked against `results/observations-sha256.txt`.
5. The reports from the first freeze are moved, unchanged, to `results/v1/`.

## Predictions

- The three digests are identical after the change.
- Every check verdict in every run is unchanged: 58/59 firm and timing checks pass, W7h fails, and 3/3 uncertain predictions hold.
- The negative control still exits 1.

If any of these fails, it is reported as is.
