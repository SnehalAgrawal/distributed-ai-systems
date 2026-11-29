# 03-synchronous-vs-asynchronous-ai-workflows

The demo for the article [Synchronous vs Asynchronous AI Workflows](https://snehalagrawal.com/articles/synchronous-vs-asynchronous-ai-workflows/) (#45 in the series).

The series' support product gets an **Analyze document** button. A support agent opens a ticket with a customer's contract-and-invoice bundle attached and clicks it. The work is a pipeline: `extract → summarize → classify → entities → validate (optional)`. The demo serves the same pipeline two ways and breaks both on purpose:

- **Synchronous:** `POST /analyze` runs the pipeline inside the request and answers with the result.
- **Asynchronous:** `POST /jobs` stores a job in SQLite and answers `202 Accepted` with `Location` and `Retry-After`. A separate worker process runs it. The client polls `GET /jobs/{id}`. `?wait=N` is the hybrid: if the job finishes within N seconds, it answers `200` with the job's final state (the result, or the error and partial results); otherwise `202`.

It asks what each contract does when the path in front of the server times out, when the server has its own deadline, when the client disconnects, when the same work is submitted twice, when a step fails, when the API process restarts, when more work arrives than the system can run, when the user cancels, and when the hybrid wait is used.

This is an educational example. The support product, its documents and the pipeline are fictional; nothing here is a production implementation or a real customer's workflow.

**The model is a scripted stand-in, and the load balancer is a stand-in too.** Every step's duration is a configured test fixture chosen to make the comparison visible, not a measurement or a claim about model latency. Counts (calls, statuses, job states) are what the demo is for; timings describe this machine running these fixtures.

Python 3.10 or later, standard library only (`http.server`, `sqlite3`, `asyncio`, `subprocess`, `unittest`). No model, no API key, no network beyond 127.0.0.1. Ports 8650–8653 must be free: `run.py` doesn't check, and a stale server left on one of them would answer instead of the demo's.

## Run it

```bash
cd python
python -m unittest test_demo.py        # 21 unit and HTTP-contract tests, about 9 seconds
python run.py                          # S1–S10 once, about 2.5 minutes; writes runs/<UTC time>/observations.json
python report.py ../runs/<UTC time>    # checks every prediction in PROTOCOL.md; writes report.txt next to it
python compare.py ../runs/<a> ../runs/<b> ../runs/<c>   # three runs: identical stable sections? ranges of timings
python report.py ../runs/<c> --negative-control          # two expectations changed on purpose: must FAIL and exit 1
python after_freeze.py ../runs/<a> ../runs/<b> ../runs/<c>  # S8a: when the 24 sync pipelines completed (not a check)
```

`python run.py --only S7` runs one scenario, and `--dev` skips the calibration gate; both mark the run as not reportable.

The processes are ordinary scripts, so you can also start them by hand and use `curl`:

```bash
python standin.py & python sync_api.py & python worker.py --db /tmp/jobs.db & python jobs_api.py --db /tmp/jobs.db & python proxy.py &
curl -s -X POST localhost:8651/analyze -d '{"document_id":"small"}'                  # 200 after about 0.8 s
curl -si -X POST localhost:8651/jobs -d '{"document_id":"large"}'                    # 202, Location, Retry-After
curl -s localhost:8651/jobs/<id>                                                       # status and progress
curl -s -X POST localhost:8651/analyze -d '{"document_id":"large"}'                  # 504 from the proxy at 6 s
kill %1 %2 %3 %4 %5                                                                    # stop all five
```

## Time scale

One demo second stands for ten article seconds. The proxy's 6 s idle timeout stands for the 60 s default idle timeout of an AWS Application Load Balancer. `Retry-After: 1` is one demo second; as a delay, HTTP's `Retry-After` takes whole seconds.

| Document | Pages | Model calls | Configured work time (demo s) |
|---|---|---|---|
| `small` | 4 | 4 | 0.79 |
| `medium` | 30 | 8 | 2.05 |
| `large` | 120 | 27 | 7.85 |
| `medium-fault` | 30 | 8 before it fails | the stand-in answers 500 for entities chunk 2 on every attempt |

## What is where

| Path | What it is |
|---|---|
| `PROTOCOL.md` | The question, the workload, the code under test, every scenario and prediction, written before any code |
| `PROTOCOL-ADDENDUM-1.md` | The calibration gate raised from 5 to 10 ms, hashed before any reported run (see Deviations, which also corrects two figures in it) |
| `PROTOCOL-ADDENDUM-2.md`, `PROTOCOL-ADDENDUM-3.md` | Fixes after the delegated review and after its follow-up, each hashed before any code changed (see Deviations) |
| `data/config.json`, `data/documents.json` | Every configured value, and the fictional documents |
| `python/standin.py` | The model stand-in: a separate HTTP server, scripted output, at most 4 calls at once (the rest wait inside it), a log of every call it receives |
| `python/pipeline.py` | The pipeline. One model call per step, one per chunk for summarize and entities; a 5xx retried once; a timeout, a refused connection or a connection lost mid-reply not retried, and fails the call; stop checks at step boundaries; a deadline that no call starts after |
| `python/sync_api.py` | Implementation A: `POST /analyze`, with `deadline=` and `check_disconnect=1` switches |
| `python/store.py` | The job table and the step table in SQLite: submit (idempotency key, admission), claim, progress, cancel; a finished job is never overwritten |
| `python/jobs_api.py` | Implementation B: `POST /jobs` (`?wait=`), `GET /jobs/{id}`, `DELETE /jobs/{id}`; `--executor worker` or `--executor inprocess` |
| `python/worker.py` | The worker process: threads that claim queued jobs and run them. No lease and no redelivery (see Limits) |
| `python/proxy.py` | The stand-in load balancer with an idle timeout |
| `python/hybrid_snippet.py` | The article's in-process hybrid snippet, byte for byte; tested in `test_demo.py`. Its docstring names the heading "The Job Is the Source of Truth"; the snippet is now under "The Hybrid: Wait a Little, Then Hand Over a Ticket" (the file is frozen, so the docstring wasn't edited) |
| `python/scenarios.py`, `run.py`, `report.py`, `compare.py`, `freeze.py` | The ten scenarios, and run, check, compare, freeze |
| `python/after_freeze.py`, `results/after-freeze.txt` | When the 24 synchronous S8a pipelines completed on the server, read from the reported runs' logs. Not a check (addendum 2, F7) |
| `results/freeze-inputs-v1.json` … `-v3.json`, `freeze-inputs.json` | The four input freezes: before any code (04:47:10 UTC), with addendum 1 (05:13:58), with addendum 2 (05:50:00), with addendum 3 (06:05:48) |
| `results/freeze.json` | The third code freeze (15 files, including the tests and `after_freeze.py`), 06:10:38 UTC, before the reported runs |
| `results/report-run1.txt` … `report-run3.txt`, `compare.txt`, `negative-control.txt`, `observations-run1.json` | The reported runs (on the final code), their comparison, the negative control, and run 1's raw observations |
| `results/v1/`, `results/v2/` | The first and second code freezes (05:03:29 and 05:51:09 UTC) and their sets of reported runs (05:14–05:21 and 05:51–05:59 UTC), kept unchanged |

## Results

### Setup

Three full runs on 2026-11-29, from 06:10:39 to 06:17:58 UTC, on the final code (after addendum 3), each about 2.5 minutes:
- Python 3.12.13, SQLite 3.51.0, standard library only;
- macOS 26.7.3 (25G342) on an Apple M4 Pro, **on battery power**, with other programs running (one-minute load average 1.93 to 2.82 at the start of each run);
- median overshoot of a 50 ms sleep: 3.10, 4.04 and 3.14 ms (the gate is 10 ms since addendum 1);
- the stand-in, both APIs, the worker and the proxy as separate processes on 127.0.0.1:8650–8653.

**All three runs: 108/108 checks passed.** Every scenario's stable section (statuses, counts, job states, result hashes) was identical in all three, and identical to both earlier sets (`results/v1/`, on AC power, and `results/v2/`): nine runs on three versions of the code. The negative control failed its two altered checks and exited 1.

### What each contract did

Times are demo seconds, the range across the three runs. Multiply by ten for the article's scale.

| Scenario | Synchronous | Asynchronous |
|---|---|---|
| S1 baseline, `small` | `200` at 0.83–0.85 s, 4 calls | `202` in 0.007–0.008 s; job done at 0.83–0.86 s; same result (identical hash) |
| S1 baseline, `large` | (S2) | `202` in 0.001–0.004 s; job done at 8.00–8.01 s; 8 polls through the proxy, all `200` |
| S2 path timeout, `large` | proxy `504` at 6.00–6.01 s; the server finished at 7.98–8.01 s, all 27 calls made; the retry: `504` again, 54 calls, no result for the client | not affected (S1) |
| S3 server deadline 4.5 s, `large` | the app's `504 deadline_exceeded` at 4.51 s, before the proxy's 6 s; 12 calls, none started after the deadline (the one in flight ended at 4.66–4.69 s); completed: extract only | |
| S4 client gone at 2 s, `large` | no check: 27 calls, pipeline completed; with a disconnect check: stopped before classify at 4.96–4.97 s, 13 calls | `202`, then a new client found it `succeeded`, 27 calls, same result as a sync run (identical hash) |
| S5 duplicates, `medium` | | no key: 2 jobs, 16 calls; same key: one job, one `Location`, 8 calls; same key + different document: `422`, no row; two submits with one key at the same moment: one job, 8 calls |
| S6 failure at entities chunk 2 | `502` naming `entities`, no step outputs; the retry: `502` again, 16 calls, extract, summarize and classify ran twice | `failed`, `failed_step: entities`, partial results for extract, summarize and classify, progress 3 of 4, 8 calls |
| S7 API restart at 3 s, `large` | | in-process: `running` on all nine polls after the restart (the last at 12.2 s), progress frozen at 1 of 5, 7 calls, none after the kill; separate worker: `succeeded`, 27 calls, same result |
| S8 24 at once, `medium` | **all 24** got the proxy's `504` at 6.01–6.02 s; all 24 pipelines still completed (first at 10.3–11.5 s, last at 12.5–12.6 s; `results/after-freeze.txt`): 192 calls; up to 20 calls waiting in the stand-in | 12 × `202` then 12 × `429` with `Retry-After: 1` (24 submissions in 0.02–0.03 s); 12 jobs, all succeeded, 96 calls; all done 6.30–6.31 s after the first submission; the longest queue wait 4.18–4.20 s |
| S9 cancel at 2 s, `large` | | `DELETE` → `202 cancel_requested`; `cancelled` at 5.00–5.01 s, after summarize; 13 calls, 9 of them sent after the `DELETE` |
| S10 hybrid, `?wait=2` | | `small`: `200` with the result at 0.87–0.88 s (same hash as S1); `large`: `202` at 2.03–2.05 s, then `succeeded`, 27 calls |

### Reading the results

- **The proxy's 504 and the server's 200 in the same second (S2, S4a).** In every run the sync server's log records its 200 as written successfully, after the proxy (S2) or the client (S4a) had closed the connection. A first write to a connection the peer has closed can succeed, because the kernel accepts it. A server log that says "200" doesn't prove anyone received it.
- **S8a: every request lost, not just the slowest.** The protocol predicted at least 13 of 24 504s from capacity alone. All 24 got one, in every run. The stand-in shared its four slots roughly in arrival order, so every request advanced one call at a time in lockstep, and none had made all 8 calls by 6 s. This depends on the stand-in queueing calls beyond its cap; a hosted provider more often answers with a 429.
- **S8b: refused at the door.** The 429s cost nothing (no job row, no call). "At most 4 calls at once, none waiting" holds by construction here: the worker has 4 threads, matched to the stand-in's 4 slots. The synchronous endpoint had no admission limit; it could have had one.
- **S9: cancel at a step boundary.** Nine of the 13 calls were sent after the `DELETE`: the rest of summarize, which had started. A check before each call would stop sooner (not tested). A `DELETE` during the last step answers `cancel_requested` and the job can still end `succeeded`: cancel can lose to completion.
- **S5b: "while the first is running".** The protocol's wording. In every run the second submit arrived a few milliseconds after the first (2.7 to 3.4 ms in the first set's proxy logs), while the job was still `queued`. The claim tested is that a duplicate before completion returns the same job, and it held. A key whose job has finished (or was cancelled) keeps returning that job, with a `202`; RFC 9110's 202 means "not completed", so a 200 or 303 would fit that case better.
- **S7a: what "stuck" looks like.** The job row still says `running`, and nothing will change it: the thread that was running it died with the API process, and nothing notices that the row has lost its owner.
- **S4c** is a normal submit followed by polls from a new client; with HTTP/1.0 every poll is a new connection anyway, so it shows that nothing ties the job to the submitting connection, not more.

### Unit and contract tests

`python -m unittest test_demo.py`: 21 tests, all passing. They cover:
- the call plan; the step-boundary stop; a 5xx retried once;
- a timeout without a deadline: the step fails and the stand-in receives exactly one attempt; a model connection lost mid-reply: the step fails and the synchronous endpoint answers `502`;
- a deadline: no new attempt starts after it;
- `404` for an unknown job, `200` + `Retry-After` while running, `410` after retention;
- `422` for a key reused with a different body, `429` at admission (a duplicate is still answered);
- `DELETE` on a queued job and on a finished one (`409`);
- an in-process job cancelled while still queued never runs; a finished job is never overwritten;
- an invalid `?wait=` (not a number, negative, NaN, infinite, or over the job's maximum runtime) gives `400` and stores nothing; the hybrid re-reads the job after the wait and never answers `202` for a finished job;
- the job deadline;
- an `async def` handler holding five callers on one thread, each for the whole 0.3 s;
- the article's `asyncio.shield` snippet (inline answer, `202` while the job keeps running, inline failure).

The new tests were mutation-checked before their code freezes: with timeouts made retryable, with the old in-process start, `stop_reason` and `finish`, with the old `?wait=` parsing, with the hybrid's re-read removed, and with the lost-connection handling removed, each fails. (The in-process cancel is guarded twice, by the start check and by `stop_reason`; the tests cover the two together.)

## Limits

- **No model.** Every duration is a fixture. The demo shows what each contract does, not how long real model calls take.
- **The proxy is not a vendor's load balancer.** It has an idle timeout only. Real platforms have their own kinds of timeout (the article's table).
- **The stand-in queues calls beyond its cap.** Hosted providers usually answer with a 429 instead; #42's demo models that.
- **No lease, no heartbeat, no redelivery.** If the worker process dies, its jobs stay `running`, exactly like S7a (the review's probe confirmed it). Leases and redelivery are "Queues and Workers for AI Workloads" (#46). A job that is redelivered can run twice; nothing here claims a job runs exactly once.
- **The job deadline is checked at step boundaries.** A model call that hangs is ended by its own timeout (`pipeline.call_timeout_s`), and a job whose worker has died never reaches a boundary.
- **No webhooks, server push or resumable streams.** The article documents them; this demo builds polling and the hybrid only.
- **One machine.** SQLite as the job table works for processes on one machine. Across machines you'd use a shared database or a queue service.
- **Idempotency keys are global here.** A real service scopes them to the caller, and expires them.

## Deviations

1. **The calibration gate, 5 → 10 ms (PROTOCOL-ADDENDUM-1.md).** The first full run was refused at a 5.0 ms median overshoot on battery power. On AC power, the median read 3.76 to 5.03 ms (maximum 5.05 to 5.10 ms) under three launch policies, so passing the gate had become chance. #42's demo measured 1.1 ms on macOS 26.6.2; this machine now runs 26.7.3, a plausible cause that wasn't tested. The addendum was written and hashed (05:13:58 UTC) before any reported run; its text says "about 05:15". **Two figures in the addendum are wrong** (it is hashed, so they are corrected here): the development runs measured **6.73 to 10.02 ms**, not "5.0 to 7.6 ms"; and the 7.62 ms development run passed 107/107 under an earlier `report.py`, while the run that passed 108/108 was at 9.66 ms.
2. **Development changes before the first code freeze** (05:03:29 UTC). None changed a prediction:
   - The stand-in counted every call as "waiting" for an instant, even with a free slot. It now counts only calls that block. This was found while reading the code, before the first run.
   - Ruff: `socket.timeout` replaced by `TimeoutError`, its alias since Python 3.10. The tests now close their servers.
   - `run.py --dev` was added after the gate refused the first run, so the harness could be debugged. Development runs are marked as not reportable.
   - Some values in the stable section depended on timing at a boundary: the job's status at S5b's second submit, S3's call count (12), S7's call counts, and S8a's split of 200s and 504s. They moved to the measured section, and checks of the predicted properties replaced them: no call after the deadline or the kill, fewer than 27 calls, every answer 200 or 504. Their values turned out identical in every run anyway.
3. **Fixes after the delegated review (PROTOCOL-ADDENDUM-2.md).** A second model (a Claude agent, not a person) reproduced the first runs and probed outside the scenarios. Every finding was checked against the code before the addendum was written and hashed (05:50:00 UTC), and the addendum came before any code change.
   - The real bugs:
     - an in-process job cancelled while still queued ran anyway, and ended `succeeded`;
     - a malformed `?wait=` created a job, then dropped the connection;
     - a model timeout outside a deadline escaped the synchronous handler;
     - the hybrid's `202` could report a status that had just become terminal.
   - A test passed by construction: its 5 ms deadline stopped any retry, so it didn't test "a timeout is not retried".
   - All were fixed (F1–F6). The S8a completion times moved into a committed script (F7). The code was frozen again (05:51:09 UTC), and the three runs were repeated with identical stable results (P1).
   - P2 (19 tests pass) and P3 (the mutation check fails the new timeout test) held. **P4 ("the gate passes on AC power") was not tested:** the repeated runs were on battery power, with medians of 4.76 to 5.02 ms, under the 10 ms gate.
   - The first set of runs is kept unchanged in `results/v1/`.
4. **Fixes after the follow-up review (PROTOCOL-ADDENDUM-3.md).** The same reviewer re-ran its probes on the fixed code on a fresh copy. It confirmed F1 to F4, reproduced 108/108, and found the stable sections identical across seven runs.
   - It found two remaining gaps:
     - a model connection lost while reading the reply (`RemoteDisconnected`, which urllib doesn't wrap) still escaped the synchronous handler, so F4 was half done;
     - the test added for F5 could never fail.
   - A nit: `?wait=inf` was accepted.
   - The addendum was hashed (06:05:48 UTC) before any code changed. F8 to F10 fixed these, and the new tests were mutation-checked to fail without the fixes (P7). The first mutation run of the connection test hung instead of failing, because the test created its server after the first assertion; the test was fixed before the freeze. The code was frozen again (06:10:38 UTC).
   - The three runs were repeated, and their stable sections were identical to both earlier sets (P5). There are now 21 tests (P6).
   - The second set of runs is kept unchanged in `results/v2/`.
