# 04-queues-and-workers-for-ai-workloads

The demo for the article [Queues and Workers for AI Workloads](https://snehalagrawal.com/articles/queues-and-workers-for-ai-workloads/) (#46 in the series).

[03-synchronous-vs-asynchronous-ai-workflows](../03-synchronous-vs-asynchronous-ai-workflows/) (#45) served the **Analyze document** pipeline (`extract → summarize → classify → entities → validate`) as a job API with a worker that claimed jobs straight from the job table, with no lease. When that worker died, its job stayed `running` forever. This demo puts a queue between the API and the workers and asks what happens when three things are no longer the same:
- **message delivery**: the broker;
- **worker execution**: the worker processes;
- **durable application state**: the job record.

**An asynchronous API is not yet a reliable background-processing architecture.** In this demo:
- a message can be delivered more than once;
- a job can run more than once;
- a worker can be alive and still no longer own its job;
- a message can be lost by acknowledging too early;
- a job can be told "accepted" and never run.
- a cancel can be lost when the worker that should carry it out is gone (Q12 shows the fix).

What the application *can* do is protect its stored result, through idempotency and conditional state transitions. **Nothing here provides, or claims, exactly-once execution.** Results are stated as "the job ran N times; the job record holds one result, produced by execution k."

This is an educational example. The support product, its documents and the pipeline are fictional, and nothing here is a production implementation.

**The model and the queue are stand-ins.**
- **Model:** step durations are configured test fixtures, not measurements or claims about model latency.
- **Broker:** a deliberately simplified, SQS-like queue, **not an SQS emulator** (see "The broker: modelled, omitted, different").

Counts are what the demo is for: deliveries, executions, model calls, writes, states. Timings describe this machine running these fixtures.

Python 3.10 or later, standard library only (`http.server`, `sqlite3`, `subprocess`, `unittest`). No model, no API key, no network beyond 127.0.0.1. Ports 8660–8662 must be free.

## Run it

```bash
cd python
python -m unittest test_demo.py        # 37 unit and HTTP-contract tests, about 35 seconds
python run.py                          # Q1–Q12 once, about 3 minutes 25 seconds; writes runs/<UTC time>/observations.json
python report.py ../runs/<UTC time>    # checks every prediction in PROTOCOL.md; writes report.txt next to it
python compare.py ../runs/<a> ../runs/<b> ../runs/<c>   # three runs: identical stable sections? ranges of timings
python run_article_snippet.py            # the article's "Idempotent Consumers" snippet, four cases; writes results/article-snippet.txt
python report.py ../runs/<c> --negative-control          # two expectations changed on purpose: must FAIL and exit 1
```

`python run.py --only Q6` runs one scenario, and `--dev` skips the calibration gate; both mark the run as not reportable.

### By hand

Every process is an ordinary script. Start them in five terminals (or with `&`):

```bash
python standin.py                                   # the model stand-in, :8660
python broker.py --db /tmp/queue.db --log /tmp/broker.jsonl    # the queue, :8661
python jobs_api.py --db /tmp/jobs.db                # the API, :8662
python reconciler.py --db /tmp/jobs.db              # reads the dead-letter queue
python worker.py --name W1 --db /tmp/jobs.db --threads 2   # add more: --name W2, W3 ...
```

Submit jobs and inspect them:

```bash
curl -si -X POST localhost:8662/jobs -d '{"document_id":"medium"}'   # 202, Location, Retry-After
curl -s localhost:8662/jobs/<id>                                      # status, progress, deliveries, attempts, ...
curl -s localhost:8661/queues/analyze/stats                           # visible, in flight, oldest message age
curl -s localhost:8661/queues/analyze-dlq/stats                       # the dead-letter queue
sqlite3 /tmp/jobs.db "select * from transitions"                       # every status change, and who made it
sqlite3 /tmp/jobs.db "select * from deliveries"                        # every message a worker received, and what it did
```

Failure scenarios by hand:

| To see | Do |
|---|---|
| A transient failure and a delayed retry (Q7) | submit `rate-limited` |
| A permanent failure (Q8) | submit `oversized` |
| A poison message and the dead-letter queue (Q9) | submit `poison`; restart the broker with `--max-receives 0` to see it circulate without a limit |
| A lease shorter than the work (Q3) | start three workers with `--heartbeat off`, submit `large` (add `--consumer naive` for Q3a) |
| A worker killed mid-job (Q4) | submit `large`, `kill -9` the worker that claimed it, keep another running; start that worker with `--ack early --heartbeat off` to see the message lost instead (with the heartbeat on, `--ack early` stops its own job at the first heartbeat, `lease_lost`, because the message it would extend is already gone) |
| Stored, then died before acknowledging (Q5) | start W1 with `--crash-after-store`, then W2; submit `medium` |
| A stale worker (Q6) | submit `large`, `kill -STOP` the worker that claimed it, wait for another worker to claim the job, then `kill -CONT` |
| No workers (Q10) | submit jobs with no worker running, watch the queue's stats, then start one |
| The producer window (Q11) | start the API with `--crash-after-insert-once /tmp/marker`, submit with an `Idempotency-Key`, restart it, submit again |
| Cancelling a running job (Q12) | submit `large`, then `curl -X DELETE localhost:8662/jobs/<id>`; or `kill -STOP` the worker that claimed it first, `DELETE`, and `kill -9` it (or `kill -CONT` it after another worker has received the message) |

## Relationship with #45

| | #45 (`03-…`) | #46 (this demo) |
|---|---|---|
| Hand-off from API to worker | the worker claims the oldest `queued` row from the job table | the API sends a message to a separate broker; the worker receives it |
| Who notices a dead worker | nobody: the job stays `running` | the broker, when the message's lease expires: it is delivered again |
| Ownership of a running job | permanent | a lease on the message (visibility timeout, heartbeat) and a lease version on the job record |
| Failure handling | a step failure ends the job | transient → delayed retry through the queue; permanent → fail at once; unexpected → redelivered until the receive limit, then the dead-letter queue and the reconciler |
| Same | the documents, the pipeline, the call plan, #45's job states (`queued → running → succeeded \| failed \| cancelled`), `202` + `Location` + `Retry-After`, the idempotency key, admission (`429`) | |

Six files started as copies of #45's code freeze v2:
- `common`, `pipeline`, `standin`, `store`, `jobs_api` and `worker`;
- their SHA-256 hashes are in `results/source-snapshot.json`.

Before this demo's code freeze, they were re-diffed against #45's final code freeze (v3), and its one relevant fix was ported (`results/source-rediff.json`). The `03` folder itself is unchanged by this demo.

## Architecture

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

| Component | Owns | Does not know |
|---|---|---|
| `jobs_api.py` | Accepting a request; the job id; the idempotency key; admission (`queued + running ≥ 12` → `429`); inserting the job row, then sending one message; status; cancel | Which worker has the job; whether a message is in flight |
| `broker.py` | Messages, visibility, receipts, receive counts, the move to the dead-letter queue | Job ids (the body is opaque), job status, results, error types, whether work succeeded |
| `worker.py` | Recording each delivery; deciding whether to execute; claiming the job (lease version); running the pipeline; the heartbeat; classifying failures; storing the outcome; acknowledging | What other workers are doing, beyond what the broker and the job record tell it |
| `reconciler.py` | Reading the dead-letter queue and recording the outcome on the job | Why the message failed, beyond what the job record holds |
| `standin.py` | Model calls, and the call log every count comes from | Jobs, queues |

| The broker guarantees (in this stand-in) | The application has to provide |
|---|---|
| A sent message is stored before `send` answers | Creating the job row and sending the message are two writes to two stores; nothing makes them atomic (Q11) |
| A visible message goes to one receiver, with a new receipt, and is hidden for the visibility timeout | Deciding whether this delivery should execute at all |
| **One current receipt per message while its lease holds** (stronger than SQS) | Making a second execution harmless when the lease has expired |
| A message not deleted in time becomes visible again, whether its worker is dead or only slow | Keeping the lease alive while the work runs, and stopping when it is lost |
| Extend and delete succeed only with the current receipt | Refusing a stale worker's *write to the job record*: the broker can only refuse its acknowledgement |
| After 3 receives, the message moves to the dead-letter queue | Recording that on the job (the reconciler), and classifying failures so a permanent one never waits for the counter |

### Request and processing lifecycle

1. `POST /jobs`: the job row is inserted as `queued` (transition by `api`), then the message is sent, then `202`.
2. A worker receives the message: the broker hides it for 3 s and issues a receipt. The worker records the delivery.
3. **Idempotent consumer:**
   - a terminal job → acknowledge, no model call (`already_done`);
   - otherwise **claim**: `attempts + 1`, `lease_version + 1`, `running`.
4. The heartbeat extends the visibility to 3 s every 1 s. Before every model call, the worker stops if its heartbeat was refused, the job's lease version is no longer its own, or the job left `running`.
5. Success → `succeeded` with the result, written only if the lease version is still its own, **then** the delete (acknowledgement).
   - Transient failure → back to `queued`, and the message's visibility set to the provider's `Retry-After`.
   - Permanent failure → `failed` (`permanent`) and the delete.
   - Unexpected failure → back to `queued`; the message comes back when its lease expires.
   - A transient or unexpected failure of a job whose cancel was requested during the call → `cancelled` and the delete, not back to `queued` (addendum 2).
   - `DELETE /jobs/{id}` on a running job sets `cancel_requested`; the owner stops before its next call and writes `cancelled`. If the owner is gone (dead, or paused past its lease), the worker that receives the redelivered message finds the claim refused and finishes the cancel itself (addendum 2). A cancel during the last call loses to the result: the job ends `succeeded`.
6. After 3 receives, the broker moves the message to the dead-letter queue. The reconciler marks a non-terminal job `failed` (`dead_lettered`) and keeps its last error and delivery history; it leaves a terminal job alone.

States are #45's: `queued → running → succeeded | failed | cancelled` (with `cancel_requested`). `running → running` happens when a redelivered message is claimed; `running → queued` happens for a retry. Every change is a row in `transitions`.

**Delivery is not execution.** These are separate counters:
- broker receives (the broker's log);
- deliveries (the `deliveries` table);
- executions (`attempts`);
- model calls (the stand-in's log, by `run_id` = `<job>.e<execution>`);
- result writes, accepted or refused (the `writes` table).

### The broker: modelled, omitted, different

The SQS documentation was read on 2026-11-29; the pages are listed in `PROTOCOL.md`.

- **Modelled:**
  - a per-queue visibility timeout, after which an undeleted message "becomes visible again in the queue and can be retrieved by another consumer";
  - a new receipt on every receive;
  - extending visibility counts from the moment of the call;
  - shortening it (down to 0) to make a message available sooner;
  - a receive count, and a redrive to a dead-letter queue after `max_receives` (the role of `maxReceiveCount`).
- **Omitted:**
  - the 12-hour limit; message retention;
  - long polling (workers poll every 50 ms); batch receive;
  - FIFO queues, groups and deduplication; fair queues;
  - standard queues moving a message "to the back of the queue" after 3 receives;
  - redrive from the dead-letter queue back to the source; delivery delay on send.
- **Different, on purpose:**
  1. **One current receipt while the lease holds.** SQS: "there's no absolute guarantee that a message won't be delivered more than once during the visibility timeout period." Every duplicate here comes from an expired lease (or a worker ignoring a lost one). Real SQS can add more.
  2. **A stale receipt is refused** (`409 receipt_not_current`; `404 message_not_found` once the message has gone). SQS: with an old receipt handle a delete "will succeed, but the message might not be deleted." The refusals make the stale worker visible in the log; a worker on SQS can't rely on them. Here a receipt stays current until the next receive, even after its lease has expired.
  3. **When the move happens:** on the receive attempt that finds a message already received 3 times. The SQS pages don't state the exact moment.
  4. **Exact counts, one copy, one machine.** SQS's attribute is `ApproximateReceiveCount`, and its "server holding a copy may be unavailable" source of duplicates doesn't exist here.

## Time scale and configuration

One demo second stands for ten article seconds, as in #45. The 3 s visibility timeout stands for SQS's 30 s default.

| Setting (`data/config.json`) | Value |
|---|---|
| `broker.visibility_timeout_s` | 3.0 |
| `broker.max_receives` | 3 (`--max-receives 0`: no dead-letter queue) |
| `worker.heartbeat_every_s` / `heartbeat_extend_to_s` | 1.0 / 3.0 |
| `worker.poll_s` | 0.05 |
| `worker.transient_default_delay_s` | 1.0 (used when the provider sends no `Retry-After`) |
| `jobs.queue_cap` | 12 queued + running jobs |
| `model.concurrency_cap` | 4 calls at once in the stand-in |

| Document | Pages | Calls | Configured work time (demo s) | Fault |
|---|---|---|---|---|
| `small` | 4 | 4 | 0.79 | |
| `medium` | 30 | 8 | 2.05 | |
| `large` | 120 | 27 | 7.85 | |
| `rate-limited` | 30 | 1 rejected, then 8 | 0.02, then 2.05 | first call: `429`, `Retry-After: 1` |
| `oversized` | 600 | 1 | 0.02 | `400 context_length_exceeded` |
| `poison` | 4 | 3 per execution | 0.59 per execution | classify output fails validation, every time |

The stand-in adds a sample tag, derived from the execution id, to each summary. Two executions of one job therefore return different results, standing in for a model's output varying between calls. That tag is how the demo shows which execution's result is stored.

## What is where

| Path | What it is |
|---|---|
| `PROTOCOL.md` | The question, the architecture, every scenario and prediction, written and frozen before any code |
| `data/config.json`, `data/documents.json` | Every configured value, and the fictional documents |
| `python/broker.py` | The broker: send, receive (lease and receipt), visibility, delete, stats, the dead-letter move; its own SQLite file |
| `python/worker.py` | The worker: delivery record, idempotent check, claim, heartbeat, stop before each call, failure classes, store then acknowledge. `--consumer naive`, `--ack early`, `--crash-after-store` exist to show failures |
| `python/reconciler.py` | The DLQ reconciler |
| `python/store.py` | The job record: jobs, steps, transitions, deliveries, writes, dead_letters; conditional transitions by lease version |
| `python/jobs_api.py` | `POST /jobs`, `GET /jobs/{id}`, `DELETE /jobs/{id}`; `--crash-after-insert-once` for Q11 |
| `python/pipeline.py`, `python/standin.py`, `python/common.py` | The pipeline and the model stand-in, from #45, extended (see each file's docstring) |
| `python/scenarios.py`, `run.py`, `report.py`, `compare.py`, `freeze.py` | Q1–Q12, and run, check, compare, freeze |
| `python/test_demo.py` | 37 unit and contract tests |
| `python/article_snippet.py`, `python/run_article_snippet.py`, `results/article-snippet.txt` | The article's "Idempotent Consumers" snippet, verbatim; the harness that runs its four cases; its output |
| `PROTOCOL-ADDENDUM-1.md`, `PROTOCOL-ADDENDUM-2.md` | The `compare.py` fix after the first runs; the review's defects, their fixes, the new tests and Q12, written and hashed before the fixes (see Deviations) |
| `results/freeze-inputs.json` | Input freeze v3: SHA-256 of `PROTOCOL.md`, `data/`, `results/source-snapshot.json` and both addenda (07:36:56 UTC). Earlier: `freeze-inputs-v1.json` (06:03:35 UTC, before any code) and `freeze-inputs-v2.json` (06:48:12 UTC, adds addendum 1) |
| `results/source-snapshot.json`, `results/source-rediff.json` | #45's files this demo started from, and the re-diff against #45's final code before the code freeze |
| `results/freeze.json` | Code freeze v3: SHA-256 of the 16 code files, 07:49:49 UTC, before the v3 reported runs |
| `results/v1/` | Everything from the first reported runs, unchanged: code freezes v1 (06:24:53 UTC, under which those runs were made) and v2 (06:48:34 UTC, only `compare.py` differs), the three reports, `compare.txt`, the negative control, run 1's observations |
| `results/report-run1.txt` … `report-run3.txt`, `compare.txt`, `negative-control.txt`, `observations-run1.json` | The three reported runs, their comparison, the negative control, and run 1's raw observations |

## Results

### Setup

Three full runs under code freeze v3 on 2026-11-29, 07:58:56 to 08:09:09 UTC, each 3 minutes 24 seconds:
- Python 3.12.13, SQLite 3.51.0, standard library only;
- macOS 26.7.3 (25G342) on an Apple M4 Pro, on AC power, with other programs running (one-minute load average 2.03, 2.33 and 2.04 at the start of each run);
- the runs started after 60 s with no other session's demo run, and the other sessions held their runs and Ollama work until the runs were done;
- median overshoot of a 50 ms sleep: 8.5, 9.51 and 2.79 ms. The gate is 10 ms, so run 2 passed it with little to spare (see "Reading the results");
- the stand-in, the broker, the API, the reconciler and the workers as separate processes on 127.0.0.1:8660–8662.

**All three runs: 229/229 checks passed.**
- Every scenario's stable section (statuses, counts, transitions, delivery outcomes, which execution's result was stored, refusals) was identical in all three (`results/compare.txt`).
- Q1–Q11's stable sections are also identical to the first reported runs' (`results/v1/`, 191/191 each, before the review's fixes).
- The negative control failed its two altered checks and exited 1 (`results/negative-control.txt`).

### What happened

Times are demo seconds after the job's submit, the range across the three runs. Multiply by ten for the article's scale. "Receives / executions / calls" are the broker's receives, the job's executions, and the stand-in's model calls.

| Scenario | Receives / executions / calls | What happened |
|---|---|---|
| Q1: 8 `medium` jobs, one worker with 2 threads | 1 / 1 / 8 each, 64 in total | All 8 `202`s within 0.017 s; never more than 2 running; the last job's client saw `queued`, `running`, `succeeded`; last job done at 8.51–8.59 s (derived 8.2) |
| Q2a: 9 jobs, three worker processes | 1 / 1 / 8 each | 3 jobs per worker; all done at 6.37–6.48 s |
| Q2b: the same, one worker | 1 / 1 / 8 each | all done at 18.99–19.28 s (derived 18.45) |
| Q3a: `large`, 3 s lease, no heartbeat, naive consumer | 3 / **3 / 81** | Receives at 0.04–0.06, 3.06–3.09 and 6.08–6.13 s. The first execution wrote `succeeded` at 8.06–8.17 s. The message was dead-lettered at 9.11–9.18 s; the reconciler found the job `succeeded` and left it. The second and third executions then wrote their own results: **3 accepted writes, 3 different results**, and the client saw execution 1's, 2's and 3's in turn. **0 acknowledgements accepted** (1 `receipt_not_current`, 2 `message_not_found`) |
| Q3b: the same, idempotent consumer | 3 / 3 / **21** (7 + 7 + 7) | Each execution stopped before its next call once the next claim superseded it (0 calls after); dead-lettered at 9.11–9.16 s; `failed`, `dead_lettered`, **no result** |
| Q3c: the same, with the heartbeat | **1 / 1 / 27** | `succeeded` at 8.05–8.16 s; 7–8 extensions; acknowledged |
| Q4a: W1 killed at 2.4 s, acknowledge after storing | 2 / 2 / 5 + 27 | Every poll between the kill and W2's claim answered `running`, with progress unchanged. W1's lease expired at 5.06–5.07 s and W2 received the message 0.02–0.04 s later. **W1's 5 calls were paid for again.** `succeeded` 8.00–8.16 s after W2's claim |
| Q4b: the same, acknowledge on receipt | 1 / 1 / 5 | After the kill the queue was empty (0 visible, 0 in flight); W2 received nothing; **`running` on every poll until 15 s, and nothing will change it** |
| Q5a: stored, then died before acknowledging; idempotent | **2 / 1 / 8** | W1's lease expired 2.89–2.91 s after its result was written (the crash follows the write). W2 received the message 0.006–0.016 s after that expiry, found `succeeded`, acknowledged it with **0 model calls**; the result is still W1's |
| Q5b: the same, naive | 2 / 2 / 16 | W2 claimed the finished job (`succeeded → running`), ran it again and overwrote the result; the client saw `succeeded`, `running`, `succeeded` |
| Q6a: W1 paused at 2.4 s (`large`), idempotent | 2 / 2 / 5 + 27 | W2 received the message 0.03–0.06 s after W1's lease expired. On resuming, W1's heartbeat was refused (`receipt_not_current`) and it stopped (`superseded`) **without starting another call**; it wrote and deleted nothing |
| Q6b: W1 paused during its last call (`medium`), idempotent | 2 / 2 / 8 + 8 | On resuming, W1 got that call's answer and attempted its final write: **refused** (lease version 1, the job's was 2). W2's result is stored; W1 deleted nothing |
| Q6c: the same, naive | 2 / 2 / 8 + 8 | W1's write was **accepted**, and its delete refused (`receipt_not_current`): **the broker refused the stale worker's acknowledgement, but nothing refused its write.** The client saw execution 1's result, then execution 2's, which replaced it 1.08–1.12 s after W1's write |
| Q7: `rate-limited` | 2 / 2 / 9 | `429` → back to `queued`, visibility set to 1 s; receive 2 came 1.01–1.04 s after the failure; `succeeded` at 3.21–3.23 s, `attempts: 2`, the 429 kept as `last_error` |
| Q8: `oversized` | 1 / 1 / 1 | `400 context_length_exceeded` → `failed` (`permanent`) at 0.07–0.08 s, acknowledged; no further receive in 5 s |
| Q9a: `poison`, at most 3 receives | 3 / 3 / 9 | Receives about 3 s apart; dead-lettered at 9.10–9.15 s; the reconciler marked the job `failed` (`dead_lettered`), kept the validation error, and recorded 3 receives, 3 deliveries, 3 executions, status `queued` at that moment |
| Q9b: `poison`, no limit | **5 / 5 / 15** in 13.5 s | One receive and three paid calls every 3 s, and still `queued` at the end |
| Q10: 14 submits, no worker for 5 s | 1 / 1 / 4 each, 48 in total | 12 × `202`, then 2 × `429`. At 5 s: 12 visible, 0 in flight, every job `queued`, 0 calls, the oldest message 5.0 s old. After two workers started, all 12 were done in 5.03–5.13 s; the longest wait in the queue was 9.20–9.29 s |
| Q11: the API dies between the job row and the message | orphan: 0 / 0 / 0 | The first submit got no response (the connection closed). The retry with the same key: `202`, `duplicate: true`, the same job. For 6 s the job stayed `queued`, with no broker event, no delivery and no call. A new job without a key ran normally; **the orphan still counts against admission** |
| Q12a: `large`, cancelled 1 s after W1's claim | 1 / 1 / 1 | `DELETE` → `202`, `cancel_requested`. W1 stopped before its next call and wrote `cancelled`; outcome `cancelled`; message deleted; 0 active jobs |
| Q12b: W1 paused, cancelled, then killed | 2 / 1 / 1 | W2 received the message 0.05 s after W1's lease expired, found its claim refused because the job was `cancel_requested`, and **finished the cancel itself** (`cancelled`, written by W2) with **0 model calls**; both queues empty, 0 active jobs. Under the first code, this job stayed `cancel_requested` for good (addendum 2, D1) |
| Q12c: W1 paused, cancelled, W2 finished the cancel, then W1 resumed | 2 / 1 / 1 | As Q12b, W2 received the message 0.02–0.04 s after W1's lease expired and wrote `cancelled`. On resuming, W1 stopped (`superseded`) and started no call, wrote nothing to the job and no step |

### Reading the results

- **Delivery is not execution (Q5a).** Two deliveries, one execution, no extra model call. The broker can't tell this case apart from a crash before storing. Only the job record can.
- **No consumer design fixes a lease that is shorter than the work (Q3).**
  - The naive consumer paid for three full runs and stored three different results. None of its acknowledgements was accepted, and the message was dead-lettered after the job had succeeded.
  - The idempotent consumer cut the waste to 21 calls, under one full run, but finished nothing.
  - Only the heartbeat, which keeps the lease as long as the work, gave one execution.
  - At the article's scale, that is a 30-second visibility timeout against an 80-second job.
- **When to acknowledge decides between "again" and "never" (Q4).** After storing: the job ran again from the start, and the 5 calls already made were paid twice. On receipt: the message was gone, and the job record says `running` forever.
- **A stale worker is alive, busy and wrong (Q6).** The broker's receipt check can only refuse its acknowledgement (Q6c). The lease version on the job record is what refused its write (Q6b), and what stopped it before it paid for another call (Q6a).
- **The reconciler must not overwrite a finished job (Q3a).** The broker dead-lettered a message whose job had succeeded, because to the broker three receives without a delete is a failure.
- **A receive limit bounds the cost of a poison message (Q9).** With the limit: 9 calls, then a recorded failure. Without it: 15 calls in 13.5 s and counting.
- **A `202` means "the row exists", not "the work is queued" (Q11).**
- **A cancel needs someone to carry it out (Q12).** A cancel is a request to the job's current owner. When the owner died (Q12b) or was paused past its lease (Q12c), the worker that received the redelivered message finished it. Before the review's fix, that worker took the refused claim for a finished job, deleted the message, and the job stayed `cancel_requested` forever.
- **Q2's speed-up is this stand-in's.** Three workers were about three times faster because the stand-in runs 4 calls at once and the workers only made 3. Against a real provider's limits, #42's demo shows where that stops.
- **Q10's drain time includes starting the two workers** (about 0.3 s each, one after the other).
- **Timer overshoot was close to the gate in run 2** (9.51 ms, gate 10 ms; runs 1 and 3: 8.5 and 2.79 ms; the first reported runs measured 5.02, 8.2 and 9.62 ms), higher than the 3.6–5.0 ms #45 measured earlier the same morning. Every timing check passed in all three runs, and the stable sections, which don't depend on timing, were identical. The longest chain in a timing check is `large`, 27 calls: at 10 ms each that adds 0.27 s, inside the ±0.4 s tolerance. The measured job times sat 0.15–0.31 s above the configured 7.85 s (Q3c, Q4a).

### Unit and contract tests

`python -m unittest test_demo.py`: 37 tests, all passing. They cover:
- **submission:** `202`, `Location`, `Retry-After`, one message;
- **the API:** the idempotency key (`422` on a different body), admission (`429`), a failed send (`503`, `enqueue_failed`), the producer window;
- **the broker:** lease expiry and redelivery, receipt checks (`409`/`404`), shortening visibility, the dead-letter move, no limit, eight concurrent receivers never sharing a message;
- **the worker:** consume, store, then acknowledge; several jobs and workers; no calls with no worker; transient, permanent and poison failures; a redelivery of a finished job with no call; stopping when superseded; a cancelled queued job;
- **the heartbeat:** it keeps the message hidden, and a lost lease is noticed;
- **the store:** a stale version can't write; the naive consumer overwrites;
- **the reconciler:** a live job fails, a finished one is left alone, a repeated message adds nothing;
- **added by addendum 2**, each checked against the mutation it guards: the result is stored before the delete; a stale execution's final write, step writes and requeue are refused; a transient failure delays the retry; a lost lease alone stops the work; a redelivery of a finished job is acknowledged; a cancel whose owner died is finished by the next worker (D1); a failed call doesn't undo a cancel, transient or unexpected (D2); a failed send answers `503` without `Retry-After`, and a same-key retry `409` (D3); a send that reached the broker isn't marked failed (D4); a malformed body gets `400` (D5).

## Limitations and production considerations

- **No model, and a stand-in queue.** Every duration is a fixture. The broker is stronger than SQS in one respect (one current receipt while the lease holds) and simpler in many (see above). On a real broker, expect duplicates this demo never produces.
- **The producer-side window is open (Q11).** The job row and the message are two writes. The fixes are documented, not built:
  - a transactional outbox (#38);
  - a sweeper that re-sends messages for old `queued` jobs;
  - re-sending on a duplicate submit, which the idempotent consumer makes safe.
- **A redelivered job starts again from `extract`** and pays for every model call again (Q4a, Q6a). Saving progress so a retry resumes where it stopped is #47's subject ("Designing Long-Running AI Workflows").
- **The lease version protects the job record only.** A stale worker could still reach another system (send an email, issue a refund) before its next write fails. A fencing token checked by the receiving system closes that gap; that is #48's subject.
- **The heartbeat proves the process is alive, not that the work is progressing.** A call that hangs would keep its lease forever. Every model call has a timeout (`pipeline.call_timeout_s`); a hung call wasn't a scenario here.
- **Unexpected failures wait out their lease** before they come back (3 s here, 30 s at the article's scale). A worker could return the message sooner, with backoff; this demo keeps the broker's default so Q9 shows it.
- **An account-wide 429** (a spend or quota limit) should pause the workers, not retry every message into the dead-letter queue. The article covers it; this demo doesn't.
- **One machine, SQLite.** `jobs.db` is shared by every worker process through SQLite's locking. Across machines, use a shared database and a real broker.
- **Admission counts job rows, not messages.** The orphan in Q11 holds a slot until something cleans it up.
- **A send that times out is an unknown outcome** when it happens: the broker may have stored the message. The API lets the job record decide: if a worker has already taken the job, the answer is `202`; otherwise the job is marked `failed` (`enqueue_failed`) and the answer is `503`, and a message that arrives later finds a terminal job and is acknowledged with no model call. It is the same two-store problem as Q11.
- **A failed send isn't retried with the same key.** The `503` has no `Retry-After`, and a same-key retry gets `409`, telling the client to submit again with a new key. Re-sending on the duplicate path would be the better fix, and is the Q11 fix that isn't built.
- **Idempotency keys don't expire.** After the retention period, `GET` answers `410`, but a same-key retry still gets `202` with a `Location` that answers `410`.
- **A cancel during the last call loses to the result.** The call is already paid for, and the job ends `succeeded`. A permanent failure during a requested cancel ends `failed`.
- **No ordering, priorities or tenant fairness.** One queue serves messages in arrival order. Separate lanes and per-tenant limits are in the article and in #42's demo.

## Deviations

1. **`compare.py` crashed on the reported runs, and was fixed afterwards** (`PROTOCOL-ADDENDUM-1.md`).
   - **The crash:** the file was copied from #45, whose timings were all numbers. This demo also records lists, a dict and a string, so `min()` raised `TypeError`. That happened after the stable sections had been compared, but before `compare.txt` was written.
   - **The order of steps:** the addendum was written and hashed first, as part of the second input freeze (now `results/freeze-inputs-v2.json`, 06:48:12 UTC). Then the timing-range lines of `compare.py` were changed, and the code frozen again (now `results/v1/freeze-v2.json`, 06:48:34 UTC).
   - **What the old freezes show:** the first freezes are kept as `results/freeze-inputs-v1.json` and `results/v1/freeze-v1.json`. They differ from the second ones only by the addendum and `compare.py`.
   - **Why the runs stand:** they were made under the first code freeze, and `compare.py` is not executed during a run.
   - **A wording slip:** the addendum's text says it was written "at about 06:50 UTC"; it was hashed at 06:48:12.
2. **The re-diff against #45 is recorded in `results/source-rediff.json`,** not in `results/source-snapshot.json` as that file's note says: the snapshot record is a frozen input.
   - **The source:** #45's final code (freeze v3, 06:10:38 UTC) changed two of the six copied files after the snapshot.
   - **Ported:** a lost connection mid-reply, here as a transient failure.
   - **Not applicable:** the `?wait=` bounds, because this demo has no hybrid wait.
3. **Development changes before the code freeze** (06:24:53 UTC). None changed a prediction, and the development runs passed every check before and after them.
   - **A harness bug:** Q7 and Q8 read the broker's stats after the processes had been stopped.
   - **Q6's heartbeat:** the scenario records why W1's heartbeat was refused. The report checks it for Q6a only, where the protocol predicts it. In Q6b and Q6c it was also `receipt_not_current` in every run, recorded but not checked.
   - **Ruff:** the lambdas passed to the harness's wait helper bind their loop variables, and `ruff format` was applied to this demo.
4. **How some predictions became checks:**
   - "Never more than 2 running" is checked as at most 2.
   - "No message delivered to two workers" (Q2a) is checked as one receive per job.
   - W2's receive at W1's lease expiry ± tol is checked in all three Q6 arms (the protocol states it in Q6's introduction).
   - Two checks were added that the protocol implies: the injected crashes really happened (W1's exit code in Q5, the API's in Q11).
5. **A delegated review found defects in the frozen code, fixed through `PROTOCOL-ADDENDUM-2.md`.** An independent reviewer reproduced the v2 demo (191/191 checks, stable sections identical to run 1), then probed paths no scenario reached and mutation-checked the tests.
   - **The defects:**
     - D1: a running job that was cancelled and then lost its worker stayed `cancel_requested` forever; the next worker deleted its message as `already_done`;
     - D2: a cancel that arrived during a call that then failed transiently or unexpectedly was undone, and the job ran again;
     - D3: the `503` for a failed send carried `Retry-After`, and a same-key retry got `202` for a job that would never run;
     - D4: a send that timed out after the broker had stored the message recorded a `queued → failed` transition that never happened;
     - D5: a malformed `POST /jobs` body got an empty reply.
   - **The tests:** of 25 mutations, ten survived every unit test. Four were caught only by the 3-minute scenarios (storing before the delete, the worker's conditional final write, the retry delay, acknowledging a redelivery of a finished job); four by nothing (the step writes, `requeue`, the lost-lease check, the reconciler's lease-version bump); two are equivalent (redundant guards). No test cancelled a running job.
   - **The order of steps:** the addendum was written and hashed first (input freeze v3, 07:36:56 UTC); the first runs' results moved to `results/v1/` unchanged; then the fixes, twelve new tests and Q12 were written; the new defect tests failed against the v2 code and pass against v3; every guard's mutation is caught by a unit test; the code was frozen again (v3, 07:49:49 UTC) before the runs reported above.
   - **What it changed in the results:** nothing in Q1–Q11, whose stable sections are identical to the first runs'. Q12 is new. Two timings were added for numbers the article uses (Q5a's lease expiry after the crash, Q6c's overwrite).
   - **Not changed, documented:** see Limitations (a cancel during the last call, idempotency keys, a timed-out send). The reconciler's lease-version bump turned out to be a second defence: the status change alone already stops a running execution (PROTOCOL.md overstates it). The status condition in the write guard and the terminal check before the claim are redundant with the lease version and the conditional claim.
   - **One existing test is timing-sensitive under load:** `test_transient_failure_is_retried_after_the_delay` failed twice when four copies of the suite ran at once during the mutation check, and passed six times out of six alone.
