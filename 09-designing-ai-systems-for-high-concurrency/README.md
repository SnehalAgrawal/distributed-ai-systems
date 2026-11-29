# 09 · Designing AI systems for high concurrency

The companion demo for [Designing AI Systems for High Concurrency](https://snehalagrawal.com/articles/designing-ai-systems-for-high-concurrency/) (Article #53).

**The setting.** The support assistant from 07 and 08, under a Monday-morning rush:
- many acme users at once;
- one heavy integration caller, `acme/svc_sync`;
- a few globex users.

**What it asks.** Eight questions:
- **H1–H6 run in real time on loopback:**
  - concurrency against latency;
  - admission under overload;
  - cancelling on disconnect;
  - fairness between callers;
  - shedding by priority;
  - a database connection held across the model call.
- **H7 and H8 run on a fake clock:** the fan-out tail, and the rush after an outage.

**What is real and what is a stand-in.**
- **Real:** three separate processes on loopback, with ports 8520 and 8521 in use:
  - an asyncio app server (`app.py`) that streams replies;
  - a stand-in model server (`standin.py`);
  - an open-loop load generator (`loadgen.py`). It sends each request at its scheduled time whatever the server is doing, and times every request from that scheduled send, so a slow server can't make it send less and record fewer, faster requests (coordinated omission).
- **The model is a stand-in:** no inference, no GPU. A reply is n tokens written on a fixed schedule (token k at start + k × interval), and with a cap, at most N replies are generated at once while the rest wait in line. That plays a GPU's batch or a provider's concurrency.
- **The database pool in H6 is a stand-in too:** an `asyncio.Semaphore` with 10 ms sleeps for a read and a write.
- **H8's provider ramp rule is the stand-in's own.** Providers document ramp limits without publishing numbers.
- **Arrivals are evenly spaced, and replies have a fixed length.** That's why H1 and H2 match the arithmetic almost exactly; bursty arrivals would add variance this demo doesn't measure.
- **vLLM** is documented in the article, not run.
- **Scope:** every number describes this demo, not any provider, engine or product.

**Terms.** These are the same as in 07 and 08:
- **tenant**, **user** and **caller**;
- **admit** and **shed**;
- **in flight**;
- **goodput**: replies finished with low enough latency to be useful. Here, that means fully received within the user's patience.

**Requirements.** Python 3.11+ (the code relies on `asyncio.TimeoutError` being the built-in `TimeoutError`), standard library only. No model, no Ollama, no network beyond loopback. A full run takes about 4 minutes.

## What it shows

Three reported runs, each passing every isolation gate (see "Setup"):
- **Checks:** 18 passed and 1 failed in each. The failure is P8, a prediction about H8.
- **Agreement:** the check verdicts and the fake-clock results are identical across the three runs. Where a real-time number varies, the table gives its range.
- **Freezes:** [PROTOCOL.md](PROTOCOL.md) and every prediction were frozen before any code existed.

### H1: concurrency follows latency

20 arrivals a second, no cap, replies of 40 tokens:

| Token interval | Mean reply duration | λ × W (Little's law) | Streams in flight, measured |
|---|---|---|---|
| 25 ms | 1.00 s | 20.0 | 20.0 |
| 50 ms | 2.00 s | 40.0 | 40.0 |

The same users, sending the same requests, held twice the streams when each reply took twice as long.

### H2: admission under 2× overload

- **Setup:** the stand-in serves 10 replies at once, each taking about 1 s; 20 requests arrive a second for 12 s (240 in all).
- **Patience:** each user gives up after 5 s.

| Design | Goodput (full reply within 5 s) | Users who gave up | Replies finished after their user left | Refusals |
|---|---|---|---|---|
| accept everything | 80 of 240 | 160 | 160 | none |
| at most 10 in flight, wait at most 2 s, then `503` | 140 of 240 | 0 | 0 | 100, each 2.00 s after the request (p95 2.002–2.003 s) |

- **Accept everything:** the stand-in stayed busy the whole time, but two-thirds of its work went to users who had already left. 20 of those 160 replies had started before their user left; all 160 finished after.
- **Bounded:** every admitted reply arrived within 3 s (p95 2.974–2.978 s), and the refused users knew within 2 s.

### H3: cancel on disconnect

60 replies of 80 tokens; each user left after receiving 10 tokens.

| Design | Tokens generated per reply (median, max) | Total generated |
|---|---|---|
| keep reading the model's reply after the user left | 80, 80 | 4,800 |
| close the model connection when the user leaves | 11, 11 | 660 |

With the cancel passed on, the stand-in generated one token beyond the 10 the user received.

### H4: fairness between callers

- **Setup:** the stand-in serves 20 at once.
- **svc_sync:** 100 concurrent workers, each sending its next request as soon as the last one ended.
- **Other callers:** 50 acme users and 10 globex users, each user asking every 5 s.

| Design | acme users' TTFT p95 | globex users' TTFT p95 | svc_sync |
|---|---|---|---|
| no limits | 9.38 s (median 7.67 s) | 9.53 s | 100 streams at once |
| 2 streams per user, plus a per-user token bucket (charged 240 tokens per request) | 0.029 s | 0.029–0.032 s | admitted 30 of 1,500 attempts, at most 2 streams |
| 10 concurrent calls per tenant | 4.97–4.98 s (median 4.56 s; 1 of 150 refused) | 0.029–0.031 s | at most 10 streams |

- **Per-user limits:** these protected everyone from svc_sync.
- **Per-tenant budgets:** these protected globex completely, and acme's own users only partly, because svc_sync is acme's. Their wait was held near the per-tenant queue's 5 s maximum. The same result appeared in 08 for batches (Article #50).

### H5: shedding by priority

- **Setup:** the stand-in serves 10 at once; live turns arrive at 8 a second and background summaries at 6 a second.

| Design | Live turns refused | Live TTFT p95 | Background refused |
|---|---|---|---|
| one queue: at most 10 in flight, wait at most 2 s | 25–28 of 120 | 2.00–2.01 s | 12–15 of 90 |
| live first: background admitted only below 7 in flight | 0 of 120 | 0.029–0.030 s (slowest 0.155–0.156 s, in the first second) | 87 of 90 |

### H6: a database connection held across the model call

- **Setup:** a pool of 5 connections; replies of about 1 s; 20 arrivals a second for 10 s.

| Design | Completed | Waited 5 s for a connection, then refused | Latency p95 |
|---|---|---|---|
| hold the connection through the model call | 75 of 200 | 125 | 6.01 s |
| read, release, call the model, then write | 200 of 200 | 0 | 1.03 s |

### H7: the fan-out tail (fake clock)

- **Setup:** 100,000 requests, each waiting on 5 branches.
- **Branches:** each is slow (2–4 s instead of 0.3–0.5 s) 5% of the time, independently.
- **Slow request:** one taking over 1 s.

| Design | Slow requests | Arithmetic |
|---|---|---|
| wait for all five | 22.31% | 1 − 0.95⁵ = 22.62% |
| answer with the first four | 2.19% | two or more slow: 2.26% |
| hedge a branch not done at 500 ms (its p95) | 1.26%, with 4.92% extra branch calls | 1.24%, 5% |

### H8: the rush after an outage (fake clock)

- **Traffic:** 20 requests a second throughout.
- **Outage:** the provider is down for 60 s while the app queues 1,200 requests.
- **The stand-in's own ramp rule:** each second it admits at most min(50, max(20, 1.5 × the previous second)), and refuses the rest with `429` and `Retry-After: 1`.

| Design | Peak requests in a second | 429s after recovery (normal traffic) | Backlog drained after |
|---|---|---|---|
| release everything at once, retry exactly 1 s later | 1,220 | 25,595 (10,500) | 25.0 s |
| ramped release from 10 a second, halved on a 429, retries with 0–1 s of jitter | 60 | 132 (72) | 50.9 s |

**Failed prediction P8.** I predicted the ramped release would drain the backlog at most 10 s later than releasing everything at once. It took 25.9 s longer, and the prediction couldn't have held under the stand-in's own rule. The figures below are post-freeze diagnostics ([PROTOCOL-ADDENDUM-1.md](PROTOCOL-ADDENDUM-1.md), [results/postfreeze-1.txt](results/postfreeze-1.txt)), not predictions.
- **Why "release everything" was fast:** it took the provider's whole limit away from new arrivals. Its 10,500 rejections of new traffic hit 647 requests, each refused about 16 times. New requests that arrived in the 30 s after recovery waited 17.0 s on average for admission (at most 39 s).
- **The floor for any release that leaves room for new traffic:** with 20 new requests a second, a release can use at most 30 of the 50. A throttle that knows the limit and releases exactly the spare capacity each second drains in 41.0 s, with no 429s. The ramp without halving drains in 42.8 s, with 9,133 429s.
- **What the ramp's slow start and halving cost:** the remaining 10 s (50.9 against 41.0).
- **What it bought:** the provider sent 194 times fewer 429s, and new requests waited 0.11 s on average.

**Alignment.** The release at 120.0 s and the exact 1 s retries line up with the stand-in's 1 s windows, so the herd reaches the provider first in every second. With the windows shifted:

| Windows shifted by | release_all: 429s on new traffic (distinct requests) | release_all: drained after | ramped: drained after |
|---|---|---|---|
| 0.0 s (as run) | 10,500 (647) | 25.0 s | 50.9 s |
| 0.3 s | 8,271 (483) | 28.0 s | 46.3 s |
| 0.5 s | 6,460 (362) | 31.0 s | 45.5 s |
| 0.7 s | 4,277 (230) | 34.0 s | 51.5 s |

The total 429s (25,021–25,595 for release_all), the peak (1,206–1,220) and P8's verdict (FAIL) stay the same. Ordering ties within a tick differently (normal requests first, or shuffled) moves release_all's drain to 26.0 s and its 429s on new traffic to 9,843–10,148.

## How to run

```bash
cd python
python3 run.py --dev                # gates measured but not enforced (not reportable); about 4 minutes
python3 run.py                      # refuses to start unless on AC power, load < 3, sleep overshoot <= 10 ms, nothing else running
python3 run.py --negative-control   # the four controls; the named checks must FAIL
python3 compare.py ../runs/A ../runs/B ../runs/C
python3 -m unittest test_demo       # 8 tests (one starts the stand-in on port 8529)
python3 freeze.py                   # checks inputs and code against the freeze files
cd .. && python3 postfreeze/diagnostics.py   # PROTOCOL-ADDENDUM-1.md's diagnostics; D4 needs the raw runs/ folders, which aren't committed
```

## Setup that produced the reported numbers

**Software.** Python 3.12.13, macOS 26.7.3, Apple silicon.

**Freezes.**
- **Inputs:** [PROTOCOL.md](PROTOCOL.md), [data/config.json](data/config.json) and [data/predictions.json](data/predictions.json), frozen at 2026-11-29T10:00:18Z, before any code ([results/freeze-inputs.json](results/freeze-inputs.json)).
- **Code:** frozen at 10:30:46Z ([results/freeze.json](results/freeze.json), 11 files).
- **Development fixes before the code freeze:**
  - **A lost task reference:** asyncio's server drops its reference to a handler task when the client disconnects. A reply still being drained after the user left could be garbage-collected mid-stream, which looked like a cancel. The app and the stand-in now keep their own references.
  - **A missing end time:** a refused request got no end time, so the collector waited out its timeout.
  - **A false positive in the isolation check:** it flagged the shell that had launched the run.
- **Review and addendum:** a delegated review (a separate Claude agent on a scratch copy) reproduced the runs and found no code defect. It found a wrong explanation of P8, an alignment effect in H8, and imprecise wording. [PROTOCOL-ADDENDUM-1.md](PROTOCOL-ADDENDUM-1.md) was hashed ([results/freeze-inputs-addendum-1.json](results/freeze-inputs-addendum-1.json)) before its diagnostic script, `postfreeze/diagnostics.py`, was written. The script sits outside `python/`, so the code freeze is unchanged; its output is [results/postfreeze-1.txt](results/postfreeze-1.txt).

**Reported runs.** 20261129T103227Z, 20261129T103612Z and 20261129T103957Z, between 10:32 and 10:44 UTC ([results/report-run1.txt](results/report-run1.txt), [results/compare.txt](results/compare.txt)).

**Isolation**, recorded in each `results-run*.json`:

| Check | Requirement | Result |
|---|---|---|
| Power | AC throughout | AC throughout |
| Load average | below 3 | 1.65–2.18 |
| Sleep overshoot, before and after (median of 20 sleeps of 50 ms) | at most 10 ms | 3.96–5.02 ms |
| Thermal or performance warning | none | none |
| Other demo processes or loaded Ollama models | none | none |
| Generator send lag, p99 in every design | at most 20 ms | at most 7.1 ms |
| Peer sessions | an all-clear from each before the runs | received at 10:31:15Z and 10:31:21Z, released at 10:46Z ([results/quiet-window.txt](results/quiet-window.txt)) |

**Negative control** ([results/negative-control.txt](results/negative-control.txt)): all four named checks fail, as they should.
- **(a) A closed-loop generator on H2's "accept everything":** it records mostly good replies.
- **(b) H3's cancel turned off.**
- **(c) H7 with the five branches slow together.**
- **(d) H4's per-user limits turned off.**
- **Side effects:** P2 "bounded" also fails under (a), because its goodput is compared with the inflated "accept everything". P7 "four_of_five" also fails under (c).

**Checks.** 8 unit tests pass. Ruff 0.17.6 check and format clean (including `postfreeze/`).

**What to expect elsewhere.**
- **H7 and H8:** identical, on any machine.
- **Counts:** the same, except H5's "blind" refusals, which varied by a few across runs.
- **Timings:** within a few milliseconds, on a quiet machine. Each run checks its own validity.

## Files

- `python/standin.py`: the model stand-in.
- `python/app.py`: the app server and its admission designs.
- `python/loadgen.py`: the open-loop load generator.
- `python/experiments.py`: H1–H6.
- `python/sim.py`: H7 and H8.
- `python/report.py`, `run.py`, `compare.py`, `freeze.py` (copied from 08), `common.py`, `test_demo.py`.
- `data/`: config.json and predictions.json.
- `postfreeze/diagnostics.py`: the post-freeze diagnostics of PROTOCOL-ADDENDUM-1.md, outside the frozen code.
- `snippet/`: the article's admission sketch (`admission_sketch.py`) and its output, re-run with Python 3.12.13. It's outside the frozen code; it shows the mechanism, not a measurement.
