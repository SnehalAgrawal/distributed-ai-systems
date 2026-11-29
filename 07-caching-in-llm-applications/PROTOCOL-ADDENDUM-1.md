# Protocol addendum 1

Written on 2026-11-29 after the three v1 reported runs and before any code change. Its SHA-256 is recorded in `results/freeze-inputs-addendum-1.json` before the fix is made. PROTOCOL.md is not edited.

## Finding

The negative control (`python run.py --negative-control`) crashed instead of failing its checks. Control (b) counts every hit as correct by giving each query every stored entry as a correct answer. Then no contrast query is ever wrong, so `semantic.overlap()` called `max()` on an empty list (`ValueError`), and no report was written. The control was not run before the code freeze; it should have been.

The reported path is not affected: in all three v1 runs `overlap()` received non-empty lists. The v1 results are kept unchanged in `results/v1/` (53 PASS, 1 FAIL: P6.5, in every run; C1–C5 digest db6d5f4a…, similarity digests c43860e9… and 22365226…, analysis digest dce63bd0…).

## Fix

1. `semantic.overlap()` returns `max_wrong_contrast: null` and `separable: true` when no contrast query is wrong. With no wrong contrast there is nothing to separate, so P6.1 reports PASS only when a wrong contrast sits above the lowest paraphrase.
2. `freeze.py` counts `PROTOCOL-ADDENDUM-*.md` among the frozen inputs.

Nothing else changes: no input, no prediction, no scoring rule.

## Predictions for v2

- **A1.** The three v2 reported runs give the same results as v1: the C1–C5 digest db6d5f4a…, the similarity digests c43860e9… (clustering) and 22365226… (search_query), and the analysis digest dce63bd0…. They are 53 PASS and 1 FAIL (P6.5), as in v1.
- **A2.** The negative control writes `negative-control.txt` and exits 1. It reports FAIL for:
  - C2 full (control a: request 5 serves another customer's refund status);
  - P6.1 for both configs and both splits (control b: no wrong contrast, so `separable` is true);
  - P6.2 for both configs (control b: no whose_account hit is counted wrong).
