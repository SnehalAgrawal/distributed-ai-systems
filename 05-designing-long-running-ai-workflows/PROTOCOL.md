# Protocol

Written on 2026-11-29, before any code for this demo existed. Before the first line of code, `results/freeze-inputs.json` records the SHA-256 of this file, of the two files in `data/` and of the Temporal CLI binary. Before the first reported run, `results/freeze.json` will record the hashes of the code. Every run checks both. If anything here has to change after a freeze, a hashed `PROTOCOL-ADDENDUM-N.md` records it, and the README lists it under "Deviations". This file is never edited.

Development runs (single scenarios, and full runs used to debug the harness) are allowed before the code freeze. They are not reported. Any prediction changed during development would be a deviation; none is expected, because predictions are fixed here.

The design was approved by the user on 2026-11-29 (Stage A of Article #47):
- a real Temporal dev server and the Temporal Python SDK, with no hand-written engine;
- scenarios W1, W2, W4, W5, W6, W7, W8, W9a, W9b and W10;
- level REFERENCE;
- case time scaled on the real dev server;
- the ids shared with Article #48.

No result is phrased as exactly-once execution. A prediction the results contradict is reported as FAIL and discussed. It is never adjusted after seeing the output.

## Question

Article #47 claims that a durable workflow engine lets a case that lives for days survive deploys and crashes. It does this by recording an event history and replaying the workflow's code against it. In return, the engine asks for deterministic workflow code and a versioning plan. It leaves timeouts on waits, the authorization of signals and the idempotency of side effects to the application.

With a real Temporal dev server, a worker process that is killed on purpose and stand-in services that count what they receive, what can be observed about the following?

1. A worker that dies while a case waits: does the case resume, and are recorded model results reused or requested again (W2)?
2. An activity that committed a side effect before its worker died: does it run again, and what does the receiving system hold, with and without a key it enforces (W4)?
3. A long activity that records progress in heartbeats and dies halfway: where does the retry start, and how much model work is paid for twice (W5)?
4. Non-determinism in workflow code: which kinds does the Python SDK's sandbox refuse, and which does it let through to break replay (W6)?
5. A change to workflow code while cases are in flight: which open cases break, which silently take the new path, and what does `patched` change (W7)?
6. Cancellation versus termination of a case that already issued a refund (W8)?
7. A wait that ends with no decision (W9a), and a signal that did not come through the approval API (W9b)?
8. The default retry policy against an error that will never succeed, compared with an explicit policy (W10)?
9. W1 is the baseline that the others are compared with.

## What is real, simulated, configured, measured and documented

- **Real:**
  - the Temporal dev server: `temporal` CLI 1.10.1, which reports Server 1.32.2. It runs as a separate OS process, with a SQLite file per scenario (`--db-filename`), and with no authentication, which is the dev server's default.
  - the Temporal Python SDK 1.36.1: the worker, client and Replayer, with the SDK's default workflow sandbox on.
  - the worker as a separate OS process, killed with SIGKILL.
  - timers and timeouts, which run in real time on the server.
- **Simulated:** each of these is a `ThreadingHTTPServer` on 127.0.0.1 with its own SQLite file.
  - **model:** scripted text, a fixed latency, and a call counter in every reply so that a repeated call is visible. It runs no inference. **No number here says anything about a real model.**
  - **billing:** the system of record for money. It holds charges and refunds and enforces an idempotency key stored in the same transaction as the refund. A configuration switch turns the key enforcement off. It is not any provider's implementation.
  - **comms:** the messages to finance and the customer, with a key enforced the same way.
  - **approvals:** the application's approval API. It checks a reviewer directory from `data/case.json`, stores each approval, and only then signals the workflow. Its `GET /approvals/{id}` lets the workflow verify an approval.
- **Scaled:** case time is scaled to 1 hour = 0.1 s (`data/config.json`), so a 24-hour wait is a 2.4 s durable timer on the server. Activity timeouts and retry intervals are real seconds and are not scaled.
- **Configured:** everything in `data/config.json` and `data/case.json`.
- **Measured:**
  - each workflow's event history, fetched from the server and saved;
  - workflow status;
  - Replayer results;
  - the rows billing, comms and approvals hold, and the calls each stand-in received (with timestamps);
  - process exit codes;
  - timings (`time.monotonic()` in the harness): reported separately, never part of the stable digest.
- **Documented, not tested here:**
  - Azure Durable Functions, AWS Step Functions and LangGraph;
  - Temporal Worker Versioning;
  - Temporal Cloud and production clusters;
  - Temporal's authentication and authorization options.

  Article #47 cites their documentation.
- **Not claimed:** production durability, clustering, scale, performance, how often any failure happens. Three runs in agreement show this setup repeats, not that it is reliable in production.

## The system

```text
harness (run.py) ── temporalio client ──► temporal dev server :7470 (headless, db file per scenario)
                                               ▲
worker.py (separate process, SIGKILL) ─────────┘  workflows + activities, task queue "disputes"
   activities call ──► model :8470    (scripted, counts calls)
                   ──► billing :8471  (system of record for money; refunds, keys)
                   ──► comms :8472    (finance + customer messages, keys)
                   ──► approvals :8473 (GET an approval to verify it)
approvals :8473 ── temporalio client ──► signal finance_decided (only after its own checks)
```

Ports: 7470–7472 for the dev server, and 8470–8473 for the stand-ins. Tests use the same ports + 5 (7475–7477, 8475–8478). Other sessions' demos use 8440–8463 and 8660–8669.

## The workflow (DisputeCase, version v1)

Workflow id = case id `case-1203`. Input: the case from `data/case.json` and the prompt version (`summary-v3`), passed as input, so that it is recorded.

1. `summarize_case` (model, activity): a case summary for finance.
2. `ask_finance` (comms, activity).
3. Wait for `finance_decided` up to 24 h. On timeout, `remind_finance`. Then wait up to 24 h more; on timeout, `escalate_case`. Then wait up to 168 h; on timeout, email the customer "expired", and end with `expired` (no refund).
4. Decision received: `verify_approval` (approvals, activity). This checks that the approval id exists, was stored by the approval API, and covers this charge and this amount. If not, record `approval_rejected` and keep waiting, under the same deadlines.
5. Declined: email "declined" and end `declined`.
6. Approved: `issue_refund` (billing, activity). The key `case-1203:refund:CH-7202` is built from recorded data.
7. Wait for `settled` up to 120 h. On timeout, hand to finance (comms) and end `settlement_unconfirmed`.
8. `draft_confirmation` (model), then `email_customer`.
9. Wait for `customer_replied` up to 168 h. Then `close_ticket` (comms), and end `refunded`.
10. Cancellation: if the workflow is cancelled, it cancels its pending timer and runs `hand_to_finance` with the reason and whether the refund was issued (activities started after the cancellation is caught). It records `cancelled_after_refund` or `cancelled_before_refund` as an outcome message in comms, then re-raises, so the workflow closes as Canceled.

Every comms message has a key built from the case id, the message kind and a step number, so a retry sends the same key.

Probe workflows, used only where a scenario says so:
- `SummarizeHistory`: one long activity, 40 chunks with one model call each, heartbeating `(next_chunk, notes)`.
- `PromptProbe`: decides its steps from the prompt version, schedules them, waits for a `go` signal, then ends.
- `TimeoutProbe`: one wait for a `go` signal, with timeout `None`, 24 h or 12 h, then one activity.
- `RetryProbe`: one activity that calls the model and validates the reply.

## Scenarios and predictions

Each prediction has an id. **Firm** means the documentation or the SDK source read before this protocol supports it. **Uncertain** means it isn't settled before the run, and the result is reported whichever way it goes. Timings are reported as observed values and ranges across the three runs. A timing gate only checks the order of magnitude that the claim rests on.

### W1: the case end to end (baseline)

The harness:
1. starts case-1203;
2. lets the reminder and escalation timers fire;
3. after `escalate_case` completes, approves through the approval API as `fin-1` ($300.00 ≤ $500.00);
4. after the refund, sends `settled` (standing in for the provider's webhook);
5. never sends `customer_replied`.

- W1.1 (firm): the workflow completes with result `refunded`.
- W1.2 (firm): model calls = 2 (summary, confirmation).
- W1.3 (firm): billing holds 1 refund, for CH-7202, 30000 cents.
- W1.4 (firm): comms holds exactly one each of ask, reminder, escalation, confirmation and close (5 messages).
- W1.5 (firm): the two 24 h finance timers fire; the 168 h finance wait is ended by the decision; the 120 h settlement wait is ended by `settled`; the 168 h customer-reply timer fires. So the history holds `TimerFired` ×2 before the first signal, `TimerCanceled` for the third finance wait, `TimerCanceled` for the settlement wait, and a final `TimerFired`. The stable digest records the sequence of event types with workflow-task events removed.
- W1.6 (firm): 2 `WorkflowExecutionSignaled` events (finance_decided, settled).

### W2: worker killed while the case waits

- **W2a.** The worker is SIGKILLed after the history shows `TimerStarted` for the first finance wait. It stays down until the history shows `TimerFired` for that timer, plus 1 s. Then a new worker process starts. The rest is as W1.
  - W2a.1 (firm): result `refunded`; model calls = 2. The summary is not requested again after the restart: the new worker replays it from the history.
  - W2a.2 (firm): comms holds 1 reminder (not 0, not 2).
  - W2a.3 (firm): the history records the timer firing while no worker was running (`TimerFired` before the first `WorkflowTaskStarted` by the second worker's identity).
  - W2a.4 (firm): the stable event sequence equals W1's.
- **W2b.** The worker is SIGKILLed after `TimerStarted` for the escalation wait (the second 24 h). While it is down, the harness waits for `TimerFired` and then approves through the approval API, so the history holds `TimerFired` followed by `WorkflowExecutionSignaled` with no worker running. Then a new worker starts.
  - W2b.1 (firm): result `refunded`; billing holds 1 refund; model calls = 2.
  - W2b.2 (**uncertain**): whether `escalate_case` runs. The timer was recorded first, but both events reach the new worker in one workflow task. SDK 1.36.0 made single-batch activation processing the default; 1.36.1 reverted that ("Disable single-batch workflow activation processing (workflow logic flag 2) by default to preserve legacy signal, condition-wait, and cancellation behavior for unflagged workflows", release notes). In the legacy order, the SDK applies signal jobs and checks conditions before it applies the timer job (`worker/_workflow_instance.py`). Predicted: escalation **not** sent. Reported either way, with the history.
  - W2b.3 (firm): whichever happens, three runs agree (replay is deterministic on the same history).

### W4: an activity that ran twice

The worker is SIGKILLed while billing holds the reply to `issue_refund` after committing the refund. Billing's hold mode waits for the harness's release, or for the connection to close. The harness waits until billing reports the refund committed, kills the worker, and starts a new one. The server retries the activity after its 3 s Start-To-Close timeout.

- W4a: key built from recorded data; billing enforces keys.
- W4b: the same key; billing's key enforcement switched off.
- W4c: the activity builds its key with `uuid.uuid4()` per attempt (inside the activity); billing enforces keys.

Predictions:
- W4.1 (firm): in all three, billing receives 2 refund calls for case-1203, and the history shows the activity completed on attempt 2 (`ActivityTaskStarted` attempt = 2).
- W4.2 (firm): W4a: billing holds 1 refund, and the second call is answered as a repeat of the first. W4b: 2 refunds of 30000 for CH-7202. W4c: 2 refunds.
- W4.3 (firm): all three workflows complete `refunded`. The workflow believes in one refund in every arm; billing is the authority.
- W4.4 (timing): the time from the kill to billing's second call ≥ 3 s (the Start-To-Close timeout) and < 10 s.

### W5: a long activity, heartbeats and a crash halfway

`SummarizeHistory` runs 40 chunks, each a model call with 0.1 s latency, with heartbeat timeout 2 s and Start-To-Close 10 s. The model stand-in holds call 21 until the harness has SIGKILLed the worker, so 20 chunks completed. Then a new worker starts.

- W5a: the activity resumes from `heartbeat_details`.
- W5b: the activity heartbeats but ignores the details (restarts at chunk 0).
- W5c: no heartbeat timeout set (heartbeats still called).

Predictions:
- W5.1 (firm): W5b: model calls = 21 + 40 = 61, counting the held call 21, which never returned.
- W5.2 (**uncertain**): W5a resumes at a chunk between 1 and 20, not necessarily 20. The SDK throttles heartbeats to 0.8 × the heartbeat timeout (1.6 s here), so the last recorded progress can lag behind the last finished chunk. Predicted: resumes at a chunk < 20, so some chunks are paid for twice. Model calls = 21 + (40 − resume chunk). The resume chunk is reported per run; it is timing-dependent and outside the stable digest. The stable digest records only that 1 ≤ resume ≤ 20.
- W5.3 (firm): all three complete, with 40 notes.
- W5.4 (timing): the time from the kill to the retry's first model call is < 6 s in W5a and W5b (the heartbeat timeout notices) and ≥ 10 s in W5c (only Start-To-Close notices).

### W6: non-determinism in workflow code

`PromptProbe` variants. In each, the harness starts the workflow; for d–f it waits for the first activity to complete and the workflow to wait for `go`, kills the worker, changes the prompt version in the source from v3 to v4, starts a new worker, and sends `go`.

- W6a: workflow code calls `datetime.now()` to route the case.
- W6b: workflow code builds a key with `uuid.uuid4()`.
- W6c: workflow code reads the prompt version from a file with `Path.read_text()`.
- W6d: workflow code reads the prompt version from a SQLite file with `sqlite3`.
- W6e: the prompt version is read from a file when a pass-through module is imported (at worker start).
- W6f: the prompt version is resolved inside an activity (`resolve_prompt`), so it is recorded.
- Control: `workflow.now()` and `workflow.uuid4()`.

Predictions:
- W6.1 (firm, from the SDK source): a, b and c are refused by the sandbox at run time (`RestrictedWorkflowAccessError`). The workflow task fails, no activity is scheduled, and the workflow stays Running (not Failed). The article's "datetime.now() returns Wednesday's time" does not hold for this SDK with its default sandbox.
- W6.2 (firm, from the SDK source: `sqlite3` is not restricted): d starts normally on v3. After the change to v4, replay schedules `extract_payments` where the history has `summarize_case`: a non-determinism error. The workflow task keeps failing, and the workflow stays Running and doesn't reach the `go` step.
- W6.3 (firm): e behaves like d. A value read at import time isn't seen by the sandbox.
- W6.4 (firm): f completes after `go` on v3, with `summary-v3` in the recorded activity result, and no workflow task failure.
- W6.5 (firm): the control completes.

### W7: changing workflow code while cases are in flight

Code versions: v1; v2-unpatched (`fraud_check` activity before `issue_refund`); v2-patched (`if workflow.patched("fraud-check-before-refund")`).

Offline Replayer, on histories recorded from v1 in this run:
- W7a: W1's complete history on v1 → replays cleanly (control).
- W7b: W1's complete history on v2-unpatched → non-determinism error (firm).
- W7c: W1's complete history on v2-patched → replays cleanly (firm).

Live, with the v1 worker replaced by a v2 worker (kill v1 after the state is reached, start v2):
- W7d: case waiting for finance (before the refund) → v2-unpatched → approve.
  - Predicted (firm): **no** error. The history ends before the changed point, so `fraud_check` is simply the next new step. The old case runs `fraud_check` and completes. The article's "when one of them replays on the new code ... the replay no longer matches" applies only to cases past the changed point.
- W7e: the same with v2-patched.
  - Predicted: `patched` returns true (not replaying at that point), so the old case takes the **new** path and runs `fraud_check`. This is moderately firm, from the SDK docstring ("only return true if code should take the newer path which means this is either not replaying or is replaying and has seen this patch before"). "Started before the change" is not what `patched` tests.
- W7f: case waiting for settlement (refund issued) → v2-unpatched → `settled`.
  - Predicted (firm): non-determinism error, task failures, the case stays Running, and no confirmation is sent.
- W7g: the same with v2-patched.
  - Predicted (firm): the case continues on the old path (no `fraud_check` in its history) and completes `refunded`.

`TimeoutProbe`, offline Replayer on a history recorded with the first version against the second (the `go` signal arrives within the wait):
- W7h: `None` → 24 h: non-determinism error (firm: the SDK's `wait_condition` docstring).
- W7i: 24 h → `None`: non-determinism error (firm: "or the inverse").
- W7j: 24 h → 12 h: **uncertain**. Predicted: no error, because the timer's duration isn't compared on replay.

### W8: cancellation versus termination

Case past the refund, waiting for `settled`:
- W8a: `handle.cancel()`.
  - Predicted (firm): the settlement timer is cancelled, `hand_to_finance` runs with `refund_issued: true`, and comms records `cancelled_after_refund`. The status is Canceled.
  - Moderately firm: activities started after catching the cancellation run normally.
- W8b: `handle.terminate()`.
  - Predicted (firm): the status is Terminated, with no `hand_to_finance` and no outcome message.
  - In both arms, billing still holds 1 refund: the money has moved, and only W8a tells anyone.

`SummarizeHistory` cancelled after model call 10:
- W8c: with a heartbeat timeout.
  - Predicted (firm direction): the activity raises `CancelledError` at a heartbeat and stops, so model calls after the cancel request < 30.
  - The count is timing-dependent (heartbeat throttling) and outside the digest; the digest records "stopped early: yes".
- W8d: without a heartbeat timeout (heartbeat still called).
  - Predicted (firm, from the SDK README's rule): the activity is not told and runs all 40 chunks, so 30 calls after the cancel request.
  - The workflow itself is cancelled in both arms.

### W9: waits that end and signals that aren't approvals

- **W9a.** No decision ever arrives.
  - Predicted (firm): reminder, escalation, then after 168 h the customer email "expired"; the result is `expired`.
  - Billing holds 0 refunds. Model calls = 1 (the summary).
- **W9b.** Three arms. The point is a trust boundary: the dev server here runs with no authentication, so any process that can reach port 7470 can signal; a production deployment can restrict which clients connect, but that is not the same as deciding who may approve this refund. The demo does not claim every deployment is open.
  - (i) `sup-1` (support, limit $0) approves through the approval API.
    - Predicted (firm): 403, no `WorkflowExecutionSignaled` in the history, no refund.
  - (ii) A script signals `finance_decided` directly with the Temporal client (no approval API), with a made-up approval id, to a variant of v1 without `verify_approval` (v1-naive).
    - Predicted (firm): the server records the signal, and the workflow issues the refund (billing holds 1).
  - (iii) The same direct signal to v1, which verifies the approval.
    - Predicted (firm): the signal is recorded, `verify_approval` finds no such approval, the workflow records `approval_rejected` and keeps waiting, and billing holds 0 refunds.
    - Then a valid approval through the API → refund 1.

### W10: retry policies

`RetryProbe`, with Start-To-Close 2 s.

- **W10a:** the model always returns a summary without the amount, so validation raises `SummaryInvalid`. No `retry_policy` is passed, so the server default applies.
  - Observed for 20 s; then the harness terminates the probe (terminate is used here only as clean-up, and the article doesn't count it).
  - Predicted (firm): no `ActivityTaskFailed` in the history, the workflow is Running, and the pending activity's attempt count is ≥ 2. The default is unlimited attempts, from 1 s doubling.
  - Model calls in 20 s: 4 to 6 (timing gate).
- **W10b:** the same reply, with `maximum_attempts=3` and `non_retryable_error_types=["SummaryInvalid"]`.
  - Predicted (firm): 1 model call and 1 `ActivityTaskFailed`. The probe catches it, hands the case to a person (comms 1 message), and completes `handed_over`.
- **W10c** (positive control): the model answers 503 twice, then a valid summary, with `maximum_attempts=3`.
  - Predicted (firm): 3 model calls, completion, and `ActivityTaskStarted` attempt = 3.

## Which article claims each scenario tests

| Article claim | Scenario |
|---|---|
| A replay returns recorded model results; the model isn't asked again | W2a |
| Timers survive a worker that is down ("persisted ... even if your Worker ... is down") | W2a, W2b |
| Activities run at least once; keys are the receiver's job | W4 |
| Heartbeats save progress ("starts at chunk 141"), and notice a dead worker sooner | W5 |
| `datetime.now()`, `uuid4()` and prompt files break replay | W6 |
| Adding a step breaks open cases; `patched` keeps old ones on the old path | W7 |
| Adding a timeout to `wait_condition` is a nondeterministic change | W7h–j |
| Cancellation runs cleanup; termination doesn't | W8a/b |
| A running activity learns of cancellation only through heartbeats (Python) | W8c/d |
| Every wait needs an end; silence is not consent | W9a |
| The engine checks a signal's form, not the sender's authority | W9b |
| Default retries are unlimited; set non-retryable errors | W10 |

Durability doesn't make side effects exactly-once (W4); the article will say it in those words.

Article claims this demo does **not** test. They stay documented or general knowledge, and the article labels them so:
- history size limits and Continue-As-New (W11 was not selected);
- pin per run versus resolve per call for prompts and models (W12 was not selected; W6f shows only that a version resolved in an activity is recorded);
- an approval bound to an amount that later changes (W9c was not selected; `verify_approval` checks the charge and amount, but no scenario changes them);
- Worker Versioning, other engines, LangGraph durability modes, and the server surviving a restart (W3 was not selected).

## Run procedure and validity

`python run.py` runs every scenario in the order above, each against a fresh dev server (a new db file) and fresh stand-ins, and writes `runs/<UTC time>/`.

Only W1 and W2a let the 168 h customer-reply wait run out. In other scenarios that reach that wait, the harness sends `customer_replied` to end the case sooner. The case still ends `refunded`, and those scenarios' event sequences are not compared with W1's.

A run is **valid** only if:
1. `results/freeze-inputs.json` and `results/freeze.json` match (`run.py` refuses otherwise; `--dev` skips them and marks the run invalid);
2. the CLI binary's SHA-256 and `temporal --version` match `data/config.json`, and `temporalio.__version__` = 1.36.1 on Python 3.12.13;
3. the machine is on AC power (`pmset -g batt`), and the one-minute load average at the start is recorded (< 3 is expected);
4. the ports are free at the start;
5. no stand-in or approval process writes a traceback to stderr. The killed workers' stderr is excluded; the surviving workers' isn't, except for the expected workflow-task failure warnings in W6 and W7, which are counted and listed.

Ollama is not used, so the shared Ollama lock does not apply.

Every barrier is an observed event: a history event, a stand-in's committed row, or a stand-in's call count. It is never a fixed sleep. Each barrier has a 60 s limit, and a run that hits one is invalid.

## Results, digest and decision rule

- `runs/<t>/` (not committed): histories (JSON), stand-in databases, process logs, `observations.json` and `timing.json`.
- `report.py` checks every prediction and prints PASS/FAIL for each, then exits 1 on any FAIL among the firm predictions.
  - Uncertain predictions are printed as HELD or MISSED and don't change the exit code. They are reported in the README and the article as observations.
  - `report.py --negative-control` flips two firm predictions (W4.2 for W4a, and W9b(ii)) and must exit 1.
- The **stable digest** is the SHA-256 of a canonical JSON of each scenario's stable observations: results, statuses, counts in stand-ins, stable event-type sequences with workflow-task events removed, Replayer outcomes, the W2b branch, and the W5 range check. Timings and the W5/W8c exact counts are not part of it.
- Three reported runs. The evidence holds if all three are valid, all firm predictions pass in all three, and all three digests are identical. `compare.py` checks this.
- A firm prediction that fails is reported as FAIL with its history and discussed in the article. A run that fails validity is listed in `results/invalid-runs.txt` and not reported.
- The reported copies go to `results/`: reports, the digest comparison and one run's `observations.json`.

## What would change the article

- **W6.1:** the sentence about `datetime.now()` changes to what the SDK does.
- **W7d/e:** the paragraph on adding a step and on `patched` changes from "started before the change" to "had passed the changed point".
- **W5.2:** the heartbeat example ("starts at chunk 141") states the throttling lag.
- **W2b:** the article reports which way it went, with the history.
- Any firm FAIL changes the sentence it tests.
