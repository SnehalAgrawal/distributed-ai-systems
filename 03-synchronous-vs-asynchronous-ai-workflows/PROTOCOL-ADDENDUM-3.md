# Protocol addendum 3: fixes after the follow-up review

Written on 2026-11-29, after the second set of reported runs (05:51 to 05:59 UTC) and the same reviewer's follow-up on the fixes in addendum 2, and **before any code was changed**. Its SHA-256 is recorded in `results/freeze-inputs.json`; the earlier input freezes are kept as `results/freeze-inputs-v1.json`, `-v2.json` and `-v3.json`. The second set of runs, its code freeze and its reports move to `results/v2/` unchanged.

The follow-up (a separate Claude agent, not a person) confirmed F1 to F4 on a fresh copy, reproduced 108/108, and found the stable sections identical across seven runs (the first set, the second set, and its own). Its findings below were checked against the code before this addendum was written.

## Findings

1. **F4 covers timeouts, not a connection lost after the request was sent.** urllib wraps only errors raised while sending as `URLError`. An error raised while reading the response (`http.client.RemoteDisconnected`, `ConnectionResetError`) comes through unwrapped, and `call_model` doesn't catch it, so the synchronous handler still drops the connection instead of answering `502 step_failed`. The reviewer reproduced it by killing the stand-in during a synchronous `large` request. `call_model`'s docstring ("a timeout or a connection error is not [retried], and fails the call") is only half true.
2. **The test added for F5 can't fail.** It submits `large` with `wait=0.01`, which can never finish in time. With F5's re-read removed, all 19 tests still passed.
3. **`?wait=inf` is accepted.** `not wait >= 0` lets infinity through, so a request can wait forever on a stuck job.

## Fixes

- F8. In `call_model`, any `OSError` or `http.client.HTTPException` (after the timeout and `URLError` branches) is not retried and fails the call (`RuntimeError`), with or without a deadline.
- F9. A test that can fail without F5: the API runs with `worker_poll_s` = 1.0 and one worker; `small` with `?wait=0.5` makes the wait loop check once, sleep past the wait, and leave the decision to the re-read: `200 succeeded` with F5, a `202` without it. A test that kills the model stand-in's connection mid-call checks F8 (the step fails; the synchronous endpoint answers `502`).
- F10. `?wait=` must be finite and at most `jobs.max_runtime_s`; otherwise `400`.

## Predictions

- P5. None of F8–F10 is reached by S1–S10: three new full runs pass 108/108, with stable sections identical to the first and second sets.
- P6. The unit tests pass (21 tests).
- P7. Mutation checks: with F5's re-read removed, the new hybrid test fails; with F8 removed, the new connection test fails.
