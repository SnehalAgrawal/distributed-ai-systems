# Protocol

Written on 2026-11-29 before any code for this demo existed. `results/freeze-inputs.json` records the SHA-256 of this file, `data/config.json`, `data/documents.json` and `results/source-snapshot.json`, taken before the first line of code. `results/freeze.json` records the code's hashes, taken before the first reported run. Every run checks both. If anything here has to change after a freeze, a hashed `PROTOCOL-ADDENDUM-N.md` records the change and the README lists it under "Deviations". This file is not edited.

Development runs (single scenarios, and full runs used to debug the report code) are allowed before the code freeze. They are not reported.

The scenarios are the ten the user approved for Article #46 on 2026-11-29 (Q1–Q10). Q11 is the producer-side window the user asked to be made visible in the same approval. A prediction the results contradict is reported as FAIL and discussed. It is never adjusted after seeing the output.

**Nothing in this demo provides, or is described as providing, exactly-once execution.** A queue can redeliver a message. A worker can execute a job more than once. What the application can do is protect its stored result through idempotency and conditional state transitions. Results are reported in that form: "the job ran N times; the job record holds one result, produced by execution k."

## Question

#45's demo served the Analyze document pipeline (`extract → summarize → classify → entities → validate`) as a job API, with a worker that claimed jobs from the job table. That worker had no lease, no heartbeat and no redelivery: a dead worker left its job `running` forever.

This demo puts a queue between the API and the workers, and asks what happens when **message delivery** (the broker), **worker execution** (the worker processes) and **durable application state** (the job record) are three different things:

1. Jobs submitted without waiting, processed by one worker, then by several (Q1, Q2).
2. The visibility timeout is shorter than the work (Q3).
3. A worker dies mid-job, and when the message is acknowledged decides whether the job is redelivered or lost (Q4).
4. A worker stores the result and dies before acknowledging (Q5).
5. A worker is paused past its lease and then resumes, alive but no longer the owner (Q6).
6. A transient failure, a permanent failure, and a poison message (Q7, Q8, Q9).
7. No workers are running for a while (Q10).
8. The API dies between creating the job and sending its message (Q11).

## What is simulated, configured, measured, derived and documented

- **Simulated:**
  - **The model provider.** `standin.py`, copied from #45 and extended. A separate HTTP server process; each call sleeps for a configured time and returns scripted output; at most `model.concurrency_cap` calls run at once. It logs every call it receives. **Model-call counts in this demo come from this log: what the receiver saw.** New in this demo:
    - *Simulated sampling.* The summary text carries a short tag derived from the execution id (`run_id`), so two executions of one job return different results, the way a model's output can differ between two calls with the same input. The stored result therefore shows which execution produced it.
    - Three fault fixtures (`data/documents.json`): `rate-limited` answers its first call with `429` and `Retry-After: 1`; `oversized` (600 pages, over `model.context_limit_pages`) answers `400 context_length_exceeded`; `poison` returns a classify output with a label outside `model.allowed_labels` on every call. A rejected call takes `durations_s.rejected_call`.
  - **The queue.** `broker.py`: a deliberately simplified, SQS-like broker in its own process, with its own SQLite file (`queue.db`). **It is not an SQS emulator.** See "The broker: modelled, omitted, different".
- **Configured (test fixtures, not latency claims):** every step duration, document size, lease, heartbeat interval, receive limit, cap and window, in `data/config.json` and `data/documents.json`. **Step durations are fixtures chosen to make the behaviour visible, not measurements of model latency.**
- **Measured:** client-side response times, HTTP statuses, the job record (status, counters, transitions, deliveries), the broker's log (sends, receives, extends, deletes and refusals, dead-letter moves), the stand-in's call log, and worker logs. All event times are `time.monotonic()`, which on one machine is one clock for every process.
- **Derived:** expected call counts and timelines, computed from the configuration (below).
- **Documented (cited in the README and article, not tested here):** the behaviour of Amazon SQS and other brokers. Quotes were read on 2026-11-29 from the AWS pages listed under "Sources".

## Time scale

One demo second stands for ten article seconds, as in #45. The broker's 3 s visibility timeout stands for SQS's default ("The default visibility timeout for a queue is 30 seconds"). The `large` document's 7.85 s of work stands for about 80 s.

## Architecture and component responsibilities

```
                      (1) INSERT job row            (2) send {job_id}
  client ── POST /jobs ──► jobs API ─────────► jobs.db        ─────────► broker (queue.db)
         ◄─ 202 + Location                                                   │
  client ── GET /jobs/{id} ──► jobs API ◄── jobs.db ◄── worker processes ◄──┘ receive (lease, receipt)
                                                │         │  heartbeat: extend visibility
                                                │         │  delete (acknowledge) after the result is stored
                                                │         └──► model stand-in (call log)
                                                └◄── DLQ reconciler ◄── broker's dead-letter queue
```

Five processes, each started as an ordinary script on 127.0.0.1 (ports 8660–8662; the tests use free ports):

| Component | Owns | Does not know |
|---|---|---|
| `jobs_api.py` (from #45) | Accepting a request; the job id; the idempotency key (UNIQUE); admission (`queued + running ≥ jobs.queue_cap` → `429`); inserting the job row, then sending one message; the status endpoint; cancel | Which worker has the job; whether a message is in flight |
| `broker.py` (new) | Messages, visibility, receipts, receive counts, the redrive to the dead-letter queue | Job ids (to the broker the body is opaque), job status, results, error types, whether work succeeded |
| `worker.py` (rewritten) | Receiving; recording each delivery; deciding whether to execute; claiming the job (lease version); running the pipeline; the heartbeat; classifying failures; storing the outcome; acknowledging | Anything the broker hasn't told it about other workers |
| `reconciler.py` (new) | Reading the dead-letter queue and recording the outcome on the job | Why the message failed, beyond what the job record holds |
| `standin.py` (from #45) | Model calls | Jobs, queues |

### Broker versus application guarantees

| The broker guarantees (in this stand-in) | The application must provide |
|---|---|
| A sent message is stored in `queue.db` before `send` answers `200` | Creating the job row and sending the message are two writes to two stores; nothing makes them atomic (Q11) |
| A visible message is handed to one receiver, with a new receipt, and becomes invisible for the visibility timeout | Deciding whether this delivery should execute at all (it may be a redelivery of finished work) |
| **At most one receipt per message is current at a time.** While its lease holds, no other receiver gets the message. This is **stronger than SQS** (see below) | Making a second execution harmless when the lease has expired and a second receiver got the message |
| If the message isn't deleted before its lease expires, it becomes visible again, whether its worker is dead or only slow | Keeping the lease alive while the work runs (heartbeat), and stopping when it is lost |
| Extend and delete succeed only with the current receipt | Refusing a stale worker's *write to the job record*: the broker can only refuse its acknowledgement |
| Receives are counted per message; after `broker.max_receives` receives the message moves to the dead-letter queue instead of being delivered | Recording that move on the job (the reconciler); classifying failures so a permanent one never waits for the counter |
| The broker never inspects job status or results | Job status, results, retries' meaning, failure kinds |

## The broker: modelled, omitted, different

Modelled on SQS's documented behaviour (quotes read 2026-11-29):

- A visibility timeout per queue; the message "becomes visible again in the queue and can be retrieved by another consumer" if it isn't deleted before the timeout expires.
- A new receipt on every receive ("If you receive the same message more than once, you will get a different ReceiptHandle each time"). Delete with the receipt from the most recent receive.
- Extending visibility sets the timeout counting from the moment of the call, not added to what is left ("the 10 seconds begin to count from the time that you make the ChangeMessageVisibility call"). A heartbeat extends it periodically. Setting it to a smaller value (down to 0) makes the message available sooner; the worker uses this to delay a retry (Q7).
- A receive count per message, and a redrive policy: `max_receives` plays the role of `maxReceiveCount`, "the number of times a consumer can receive a message from a source queue before it is moved to a dead-letter queue."
- A dead-letter queue is an ordinary queue; the moved message carries its source receive count.

Omitted (not needed for these scenarios):

- The 12-hour maximum and its limit on extensions; message retention and expiry; long polling (workers poll every `worker.poll_s`); batch receive (one message per receive); FIFO queues, message groups, deduplication ids, fair queues; standard queues moving a message "to the back of the queue" after 3 receives when `maxReceiveCount` is greater than 3; redrive from the dead-letter queue back to the source; delivery delay on send.

Different from SQS, on purpose, and stated wherever a result depends on it:

1. **One current receipt while the lease holds.** SQS says of standard and FIFO queues: "there's no absolute guarantee that a message won't be delivered more than once during the visibility timeout period." Here, every duplicate execution comes from a lease that expired (or a worker that ignored a lost lease). Real SQS can add duplicates this demo never produces.
2. **A stale receipt is refused.** Delete and extend with a receipt that is no longer current answer `409 receipt_not_current`; on a message that is no longer in the queue, `404 message_not_found`. SQS documents that a delete with an old receipt handle "will succeed, but the message might not be deleted", and lists `MessageNotInflight` and `ReceiptHandleIsInvalid` for visibility changes without saying which applies to an old handle. The refusals make the stale worker's position visible in the log; a worker on SQS can't rely on them.
3. **When the move happens.** Here, a message that has been received `max_receives` times moves to the dead-letter queue on the next receive attempt that finds it visible. The SQS pages define `maxReceiveCount` without stating the exact moment of the move.
4. **Exact counts, one copy, one machine.** Receive counts are exact (SQS's attribute is `ApproximateReceiveCount`). No message has replicas, so the "server holding a copy may be unavailable" source of duplicates doesn't exist here.

## Job record

### States (#45's names, unchanged)

`queued → running → succeeded | failed | cancelled`, with `cancel_requested` between `running` and `cancelled`.

```
            POST /jobs
                │
                ▼
   ┌──────► queued ───────────── DELETE ────────────► cancelled
   │            │ claim (worker)                          ▲
   │            ▼                                         │ at the next call boundary
   │  ┌──►  running ── DELETE ──► cancel_requested ──────┘
   │  │       │ │ │
   │  │       │ │ └── success (conditional) ──────────► succeeded
   │  │       │ └──── permanent failure (conditional) ─► failed  (failure_kind = permanent)
   │  └───────┘ claim by a redelivery (lease expired): attempts + 1, lease_version + 1
   │            │
   └────────────┘ transient or unexpected failure (conditional): back to queued, last_error kept
   reconciler: queued | running → failed (failure_kind = dead_lettered) if not already terminal
```

Every transition is a row in a `transitions` table: job id, from, to, actor (api, worker name, reconciler), execution, lease version, time. A conditional transition that changes no row is recorded as **refused** in the worker's log and in its delivery record, and changes nothing.

### Counters: delivery is not execution

| Counter | Where | Counts |
|---|---|---|
| **Broker receives** | broker log; `receive_count` on the message | Times the broker handed the message out |
| **Deliveries** | `deliveries` table (one row per received message, written by the worker before anything else) | Times a worker got the message, and what it did with it (outcome below). Equal to broker receives unless a worker dies between receiving and recording |
| **Executions** (`attempts` on the job) | job row, incremented by each claim | Times the pipeline was started for this job |
| **Model calls** | stand-in log, by `run_id` = `<job_id>.e<execution>` | Paid calls, per execution |
| **Result writes** | worker log | Accepted and refused writes of a terminal outcome |

Delivery outcomes: `executed` (succeeded and stored), `already_done` (terminal job: acknowledged with no model call), `superseded` (stopped: the job's lease version changed or it left `running`), `lease_lost` (stopped: a heartbeat was refused), `write_refused` (the conditional final write changed no row), `retry_delayed` (transient: visibility set to the delay), `failed_unexpected` (unexpected: the message is left to come back when its lease expires), `failed_permanent`, `cancelled`, and no outcome when the worker died (inferred from a delivery row with no outcome).

### Lease version (conditional state transitions)

Each claim increments `lease_version` and the execution remembers its value. The worker writes step outputs, the final outcome, and any return to `queued` with `WHERE id = ? AND lease_version = ?`. Before every model call it re-reads the job: if the version changed, or the status is no longer `running`, it stops. The reconciler's move to `failed` also increments the version, so a still-running execution stops.

This is the application's own check on its own record. It does not protect other systems that a stale worker might call; that takes a fencing token the receiving system checks, which is #48's subject.

## The worker

`worker.py --name W --threads N [--ack late|early] [--consumer idempotent|naive] [--heartbeat on|off] [--crash-after-store]`. Defaults: `late`, `idempotent`, `on`. The `naive` and `early` settings and `--crash-after-store` exist to show failures; nothing else uses them.

For each received message:

1. Record the delivery (job id, worker, receipt, broker receive count).
2. `--ack early`: delete the message now (at-most-once: the contrast in Q4b).
3. **Idempotent consumer:** read the job. Terminal (`succeeded`, `failed`, `cancelled`) → delete the message, outcome `already_done`, no model call. Otherwise claim it: `attempts + 1`, `lease_version + 1`, status `running` (from `queued` or `running`), step rows of earlier executions cleared (a redelivered job starts again from `extract`; resuming from saved steps is #47's subject).
   **Naive consumer:** no check; claim unconditionally, from any status, including `succeeded`.
4. Heartbeat (`on`): a thread extends visibility to `worker.heartbeat_extend_to_s` every `worker.heartbeat_every_s`. A refused extend sets "lease lost".
5. Run the pipeline. Idempotent consumer: before every model call, stop if the lease is lost, the version changed, or the status left `running`. Naive: never stops.
6. Outcome. **There is no separate check before the final write: the conditional write is the check**, so a check and a write can't be separated by a race. A stale worker that has no calls left reaches the write and is refused there (Q6b).
   - **Success:** write `succeeded` and the result (idempotent: conditional on the version; naive: unconditional), **then** delete the message (`--ack late`). With `--crash-after-store`, the process exits right after the write, before the delete (once; a marker file prevents a second crash).
   - **Transient failure** (`429`, a 5xx after the pipeline's own retry, a call timeout): conditional `running → queued`, `last_error`, then set the message's visibility to the `Retry-After` the stand-in sent (or `worker.transient_default_delay_s`). Not deleted.
   - **Permanent failure** (any other 4xx): conditional `running → failed`, `failure_kind = permanent`, then delete.
   - **Unexpected failure** (anything else, including output that fails validation): conditional `running → queued`, `last_error`, and leave the message alone: it comes back when its lease expires, and the receive limit bounds how often.
   - **Stopped** (superseded or lease lost): touch nothing, don't delete, stop heartbeating.

## Failure classification

| Kind | Example here | Worker does | Broker sees | Job ends |
|---|---|---|---|---|
| Transient | `rate-limited`: `429`, `Retry-After: 1` | Back to `queued`, visibility set to the delay | A receive, a visibility change, a later receive | `succeeded` on a later execution, or `failed` (`dead_lettered`) after `max_receives` |
| Permanent | `oversized`: `400 context_length_exceeded` | `failed` (`permanent`), delete | One receive, one delete | `failed`, at once |
| Unexpected | `poison`: a classify label outside the allowed set | Back to `queued`, `last_error`; message left to expire | Receives until the limit, then a move to the dead-letter queue | `failed` (`dead_lettered`), via the reconciler |

## DLQ reconciliation

`reconciler.py` receives from the dead-letter queue. For each message:

1. Read the job id from the body.
2. Insert a `dead_letters` row keyed by message id (a redelivered dead-letter message adds nothing): job id, source receive count, the job's status at that moment, `last_error`, and the job's delivery history (deliveries and executions so far).
3. If the job isn't terminal: transition to `failed`, `failure_kind = dead_lettered`, `last_error` kept, `lease_version + 1`. If it is terminal (a job that succeeded although its message was dead-lettered, Q3a), leave it, and the row records that.
4. Then delete the dead-letter message (acknowledge after storing, again).

## Producer-side window (a known limitation, not fixed here)

`POST /jobs` inserts the job row in `jobs.db`, then sends the message to the broker. If the API process dies between the two, the job exists and no message does. A client retrying with the same `Idempotency-Key` gets `202` and the existing job's `Location` (the duplicate path sends nothing), so it is told about a job that will never run. The orphan also counts against admission. Q11 shows this. The fixes (a transactional outbox, as in #38; a sweeper that re-sends messages for old `queued` jobs; or re-sending on a duplicate submit, which the idempotent consumer makes safe) are documented, not built. If the send itself fails, the API marks the job `failed` (`failure_kind = enqueue_failed`) and answers `503` (unit-tested).

## The workload (configured)

As in #45: a document has `pages`, split into chunks of 10; one model call per step, one per chunk for summarize and entities; steps in order, calls one after another; a 5xx is retried once inside the pipeline. A `429` is not retried inside the pipeline: it ends the execution as a transient failure, and the retry happens through the queue (Q7).

| Document | Pages | Calls | Configured work time (demo s) | Fault |
|---|---|---|---|---|
| `small` | 4 | 4 | 0.79 | |
| `medium` | 30 | 8 | 2.05 | |
| `large` | 120 | 27 | 7.85 | |
| `rate-limited` | 30 | 1 rejected, then 8 | 0.02, then 2.05 | first call: `429`, `Retry-After: 1` |
| `oversized` | 600 | 1 | 0.02 | `extract`: `400 context_length_exceeded` |
| `poison` | 4 | 3 per execution | 0.59 per execution | `classify` output fails validation, every time |

`large` from the start of its first call, ignoring overhead: extract 0–1.30; summarize chunk k at 1.30 + 0.30 × (k − 1), to 4.90; classify 4.90–5.05; entities 5.05–7.45; validate 7.45–7.85. `medium`: extract 0–0.40; summarize 0.40–1.30; classify 1.30–1.45; entities chunks at 1.45, 1.65, 1.85, to 2.05.

Lease: a receive sets the message invisible for 3.0 s. With the heartbeat on, the first extension comes 1.0 s after the receive, and each sets 3.0 s from that moment, so a dead or paused worker's message becomes visible 3.0 s after its last accepted extension (or after its receive, if none).

## Scenarios and predictions

Every scenario (and every arm) starts fresh processes and fresh `jobs.db` and `queue.db`: stand-in, broker, jobs API, reconciler, and the workers named. Times are from the client's submit of the job in question. `tol` = `tolerances.time_s`. "Calls" are the stand-in's calls for that job's executions. "Lease expiry" for a worker is its last accepted extension (or its receive) + 3.0 s, read from the broker's log. A prediction "no call after X" means no call of that execution in the stand-in's log arrived later than X + `tolerances.clock_s`.

Boundary rule (from #45's deviations): where an exact count depends on which call is in flight at a lease boundary, the protocol predicts a property (no call after the boundary, fewer than a full run) and the count is measured.

### Q1: Many jobs, one worker (`medium` × 8; one worker, 2 threads)

The client submits 8 jobs back to back without waiting, then polls the last one every `Retry-After`.

- Every submit answers `202` within `tolerances.accept_s`, with `Location` and `Retry-After: 1`.
- All 8 end `succeeded`. Each: broker receives 1, deliveries 1, executions 1, calls 8, transitions exactly `queued → running → succeeded`. Total calls 64.
- Never more than 2 jobs `running` at once (from the transitions).
- The polled job's statuses appear in the order `queued`, `running`, `succeeded`, each at least once (it waits about 6 s in the queue and runs 2.05 s).
- At the end: source queue empty (visible 0, in flight 0), dead-letter queue empty.
- Measured: time to the last `succeeded` (derived reference: 4 rounds × 2.05 = 8.2 s); the queue's depth over time.

### Q2: Several workers (`medium` × 9)

- Q2a: three worker processes, 1 thread each. All 9 `succeeded`; each job: broker receives 1, executions 1, calls 8; total 72. Every worker executed at least one job. No message was ever delivered to two workers. The stand-in never held more than 3 calls at once, and none waited.
- Q2b: the same 9 jobs, one worker, 1 thread. All 9 `succeeded`, 72 calls.
- Q2a's time to the last `succeeded` is under half of Q2b's (derived: 6.15 s against 18.45 s).
- Measured: jobs per worker in Q2a; both completion times. Worker sizing against provider limits is #42's subject, not this one.

### Q3: The visibility timeout is shorter than the work (`large`; three workers, 1 thread each; visibility 3.0 s)

Derived timeline with no heartbeat: receive 1 at 0 (worker A); the lease expires at 3.0 and B receives (receive 2); at 6.0 C receives (receive 3); at 9.0 the message is visible again with 3 receives, so the next receive attempt moves it to the dead-letter queue. A full execution takes 7.85 s.

- **Q3a: naive consumer, no heartbeat.**
  - Broker receives 3, deliveries 3, **executions 3**, calls 81 (3 × 27), dead-letter moves 1.
  - A writes `succeeded` at about 7.9 s (T(large) ± tol), before the move at about 9.0 s. The reconciler finds the job `succeeded`, leaves it, and records `job_status_at_reconcile = succeeded`.
  - B and C also write: **3 accepted result writes, 3 different results.** The final result is C's (execution 3). The client keeps polling after the first `succeeded` (until 15 s) and sees `succeeded` with at least 2 different results.
  - **Acknowledgements accepted: 0.** A's delete is refused (`receipt_not_current`; C holds the current receipt); B's and C's are refused (`message_not_found`; the message is in the dead-letter queue).
  - The message was dead-lettered although the job succeeded three times.
- **Q3b: idempotent consumer, no heartbeat.**
  - Broker receives 3, deliveries 3, executions 3, dead-letter moves 1.
  - A stops when B's claim changes the version; B stops when C's does; C stops when the reconciler marks the job `failed`. No execution starts a call after it was superseded. Each execution makes fewer than 27 calls, and **all three together make fewer than 27** (derived: about 7 each).
  - Accepted result writes 0; final `failed`, `failure_kind = dead_lettered`; no result.
  - The careful consumer limits the waste, and still cannot finish a job whose lease is shorter than its work.
- **Q3c: idempotent consumer, heartbeat on.**
  - Broker receives 1, deliveries 1, executions 1, calls 27, `succeeded` at T(large) ± tol, acknowledgement accepted, dead-letter queue empty.
  - Measured: accepted extensions (derived: 7).

### Q4: A worker dies mid-job (`large`; workers W1 and W2, 1 thread each)

W1 starts first and claims the job; W2 starts after the claim. W1 is killed with SIGKILL at 2.4 s.

- **Q4a: acknowledge after storing, heartbeat on.**
  - W1's calls stop at the kill (none after it); fewer than 27.
  - Every poll between the kill and W2's claim answers `running`, with progress unchanged: the record can't tell a dead worker from a slow one.
  - W2 receives at W1's lease expiry ± tol (derived: about 5.0 s), claims (execution 2), and makes **27 calls: the calls W1 made are paid again.** Total calls = W1's calls + 27.
  - Final `succeeded` (result of execution 2) at W2's claim + T(large) ± tol; broker receives 2, deliveries 2, executions 2; one acknowledgement accepted (W2's); dead-letter queue empty.
- **Q4b: acknowledge on receipt, heartbeat off.**
  - W1 deletes the message on receipt; after the kill, the queue is empty (visible 0, in flight 0).
  - W2 receives nothing until 15 s. Broker receives 1, executions 1, W1's calls fewer than 27.
  - **The job is `running` on every poll until 15 s, progress unchanged after the kill, and nothing will ever change it.** The message was lost; the job is stuck.

### Q5: Stored, then died before acknowledging (`medium`; W1 with `--crash-after-store`, then W2)

W1 runs the job, stores `succeeded`, and exits before the delete. Its message becomes visible at its lease expiry.

- **Q5a: idempotent consumer.**
  - W2 receives at W1's lease expiry ± tol, finds `succeeded`, and acknowledges (accepted), outcome `already_done`, **with 0 model calls.**
  - **Broker receives 2, deliveries 2, executions 1**, calls 8. Transitions exactly `queued → running → succeeded`. The result hash at the end equals the hash W1 stored.
  - Another delivery, not another execution.
- **Q5b: naive consumer.**
  - W2 claims the finished job (`succeeded → running`), makes 8 calls, and writes again.
  - Broker receives 2, deliveries 2, **executions 2**, calls 16. Transitions `queued → running → succeeded → running → succeeded`. The final result differs from W1's (execution 2's). The client's polls saw `succeeded`, then `running`, then `succeeded`.

### Q6: Alive, but no longer the owner (W1, then W2; 1 thread each; heartbeat on)

W1 is paused with SIGSTOP (its heartbeat thread stops with it), so its lease expires and W2 claims the job. W1 is resumed with SIGCONT 1.0 s after W2's claim.

- **Q6a: idempotent, `large`, paused at 2.4 s (mid-summarize).**
  - W2 claims at W1's lease expiry ± tol (execution 2, version 2), before W1 resumes.
  - After resuming: W1's heartbeat is refused (`receipt_not_current`) and **W1 starts no model call** (it stops before its next one, outcome `superseded` or `lease_lost`, whichever check fires first; measured). W1 writes nothing to the job record and deletes nothing.
  - Final `succeeded` with execution 2's result; execution 2 made 27 calls; execution 1 fewer than 27; deliveries 2, executions 2.
- **Q6b: idempotent, `medium`, paused as soon as the stand-in has received W1's last call** (entities chunk 3), so that call is in flight.
  - After resuming, W1 receives that call's answer, starts no further call, and attempts its final write: **refused** (version 1 ≠ 2), outcome `write_refused`. W1 does not delete the message.
  - Execution 1 made 8 calls; execution 2 made 8; final `succeeded` with execution 2's result; one accepted result write; one acknowledgement accepted (W2's).
- **Q6c: naive, `medium`, the same pause and resume.**
  - After resuming, W1 writes `succeeded` with its result while W2 is still running (accepted). W1's delete is refused (`receipt_not_current`): **the broker refuses the stale worker's acknowledgement, but nothing refuses its write.**
  - W2 then writes its own result: 2 accepted result writes; the final result is execution 2's, and the client saw `succeeded` with execution 1's result first.

### Q7: Transient failure and a delayed retry (`rate-limited`; one worker)

- Execution 1: one call, answered `429`, `Retry-After: 1`. The job goes back to `queued` (`last_error` names the 429), delivery outcome `retry_delayed`. The worker sets the message's visibility to 1 s; no delete.
- Receive 2 arrives 1.0 ± tol after execution 1's failure. Execution 2 makes 8 calls and the job ends `succeeded`.
- Broker receives 2, deliveries 2, executions 2, calls 9 (1 rejected + 8). Transitions `queued → running → queued → running → succeeded`. The final view shows `attempts: 2` and the last error. Dead-letter queue empty.

### Q8: Permanent failure (`oversized`; one worker)

- One call, answered `400 context_length_exceeded`. The job ends `failed`, `failure_kind = permanent`, within 1 s of the submit; the message is deleted (accepted).
- Broker receives 1, deliveries 1, executions 1, calls 1. **No further receive in the following 5 s** (longer than the visibility timeout, so an undeleted message would have come back). Dead-letter queue empty. Transitions `queued → running → failed`.

### Q9: A poison message and the dead-letter queue (`poison`; one worker, heartbeat on)

Each execution makes 3 calls (extract, summarize, classify) and fails validation at about 0.6 s, before the first heartbeat, so its message comes back 3.0 s after each receive.

- **Q9a: `max_receives` = 3.**
  - Receives at about 0, 3.0 and 6.0 s; the move to the dead-letter queue at 9.0 ± tol.
  - Broker receives 3, deliveries 3, executions 3, calls 9; every delivery's outcome `failed_unexpected`.
  - The reconciler marks the job `failed`, `failure_kind = dead_lettered`, `last_error` (the validation error) kept; its `dead_letters` row records source receive count 3, deliveries 3, executions 3, status at reconcile `queued`. Both queues are empty at the end.
- **Q9b: no receive limit, watched for 13.5 s.**
  - Receives at about 0, 3, 6, 9 and 12 s: **5 receives, 5 executions, 15 calls**, and the job is still not terminal (`queued`) at 13.5 s. Dead-letter queue empty. Without a limit, the message keeps taking a worker, and paid calls, every 3 s.

### Q10: No workers for a while (`small`; workers start at 5 s)

The stack starts without workers. The client submits 14 jobs back to back.

- 12 × `202`, then 2 × `429` with `Retry-After: 1` (admission at `jobs.queue_cap` = 12; it counts `queued + running` job rows, an application limit, not the broker's). No job row and no message for the refused ones.
- At 5 s: all 12 jobs `queued` with `Retry-After`; source queue visible 12, in flight 0; the oldest message is at least 5.0 − tol s old; the stand-in received 0 calls.
- Two workers (1 thread each) start at 5 s. All 12 end `succeeded`; each: broker receives 1, executions 1, calls 4; total 48.
- Measured: the longest queue wait; the drain time (derived reference: 6 rounds × 0.79 = 4.74 s).

### Q11: The producer-side window (`small`; one worker; the API with a one-time crash between the job row and the send)

- The client's first submit, with `Idempotency-Key` K, gets **no HTTP response** (connection error): the API inserted the job row and exited before sending.
- The API restarts normally. The client retries with K: `202`, `duplicate: true`, the same job id.
- For 6 s: the job is `queued` on every poll; the broker's log has 0 sends and 0 receives for it; the stand-in 0 calls; the worker 0 deliveries. **The client holds a `202` for a job that will never run.**
- The client then submits the same document without a key: a new job, `202`, `succeeded`, 4 calls. The orphan is still `queued` and still counts against admission (active jobs 1 after the new job finishes).

### Unit and contract tests (not reported scenarios)

`test_demo.py` covers: submission (`202`, `Location`, `Retry-After`, job row, one message); the idempotency key (duplicate, `422` on a different body); admission `429`; a failed send (`503`, `failed` with `enqueue_failed`); the broker's receive, lease expiry and redelivery, receipt checks on extend and delete (`409`/`404`), visibility set to a delay, receive count and the move to the dead-letter queue, no redrive with no limit; two receivers polling at once never holding the same message while its lease holds; a worker consuming and storing a result, then acknowledging; several jobs; several workers; a transient failure scheduling a retry; a permanent failure deleting the message; an unexpected failure leaving it; the idempotent consumer acknowledging a redelivery of a finished job with 0 calls; a refused conditional write with a stale version; stop before the next call when the version changes; status transitions recorded; no calls while no worker runs; the reconciler (non-terminal → `failed`, terminal left alone, a redelivered dead-letter message adds nothing); cancel of a queued job (the worker acknowledges it without executing); the producer window.

## Expected model calls and executions, summary

| Arm | Broker receives | Executions | Calls | Accepted result writes | Final |
|---|---|---|---|---|---|
| Q1 (each of 8) | 1 | 1 | 8 | 1 | succeeded |
| Q2a, Q2b (each of 9) | 1 | 1 | 8 | 1 | succeeded |
| Q3a naive, no heartbeat | 3 | 3 | 81 | 3 | succeeded (execution 3's result), message dead-lettered |
| Q3b idempotent, no heartbeat | 3 | 3 | < 27 in total | 0 | failed, dead_lettered |
| Q3c heartbeat | 1 | 1 | 27 | 1 | succeeded |
| Q4a ack late | 2 | 2 | W1's (< 27) + 27 | 1 | succeeded |
| Q4b ack early | 1 | 1 | < 27 | 0 | running (stuck) |
| Q5a idempotent | 2 | 1 | 8 | 1 | succeeded (W1's result) |
| Q5b naive | 2 | 2 | 16 | 2 | succeeded (execution 2's result) |
| Q6a idempotent | 2 | 2 | execution 1 (< 27) + 27 | 1 | succeeded (execution 2's) |
| Q6b idempotent | 2 | 2 | 8 + 8 | 1 (1 refused) | succeeded (execution 2's) |
| Q6c naive | 2 | 2 | 8 + 8 | 2 | succeeded (execution 2's, after execution 1's) |
| Q7 | 2 | 2 | 9 | 1 | succeeded |
| Q8 | 1 | 1 | 1 | 1 | failed, permanent |
| Q9a | 3 | 3 | 9 | 0 (reconciler) | failed, dead_lettered |
| Q9b (13.5 s) | 5 | 5 | 15 | 0 | queued, still circulating |
| Q10 (each of 12) | 1 | 1 | 4 | 1 | succeeded |
| Q11 orphan | 0 | 0 | 0 | 0 | queued forever |

## Calibration

Before the scenarios, the run measures the median overshoot of 20 sleeps of 50 ms. It must be under `tolerances.sleep_overshoot_s` (10 ms, the value #45 adopted in its addendum after macOS 26.7.3 measured 3.6–5.0 ms); otherwise the run stops. Reported runs are on AC power, after the load average has fallen below 3, and not while another session runs a timed demo or a model.

## Negative control

`report.py --negative-control` changes two expectations on purpose: Q5a expects 16 calls (a second execution), and Q4b expects the job to end `succeeded`. It must report FAIL and exit 1.

## Repeats

Three full runs. `compare.py` checks that the stable section (statuses, counts, transitions, delivery outcomes, which execution's result was stored, refusals) is identical across the three, and reports the range of each timing.

## Sources (read 2026-11-29; no page showed a last-updated date)

- Amazon SQS visibility timeout: https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html
- ReceiveMessage: https://docs.aws.amazon.com/AWSSimpleQueueService/latest/APIReference/API_ReceiveMessage.html
- DeleteMessage: https://docs.aws.amazon.com/AWSSimpleQueueService/latest/APIReference/API_DeleteMessage.html
- ChangeMessageVisibility: https://docs.aws.amazon.com/AWSSimpleQueueService/latest/APIReference/API_ChangeMessageVisibility.html
- Dead-letter queues: https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-dead-letter-queues.html
- At-least-once delivery: https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/standard-queues-at-least-once-delivery.html
