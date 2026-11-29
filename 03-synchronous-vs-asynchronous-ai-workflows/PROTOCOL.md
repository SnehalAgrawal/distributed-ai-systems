# Protocol

Written on 2026-11-29, before any code for this demo existed. `results/freeze-inputs.json` records the SHA-256 of this file, `data/config.json` and `data/documents.json`, taken before the first line of code was written. `results/freeze.json` records the code's hashes, taken before the first reported run. Every run checks both. If anything here has to change after a freeze, the README records it under "Deviations"; this file is not edited.

Development runs (single scenarios, and full runs used to debug the report code) are allowed before the code freeze. They are not reported.

The scenarios are the ten the user approved for Article #45 on 2026-11-29 (S1–S10 below). A prediction the results contradict is reported as FAIL and discussed. It is never adjusted after seeing the output.

## Question

The support product gets an **Analyze document** button. A support agent opens a ticket with a customer's contract-and-invoice bundle attached and clicks it. The work is a pipeline: `extract → summarize → classify → entities → validate (optional)`. The same pipeline is served two ways:

- **Synchronous:** `POST /analyze` runs the pipeline inside the request and answers with the result.
- **Asynchronous:** `POST /jobs` stores a job and answers `202 Accepted` with `Location` and `Retry-After`; a separate worker process runs the pipeline and stores status, progress and the result; the client polls `GET /jobs/{id}`. A hybrid option (`?wait=N`) waits up to N seconds and answers `200` with the result if the job finished in time.

With no model and no external network, what does each contract do when:

1. nothing goes wrong (S1);
2. the path in front of the server has a shorter clock than the work (S2), and when the server has its own deadline below it (S3);
3. the client goes away mid-request (S4);
4. the same work is submitted twice (S5);
5. a step fails after the request was accepted (S6);
6. the API process restarts while work is running, and the work lived in that process (S7);
7. more work arrives than the system can run at once (S8);
8. the user cancels (S9);
9. the hybrid wait is used for short and long work (S10)?

## What is simulated, configured, measured, derived and documented

- **Simulated:** the model provider and the load balancer.
  - `standin.py` is a separate HTTP server process that stands in for the model. Each call sleeps for a configured time and returns scripted output derived from the document fixture. It holds at most `model.concurrency_cap` calls at once; further calls wait inside it for a slot (a simplification: hosted providers usually answer with a 429 instead, which #42's demo models). It logs every call it receives (start, end, run id, step, chunk, attempt, status). **Call counts in this demo are read from this log: what the receiver saw, not what the caller believes it sent.**
  - `proxy.py` stands in for a load balancer with an **idle timeout**: if the upstream sends no byte for `proxy.idle_timeout_s`, it answers the client `504` and closes the upstream connection. It is not any vendor's load balancer.
- **Configured (test fixtures, not latency claims):** every step's duration, document size, timeout, deadline, cap and wait, in `data/config.json` and `data/documents.json`. **The step durations are fixtures chosen to make the comparison visible. They are not measurements or claims about real model latency.**
- **Measured:** client-side response times (`time.monotonic()`, which on one machine is one clock across processes), HTTP statuses and headers, job records, server logs, and the stand-in's call log.
- **Derived:** expected work times and call counts computed from the configuration (below).
- **Documented (in the article, not tested here):** platform timeouts, webhooks, pushed notifications, resumable streams, leases and durable execution.

## Time scale

One demo second stands for ten article seconds. The proxy's 6 s idle timeout stands for the 60 s default idle timeout of an AWS Application Load Balancer, which the article cites. `Retry-After: 1` means one demo second (ten article seconds). HTTP's `Retry-After` takes whole seconds, so 1 is the smallest non-zero value.

## The workload (configured)

A document has `pages`. It is split into chunks of `chunk_pages` (10) pages. One model call per step, except summarize and entities, which make one call per chunk. Steps run in order; calls within a step run one after another.

| Step | Calls | Configured duration per call (demo s) |
|---|---|---|
| extract | 1 | 0.10 + 0.01 × pages |
| summarize | chunks | 0.30 |
| classify | 1 | 0.15 |
| entities | chunks | 0.20 |
| validate (only if the document asks for it) | 1 | 0.40 |

Documents (`data/documents.json`):

| Document | Pages | Chunks | Validate | Calls | Configured work time (demo s) | Article seconds |
|---|---|---|---|---|---|---|
| `small` | 4 | 1 | no | 4 | 0.14 + 0.30 + 0.15 + 0.20 = 0.79 | about 8 |
| `medium` | 30 | 3 | no | 8 | 0.40 + 0.90 + 0.15 + 0.60 = 2.05 | about 20 |
| `large` | 120 | 12 | yes | 27 | 1.30 + 3.60 + 0.15 + 2.40 + 0.40 = 7.85 | about 80 |
| `medium-fault` | 30 | 3 | no | see S6 | the stand-in fails entities chunk 2 on every attempt | |

Timeline of `large` from the start of its first call, ignoring overhead: extract 0–1.30, summarize 1.30–4.90 (chunk k starts at 1.30 + 0.30 × (k − 1)), classify 4.90–5.05, entities 5.05–7.45, validate 7.45–7.85.

The pipeline retries a model call that returns a 5xx once (`pipeline.max_attempts` = 2, after `pipeline.retry_backoff_s`). It does not retry a timeout.

Cancellation and disconnect checks happen **at step boundaries**: before a step starts, the pipeline asks whether it should stop. A step that has started runs all its calls.

## The code under test

- `sync_api.py`: `POST /analyze` with JSON `{"document_id": ...}`. Runs the pipeline in the request thread and answers `200` with the result. Demo switches in the query string: `deadline=<s>` (a server-side deadline: no call starts after it, the call in flight gets the remaining time as its timeout, and the server answers `504` with `error: deadline_exceeded` and the completed steps), `check_disconnect=1` (at each step boundary, stop if the client has closed its connection). A failed step answers `502` with the failed step's name; the outputs of completed steps are not in the response.
- `jobs_api.py`: `POST /jobs` (optional `Idempotency-Key` header; optional `?wait=<s>`), `GET /jobs/{id}`, `DELETE /jobs/{id}`. Jobs are rows in SQLite (`jobs.db`), with one row per completed step. Started with `--executor worker` (a separate `worker.py` process claims queued jobs) or `--executor inprocess` (the API process starts a thread per job; the job row is still in SQLite).
  - Submit: a key seen before with the same body returns `202` and the existing job's `Location`; the same key with a different body returns `422`; a key is reserved by a UNIQUE constraint, so two concurrent submits with one key create one job. Admission: if `queued + running` jobs ≥ `jobs.queue_cap`, answer `429` with `Retry-After` and create nothing. A duplicate is answered before admission is checked.
  - Status: `404` for an unknown id; `410` for a finished job past `jobs.result_retention_s`; otherwise `200` with `status`, `progress` (steps done, steps total, current step) from the step rows, and the result, the error and failed step, or the partial results. A job that isn't finished also carries `Retry-After`.
  - Cancel: a queued job becomes `cancelled`; a running job becomes `cancel_requested`, and the executor marks it `cancelled` at the next step boundary.
  - Job deadline: a job running longer than `jobs.max_runtime_s` is marked `failed` with `error: deadline_exceeded` at the next step boundary (unit-tested, not a reported scenario).
- `worker.py`: `jobs.worker_threads` threads, each claiming one queued job at a time (oldest first) and running it. **No lease, no heartbeat, no redelivery**: if a worker dies, its job stays `running`. That is #46's subject, and the README says so.
- `proxy.py`: routes `/analyze` and `/jobs` to the two APIs, with the idle timeout above.

## Scenarios and predictions

Every scenario starts fresh processes and a fresh database. Times are measured from the client's send. "Calls" means calls in the stand-in's log for that request or job. `T(doc)` is the configured work time from the table. `tol` is `tolerances.time_s`.

### S1: Baseline (through the proxy)

- S1a sync `small`: `200` at T(small) ± tol; 4 calls.
- S1b async `small`: `202` in under `tolerances.accept_s`, with `Location: /jobs/<id>` and `Retry-After: 1`; the job reaches `succeeded`; 4 calls; **its result is identical (same SHA-256 of canonical JSON) to S1a's.**
- S1c async `large`: `202` in under `tolerances.accept_s`; the job reaches `succeeded` at T(large) ± tol after submission; 27 calls; no `504` from the proxy on any poll.

### S2: The path times out before the work does (sync `large`, through the proxy, no server deadline)

- The client gets `504` from the proxy at `proxy.idle_timeout_s` ± tol.
- The sync server's log shows the pipeline completing at T(large) ± tol, after the client got its 504: the work finished for nobody.
- The stand-in received all 27 calls.
- The client then retries once (the user clicks again): `504` again; the stand-in has received 54 calls for this document; the client has received no result.

### S3: A server deadline below the path's limit (sync `large`, through the proxy, `deadline=4.5`)

- The client gets the **application's** `504` with `error: deadline_exceeded` and a list of completed steps at 4.5 ± tol, before the proxy's 6 s.
- No call in the stand-in's log for this request starts after the deadline (send time + 4.5 s + `tolerances.clock_s`).
- Fewer than 27 calls were received.

### S4: The client disconnects after 2 s (direct to the APIs, `large`)

- S4a sync, no disconnect check: the client closes its connection at 2.0 s. The stand-in still receives all 27 calls; the server's log shows the pipeline completing.
- S4b sync, `check_disconnect=1`: the server stops at the first step boundary after the disconnect. At 2.0 s summarize is running (1.30–4.90), so summarize completes and classify never starts: **exactly 13 calls** (1 + 12); the server logs `client_gone` before classify.
- S4c async: the client submits, gets `202`, and closes. A new client later polls the job's `Location`: `succeeded`, 27 calls, and the result's hash equals the result of S1-style runs of `large` (computed once by the report from a separate sync run in S4, through no proxy, `large`, no deadline: S4d, `200`).

### S5: Duplicate submissions (async `medium`, through the proxy)

- S5a no key, submitted twice in a row: two different job ids; 16 calls (8 + 8); both succeed.
- S5b key K, submitted, then submitted again while the first is running: both answers are `202` with the same `Location`; then once more after it has succeeded: `202`, same `Location`; 8 calls for the job; one job row with key K.
- S5c key K with a different document: `422`; no new job row.
- S5d key K2, two submits released at the same moment (a barrier): both answers carry the same job id; one job row with K2; 8 calls.

### S6: A step fails after the work was accepted (`medium-fault`, through the proxy)

The stand-in answers `500` for entities chunk 2 on every attempt. Expected calls per run: extract 1 + summarize 3 + classify 1 + entities chunk 1 (1) + entities chunk 2 (2 attempts) = 8.

- S6a sync: `502` naming `entities`; the response holds no step outputs; 8 calls. The client retries once: `502` again; 16 calls; extract, summarize and classify ran twice.
- S6b async: `202`; the job ends `failed` with `failed_step: entities`; `partial` holds the outputs of extract, summarize and classify; progress shows 3 of 4 steps; 8 calls.

### S7: The API process restarts while a job runs (async `large`, direct)

The client submits, the harness kills the API process with SIGKILL at 3.0 s and starts it again, and the client polls every `Retry-After` until 12 s after submission (T(large) + 4 s).

- S7a `--executor inprocess`: after the restart, every poll answers `200` with `status: running`, and progress never changes again; no call for the job starts in the stand-in's log after the kill time + `tolerances.clock_s`; fewer than 27 calls. The job is stuck: nothing will ever finish or fail it.
- S7b `--executor worker`: the job reaches `succeeded`; 27 calls; its result's hash equals S4d's. Polls sent while the API was down fail to connect (counted, not predicted).

### S8: More work than capacity (`medium`, through the proxy; stand-in cap 4)

- S8a sync: 24 requests released at once (a barrier). Each needs 2.05 s of call time; the stand-in runs 4 calls at once, so by 6 s at most 4 × 6 / 2.05 = 11 requests can have finished all their calls (derived). **At least 13 of 24 get the proxy's 504.** Every request's work still runs: the stand-in receives 24 × 8 = 192 calls. The stand-in's log shows calls waiting for a slot.
- S8b async, `queue_cap` 12, 4 worker threads: 24 submissions sent one after another as fast as the client can: **exactly 12 `202`s and 12 `429`s**, each `429` with `Retry-After`; no job row for the refused ones; the 12 accepted jobs all succeed; 96 calls; the stand-in never holds more than 4 calls at once and no call waits for a slot. (Measured, not predicted: when the last job finished, and the oldest job's wait in the queue.)

### S9: Cancel (async `large`, through the proxy)

The client submits and sends `DELETE` at 2.0 s.

- The `DELETE` answers `202` with `status: cancel_requested`.
- The job ends `cancelled`, after summarize completes (at about 4.9 s); classify never starts: **exactly 13 calls**; progress shows 2 of 5 steps.
- Measured, not predicted: how many of the 13 calls started after the `DELETE` was sent.

### S10: Hybrid wait (async, through the proxy, `?wait=2`)

- S10a `small`: `200` with the result in the body, at T(small) ± tol (plus the worker's pickup time, under `jobs.worker_poll_s`); result hash equal to S1a's.
- S10b `large`: `202` with `Location` at 2.0 ± tol; the job then reaches `succeeded`; 27 calls.

### Unit and contract tests (not reported scenarios)

`test_demo.py` covers: the pipeline's call plan and counts for each document; the step-boundary stop; retry on 5xx and not on timeout; the HTTP contract (`404` unknown, `200` + `Retry-After` while running, `410` after retention, `422` key conflict, `429` admission, `DELETE` on a queued job, `409` cancel of a finished job); the job deadline; and that an `async def` handler that awaits the pipeline still makes its caller wait for the whole pipeline (async/await is not a background job), plus the article's hybrid `asyncio.shield` snippet.

## Calibration

Before the scenarios, the run measures the median overshoot of 20 sleeps of 50 ms. It must be under `tolerances.sleep_overshoot_s`; otherwise the run stops.

## Negative control

`report.py --negative-control` changes two expectations on purpose (S2 expects `200` from the proxy; S5b expects two job rows) and must report FAIL and exit 1.

## Repeats

Three full runs. `compare.py` checks that the stable section (statuses, counts, job states, hashes, which calls started after a boundary) is identical across the three, and reports the range of each timing.
