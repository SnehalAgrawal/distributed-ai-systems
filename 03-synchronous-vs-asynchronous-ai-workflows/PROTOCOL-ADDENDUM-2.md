# Protocol addendum 2: fixes after the delegated review

Written on 2026-11-29, after the three reported runs (05:14 to 05:21 UTC) and a delegated technical review, and **before any code was changed**. Its SHA-256 is recorded in `results/freeze-inputs.json`; the earlier input freezes are kept as `results/freeze-inputs-v1.json` and `results/freeze-inputs-v2.json`. The first reported runs, their code freeze and their reports move to `results/v1/` unchanged. `PROTOCOL.md` and `PROTOCOL-ADDENDUM-1.md` are not edited.

The reviewer was a separate Claude agent (a model, not a person). It reproduced the three runs (108/108, stable sections identical across all four), then probed outside the frozen scenarios on its own copy. Every finding below was checked against the code before this addendum was written.

## Findings in the frozen code

1. **An in-process job cancelled while still queued runs anyway, and ends `succeeded`.** `jobs_api.start_inprocess` calls `store.mark_running` (a no-op unless the job is `queued`) and then runs the job without checking; `store.stop_reason` only looks for `cancel_requested`; `store.finish` overwrites any status. The reviewer made the race deterministic: submit, cancel (`queued → cancelled`), start: final status `succeeded`, every call made.
2. **A malformed `?wait=` creates a job and then crashes the handler.** `float()` runs after `store.submit`, so the job row exists (and runs) while the client gets a dropped connection (a 502 "upstream unreachable" through the proxy).
3. **A model-call timeout without a deadline escapes the synchronous handler.** `run_pipeline` turns only `RuntimeError` into `StepFailed`; a `TimeoutError` or `URLError` from `call_model` (outside a deadline) is unhandled, so the connection drops instead of the documented `502 step_failed`. Not reached by any scenario (the call timeout is 30 s).
4. **The hybrid's 202 can report a terminal status.** After the wait loop gives up, the 202 body re-reads the job, which may have just finished.
5. **`test_timeout_is_not_retried` passes whatever the code does.** Its 5 ms deadline stops any retry through the "no time remaining" check. The reviewer changed `call_model` to retry timeouts and the test still passed. The non-deadline timeout path is untested.

## Fixes

- F1. `store.finish` changes a job only while it is active (`queued`, `running`, `cancel_requested`), and reports whether it did. `store.stop_reason` also treats `cancelled` as a reason to stop.
- F2. `store.mark_running` reports whether it moved the job from `queued`; `start_inprocess` runs the job only if it did.
- F3. `?wait=` is parsed and checked (a number, 0 or more) before anything is stored; otherwise `400`, no job row.
- F4. In `call_model`, a timeout or connection error outside a deadline is not retried and becomes a failed call (`RuntimeError`), so the step fails as `StepFailed` and the synchronous endpoint answers `502 step_failed`.
- F5. After the hybrid wait gives up, the job is read once more; if it has finished, the answer is `200` with its final state, not a `202`.
- F6. Tests: the timeout test is replaced by one that exceeds `call_timeout_s` with no deadline and checks that the stand-in received exactly one attempt and the step failed; the old test is kept and renamed for what it tests (a deadline starts no new attempt). New tests: an in-process job cancelled while queued stays `cancelled` with no calls; `finish` doesn't overwrite a terminal job; an invalid `?wait=` gives `400` and no row; the hybrid never answers `202` for a finished job.
- F7. `python/after_freeze.py` (new, frozen with the code): reads each reported run's synchronous log for S8a and prints when the first and last of the 24 pipelines completed. These figures were computed by hand after the first runs and are quoted in the README and the article; they now come from a committed script and a committed output. They are not checks.

Behaviour the review found that stays as it is, and is documented instead: a `DELETE` during the last step answers `202 cancel_requested` and the job can still end `succeeded` (cancel can lose to completion); an idempotency key whose job has finished (or was cancelled) keeps returning that job, so it can't be reused; the hybrid answers `200` with the job's final state, which for a failed job is `status: failed` with the error and partial results, not the synchronous endpoint's `502`.

## Predictions

- P1. None of F1–F5 is reached by S1–S10. Three new full runs pass 108/108, and their stable sections are identical to each other and to the first reported runs (`results/v1/`).
- P2. The unit tests pass (19 tests).
- P3. Mutation check: with timeouts made retryable in `call_model` (on a scratch copy), the new timeout test fails.
- P4. The calibration gate (10 ms) passes on AC power.

## Corrections to PROTOCOL-ADDENDUM-1 (it can't be edited)

It says the development runs "measured 5.0 to 7.6 ms on battery" and "The development run at a 7.6 ms median passed all 108 checks". The recorded development runs measured 6.73 to 10.02 ms. The 7.62 ms run passed 107/107 under an earlier `report.py`, and the run that passed 108/108 was at 9.66 ms.
