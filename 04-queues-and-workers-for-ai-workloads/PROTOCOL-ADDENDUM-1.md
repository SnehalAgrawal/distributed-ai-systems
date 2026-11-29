# Protocol addendum 1: compare.py and non-numeric timings

Written on 2026-11-29 at about 06:50 UTC, after the three reported runs (06:35:43, 06:39:58 and 06:44:14 UTC), before changing any code. Its SHA-256 is recorded in `results/freeze-inputs.json` together with the unchanged inputs. The original input freeze is kept as `results/freeze-inputs-v1.json`, and the original code freeze as `results/freeze-v1.json`. `PROTOCOL.md` is not edited.

## Finding

`compare.py` was copied unchanged from #45's demo. For every timing it prints `min(values) .. max(values)`. #45 recorded only numbers as timings. This demo also records lists (receive times), a dict (jobs per worker in Q2) and a string (which check stopped W1 in Q6a), and `min()` of two dicts raises `TypeError`. After the three reported runs, `compare.py` crashed in the timing section. That was after the stable sections had been compared, but before anything was written to `compare.txt`.

`compare.py` runs only after the runs, reading their `observations.json`. No observation, report, or check depends on it.

## Change

In `python/compare.py` only: a timing whose values are all numbers is printed as before (`min .. max` and the three values). Any other timing is printed as its three values, and marked `identical` or `differs`. The stable-section comparison, its output and its exit code don't change.

The code is then frozen again. `results/freeze.json` (v2) differs from `results/freeze-v1.json` in `compare.py` only. The three reported runs were made under v1, and they stand: the file that changed is not executed during a run.

## Prediction about this change

`compare.py` on the three reported runs completes, reports every stable section identical or names the keys that differ, and writes `compare.txt`.
