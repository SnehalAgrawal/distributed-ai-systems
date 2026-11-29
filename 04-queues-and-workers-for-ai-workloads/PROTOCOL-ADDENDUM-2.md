# Protocol addendum 2: cancellation, the failed send, and the tests the review found missing

Written on 2026-11-29 at 07:36 UTC, after a delegated review of the frozen demo (code freeze v2) and before changing any code. Its SHA-256 is recorded in `results/freeze-inputs.json` (input freeze v3) together with the unchanged inputs. `PROTOCOL.md` and `PROTOCOL-ADDENDUM-1.md` are not edited. The earlier input freezes are kept as `results/freeze-inputs-v1.json` and `results/freeze-inputs-v2.json`. Everything from the runs under code freezes v1 and v2 (three reports, `compare.txt`, the negative control, run 1's observations and both code freezes) moves to `results/v1/` unchanged.

The reviewer reproduced the v2 demo (191/191 checks, stable sections identical to run 1) and probed paths that no scenario reaches. The findings below were confirmed against the code by the session that built the demo.

## Defects in the frozen code, and the changes

**D1. A running job that is cancelled and then loses its worker stays `cancel_requested` forever.** A conditional claim refuses a job that isn't `queued` or `running` (`store.claim`). The worker took every refused claim to mean "finished": it deleted the message and recorded `already_done`. Only the owning execution's next check before a call ever moved `cancel_requested` to `cancelled`. If the owner died (or was paused until its lease lapsed and its heartbeat was refused, so it stopped as `lease_lost`), nothing finished the cancel: no message was left, the job held an admission slot, and a second `DELETE` answered `409`. The review ran the first path (`probes/p01`); the second was reasoned from the code.

*Change:* when a claim is refused, the worker reads the job. If it is `cancel_requested`, the worker finishes the cancel: a conditional write `cancel_requested → cancelled` (`lease_version + 1`, `finished_at` set, a transition with the worker as actor), then deletes the message, outcome `cancelled`. If it is terminal, the outcome stays `already_done`. The write is conditional on the status, so two workers can't both finish it, and a paused owner that resumes finds the version changed and the job terminal.

**D2. A cancel that arrives during a call that then fails transiently or unexpectedly is undone.** `requeue` accepted a job in `cancel_requested` and set it back to `queued`, so the next delivery ran it again (`probes/p02`: a cancelled `rate-limited` job ended `succeeded` after 9 paid calls).

*Change:* `requeue` on a job in `cancel_requested` moves it to `cancelled` instead of `queued` (the same guarded write, the target status chosen in the same statement). The worker then deletes the message (outcome `cancelled`) instead of delaying it or leaving it to expire.

*Not changed, now documented:* a cancel that arrives during the last call loses to the result: the conditional final write accepts `cancel_requested`, and the job ends `succeeded`. The call was already paid for, and the result is kept. A permanent failure during `cancel_requested` likewise ends `failed`. "At the next call boundary" in the state diagram means "before the next call starts, if there is one".

**D3. A `503` invited a retry that could only get a `202` for a dead job.** After a failed send the API marked the job `failed` (`enqueue_failed`) and answered `503` with `Retry-After`. A retry with the same `Idempotency-Key` was answered as a duplicate: `202`, the job's `Location`, nothing sent (`probes/p04`, P5).

*Change:* the `503` no longer carries `Retry-After`, and its body says to submit again with a new key. A same-key request for a job whose `failure_kind` is `enqueue_failed` is answered `409` with the job's id and status and the same advice, not `202`. (Re-sending on the duplicate path is the fix for Q11's orphan, documented and not built; this change doesn't touch Q11, whose orphan is `queued`, not `failed`.)

**D4. An ambiguous send recorded a transition that never happened.** A send that timed out after the broker had stored the message led to `mark_enqueue_failed`, whose update matched no row (a worker had already taken the job), yet a `queued → failed` transition was inserted. The client got `503` for a job that ran (`probes/p04`, P4).

*Change:* `mark_enqueue_failed` records the transition only when its update changed a row, and returns whether it did. When it didn't, the job has left `queued`, so the message evidently arrived: the API answers `202` as for any accepted job. When it did, the job is `failed`; if the message was stored after all, the worker that receives it finds a terminal job and acknowledges it with no model call. In both cases the job record decides, and the client's answer agrees with it. A send that times out is still an unknown outcome at the moment it happens; that is the same two-store problem as Q11, and the README says so.

**D5. A malformed `POST /jobs` body got an empty reply.** A body that isn't a JSON object raised inside the handler (`probes/p05`, P10). *Change:* `400` with an error message.

## Not changed, documented

- `--ack early` with the heartbeat on (the default) stops its own job at the first heartbeat (`lease_lost`), because the message it would extend is gone. Q4b passes `--heartbeat off`; the README's by-hand command will too.
- Idempotency keys don't expire; after the retention period a same-key retry gets `202` with a `Location` that answers `410`.
- The reconciler's `lease_version + 1` is a second defence: the status change to `failed` alone already stops a running execution and refuses its write (mutation M13 survives Q3). PROTOCOL.md's "so a still-running execution stops" overstates its role.
- The status condition in the write guard and the terminal check before the claim are redundant with the lease version and the conditional claim (mutations M02 and M21 change no observable result).

## Additions to the tests (`test_demo.py`)

Worker-level tests, each written so that the mutation named in the review fails it:
1. the result is stored before the message is deleted (M18);
2. a stale execution's final write is refused when the job is claimed by another during the last call (M19);
3. a stale execution's step writes (`record_step`, `set_current`) change nothing (M20);
4. a stale `requeue` is refused (M25);
5. a transient failure sets the message's visibility to the retry delay (M17);
6. a lost lease alone stops the work: `--ack early` with the heartbeat on ends `lease_lost` (M06);
7. a redelivery of a finished job is acknowledged (M22);
8. D1: claim, cancel, abandon, redeliver → `cancelled`, message gone, no new execution;
9. D2: a cancel during a call that then fails transiently, and one that fails unexpectedly → `cancelled`, message gone, no second execution;
10. D3: the `503` has no `Retry-After`; a same-key retry → `409`;
11. D4: `mark_enqueue_failed` on a job that left `queued` changes nothing and records no transition;
12. D5: a JSON array and invalid JSON → `400`.

Each new test is mutation-checked against the change it guards (and against the v2 code, where the defect tests must fail).

## A new scenario: Q12, cancelling a running job (`large`; W1, then W2; heartbeat on)

W1 claims the job; W2 starts after the claim (as in Q6). In each arm, 1.0 s after W1's claim:

- **Q12a, cancel at the next call boundary:** `DELETE /jobs/<id>`.
- **Q12b, cancel, then the owner dies:** `SIGSTOP` W1, `DELETE`, then `SIGKILL` W1.
- **Q12c, cancel while the owner is paused:** `SIGSTOP` W1, `DELETE`, wait until W2 has recorded an outcome for its delivery, then `SIGCONT` W1 and wait 1.0 s.

Predictions:

| | Q12a | Q12b | Q12c |
|---|---|---|---|
| `DELETE` answers | `202`, `cancel_requested` | same | same |
| Final status | `cancelled` | `cancelled` | `cancelled` |
| Transitions | `queued > running > cancel_requested > cancelled` | same | same |
| Who wrote `cancelled` | W1 | W2 | W2 |
| Executions (`attempts`) | 1 | 1 | 1 |
| Model calls | fewer than 27 | fewer than 27 | fewer than 27 |
| Deliveries, outcomes | 1: `cancelled` | 2: none (W1 died), `cancelled` | 2: W1 stopped (`lease_lost` or `superseded`: which check fires first is measured, not predicted), W2 `cancelled` |
| W2's calls | n/a | 0 | 0 |
| Calls W1 starts after resuming | n/a | n/a | 0 |
| W1's job and step writes after resuming | n/a | n/a | 0 |
| Messages left in the queue and the dead-letter queue | 0, 0 | 0, 0 | 0, 0 |
| Active jobs afterwards (admission) | 0 | 0 | 0 |
| W2's receive minus W1's lease expiry (s) | n/a | 0.0 ± 0.4 | 0.0 ± 0.4 |

Under the v2 code, Q12b and Q12c would end `cancel_requested` with W2's outcome `already_done`; that is D1.

D2 is shown by unit tests, not by a scenario: the stand-in answers a `429` in 0.02 s, too short to place a `DELETE` inside the call reliably across processes.

## Two timings added to existing scenarios

For two numbers the article uses that weren't recorded (they are recorded as timings, not checked):
- Q5a: W1's lease expiry minus W1's accepted result write (the crash follows the write), in demo seconds; the article's "about 30 seconds later".
- Q6c: the second accepted result write minus the first; the article's "about eleven seconds later".

## Predictions for Q1–Q11

Unchanged. No scenario reaches a refused claim on a `cancel_requested` job, a cancel during a failing call, a failed or ambiguous send, a same-key retry of an `enqueue_failed` job, or a malformed body. Every stable section must be identical to the v2 runs' (`results/v1/observations-run1.json`), apart from the two added timings. If any stable value changes, it is reported and discussed, not adjusted.

## Article snippet

The "Idempotent Consumers" snippet, its harness and its output are added to the demo (`python/article_snippet.py`, `results/article-snippet.txt`), so the run the article cites is reproducible.

## Procedure

1. This addendum is hashed (input freeze v3) before any code changes.
2. The code changes above, `report.py` checks for Q12 and the two timings, `run.py` and `freeze.py` updated for the new file.
3. Development runs (`--dev` or `--only`), `compare.py` run on development runs, the unit tests, ruff.
4. Code freeze v3. Three reported runs on AC power, load below 3, after the all-clear from any peer session running timed work; the negative control (unchanged: Q5a expects 16 calls and Q4b `succeeded`) on run 1; `compare.py`.
5. Mutation check of the new tests in a copy of the demo.
