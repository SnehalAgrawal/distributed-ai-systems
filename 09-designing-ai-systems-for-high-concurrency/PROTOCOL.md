# Protocol: 09 · Designing AI systems for high concurrency (Article #53)

Written on 2026-11-29, before any code. This file, `data/config.json` and `data/predictions.json` are hashed into `results/freeze-inputs.json` before the first line of code. Changes after that go into hashed addenda, never into these files.

## What this demo is

The support assistant from 07 and 08, under the Monday-morning rush: many acme users at once, one heavy integration caller (`acme/svc_sync`), and a few globex users.

**Real (H1–H6, wall-clock runs on loopback):**
- an asyncio app server (`app.py`, port 8521) that streams replies;
- a stand-in model server (`standin.py`, port 8520), a separate process;
- an open-loop load generator (`loadgen.py`), a third process. It sends each request at its scheduled time whether or not earlier replies have arrived, and times every request from its **scheduled** send time, so a slow server can't make the generator send less and record fewer, faster requests (coordinated omission, the lesson from Article #35's demo).

**Stand-ins, labelled as such:**
- **The model.** No inference. A reply is n tokens, token k emitted at start + k × interval (absolute schedule, so sleep overshoot doesn't accumulate). With a slot cap, at most N generations run at once, and the rest wait inside the stand-in, FIFO; this plays the GPU batch or a provider's concurrency.
- **The database pool** in H6: an `asyncio.Semaphore` with 10 ms sleeps for a read and a write.
- **H7 and H8** run on a fake clock with seeded randomness; the provider's ramp rule in H8 is the stand-in's own (providers document ramp limits without publishing their numbers).

**Documented, not run:** vLLM's scheduler, preemption and knobs. Every number is about this demo, not any provider, engine or product.

**Terms (as in 07 and 08):** tenant, user, caller, budget, cap, reserved capacity, admit, shed, goodput (the Builders' Library definition: requests "handled without errors and with low enough latency for the client to make use of the response"), in flight. Never "exactly once".

## Questions and designs

All parameters are in `data/config.json`; the numbers below repeat them for reading.

### H1 · Concurrency follows latency
- Arrivals: 20 a second, evenly spaced, for 12 s (240 requests). Replies: 40 tokens; no slot cap.
- Designs: token interval 25 ms (A, about 1 s a reply) and 50 ms (B, about 2 s).
- Measured: streams in flight at the stand-in, sampled every 20 ms, averaged over the window [4, 12) s after the first scheduled send (L); arrival rate (λ) and mean reply duration (W) of the requests scheduled in that window.

### H2 · Admission under 2× overload
- Stand-in cap 10 slots; replies 40 tokens at 25 ms (capacity about 10 replies a second).
- Arrivals: 20 a second for 12 s (240). Each user gives up 5 s after the scheduled send and closes the connection (patience).
- Designs:
  - `accept_all`: the app forwards everything; when a user leaves, the app keeps reading the model's reply to the end;
  - `bounded`: at most 10 model calls in flight at the app; a request waits at most 2.0 s for a slot (timed from its arrival at the app), then gets `503` with `Retry-After: 5`.
- Measured: goodput (replies fully received within the 5 s patience), admitted and refused counts, time from scheduled send to the refusal, replies the stand-in completed after their user had left.

### H3 · Cancel on disconnect
- No cap; replies 80 tokens at 25 ms (about 2 s); 60 requests at 5 a second. Each user disconnects after receiving 10 tokens.
- Designs: `no_cancel` (the app keeps reading the model's reply after the user left) and `cancel` (the app closes its model connection when the user's connection closes).
- Measured: tokens the stand-in generated per request.

### H4 · Fairness between callers
- Stand-in cap 20; replies 40 tokens at 25 ms; 15 s.
- Traffic:
  - `acme/svc_sync`: 100 concurrent workers, each sending its next request as soon as the last one ends; after a 429 or 503 it waits the Retry-After (1 s);
  - 50 acme users (`acme/u_1`…`u_50`), each sending every 5 s, offsets i × 0.1 s (10 a second);
  - 10 globex users (`globex/g_1`…`g_10`), every 5 s, offsets 0.05 + i × 0.5 s (2 a second).
- Designs:
  - `none`: the app forwards everything;
  - `per_user`: at most 2 concurrent streams per user, and a per-user token bucket (6,000 tokens, refilled at 6,000 a minute; each request is charged its estimate, 200 input + 40 maximum output = 240). Over either limit: `429` with `Retry-After: 1`;
  - `per_tenant`: at most 10 concurrent model calls per tenant (half the stand-in's 20 each); a request waits for its tenant's slot up to 5 s, FIFO within the tenant, then `503`.
- Measured: time to first token (TTFT) from the scheduled send for acme users and globex users; refusals; svc_sync's admitted requests and its concurrent streams.

### H5 · Shedding by priority
- Stand-in cap 10; replies 40 tokens at 25 ms; 15 s.
- Traffic: live turns 8 a second (patience 5 s) and background summaries 6 a second, evenly spaced, interleaved.
- Designs:
  - `blind`: at most 10 in flight, one FIFO queue, wait up to 2 s, then `503`;
  - `priority`: at most 10 in flight; live turns wait up to 2 s and are always served before waiting background work; a background request is admitted only if fewer than 7 calls are in flight when it arrives (3 slots kept for live turns), otherwise it is refused at once with `503` and `Retry-After: 30` (to be run later as a job).
- Measured: refusals and TTFT per class.

### H6 · A database connection held across the model call
- No stand-in cap; replies 40 tokens at 25 ms; arrivals 20 a second for 10 s (200).
- The app's database pool: 5 connections; a read and a write take 10 ms each; waiting for a connection times out after 5 s (`503`).
- Designs: `held` (take a connection, read, call the model, write, release) and `released` (read and release, call the model, then take a connection again to write).
- Measured: completed requests, pool timeouts, latency from scheduled send to the last byte.

### H7 · Fan-out tail (fake clock)
- 100,000 requests, each waiting on 5 parallel branches; seed 53.
- A branch takes U(300, 500) ms, or U(2,000, 4,000) ms with probability 0.05, independently. A request is slow if it takes more than 1,000 ms.
- Designs:
  - `wait_all`: the request waits for all five;
  - `four_of_five`: it answers as soon as four have arrived (the fifth branch is optional);
  - `hedge`: a branch not finished at 500 ms (its 95th-percentile latency) gets a second copy with an independent latency; the branch finishes at the earlier of the two.
- Measured: the share of slow requests; extra branch calls.

### H8 · The rush after an outage (fake clock, 100 ms ticks)
- Normal traffic: 20 requests a second, all the time. Outage: the provider is down from 60 s to 120 s; during it the app queues the 1,200 requests that arrive.
- The provider stand-in's own rule: in each 1-second window it admits at most min(50, max(20, 1.5 × the previous second's admitted)); the rest get `429` with `Retry-After: 1`.
- Designs:
  - `release_all`: at 120 s the app releases all 1,200 queued requests at once; a 429'd request retries exactly 1 s later (no jitter);
  - `ramped`: the app releases queued work through a throttle that starts at 10 a second and adds 10 a second each second while it sees no 429s (halving its rate on a 429), honours Retry-After, and adds a random 0–1 s to each retry (seed 53).
- Measured: peak requests a second at the provider after 120 s, 429s from 120 s on, time from 120 s until the last queued request is admitted, 429s for normal traffic.

## Validity and isolation (every real-time run)

**Before a run** (`run.py` refuses to start a reportable run otherwise):
- AC power (`pmset -g batt`);
- 1-minute load average below 3.0;
- median overshoot of 20 sleeps of 50 ms at most 10 ms;
- no other demo's `run.py`, stand-in or app process running, and ports 8520–8529 free;
- the other sessions have sent an all-clear (recorded by hand in the README, with the message times).

**After a run:** the overshoot is measured again and must be at most 10 ms, and the thermal state (`pmset -g therm`) and load average are recorded. A run that fails the after-run check is not reportable.

**Inside each H1–H6 design:** the generator's send lag (actual send − scheduled send) must have a 99th percentile of at most 20 ms. If not, the generator itself fell behind, and the design's timings are not reportable.

**Not published:** timings from a run that failed any check above. Timings affected by scheduling or thermal behaviour are exactly what these checks exist to exclude.

## Predictions

`data/predictions.json`, frozen with this file. Some thresholds are judgment calls from the arithmetic below, not from runs.
- **H1:** for A and B, L is within 10% of λ × W; L_B / L_A is between 1.8 and 2.2.
- **H2:**
  - `accept_all`: goodput at most 45% of the 240; at least 100 replies completed after their user had left;
  - `bounded`: goodput at least 45% of the 240 and at least 1.3 × `accept_all`'s; at least 95% of admitted replies completed within the patience; the 95th-percentile time to a refusal between 1.9 and 2.4 s; 0 replies completed after their user had left.
  - Arithmetic: with 20 arrivals a second against 10 a second of capacity, a request arriving at t waits about t in FIFO, so only those arriving in the first 4 s finish within 5 s (about 80–90); bounded admits about 10 a second (about 130).
- **H3:** `no_cancel`: median tokens generated 80; `cancel`: median at most 15 and maximum at most 20.
- **H4:**
  - `none`: acme users' and globex users' 95th-percentile TTFT both at least 2 s (svc_sync keeps about 100 requests ahead of them in a 20-slot FIFO);
  - `per_user`: both at most 0.5 s, no normal user refused, svc_sync admitted at most 32 times (6,000 + 6,000 × 15/60 tokens ÷ 240), and never more than 2 svc_sync streams at once;
  - `per_tenant`: globex users' 95th-percentile TTFT at most 0.5 s with none refused; acme users' 95th-percentile TTFT at least 2 s, or at least 20% of them refused.
- **H5:** `blind`: at least 15% of live turns refused; `priority`: at most 2% of live turns refused, live 95th-percentile TTFT at most 1.0 s, at least 50% of background refused.
- **H6:** `held`: at least 50% of requests time out waiting for the pool; `released`: no timeouts and a 95th-percentile latency of at most 1.3 s.
- **H7:**
  - `wait_all`: slow share 22.62% ± 0.5 percentage points (1 − 0.95⁵);
  - `four_of_five`: 2.26% ± 0.3 points (two or more slow branches);
  - `hedge`: 1.24% ± 0.3 points (1 − 0.9975⁵), extra calls 5.0% ± 0.3 points.
- **H8:** `release_all` peak at least 1,000 requests in a second; `ramped` peak at most 60; `ramped` 429s at most 10% of `release_all`'s; `ramped` drains at most 10 s later than `release_all`.

## Negative controls (`run.py --negative-control`, must FAIL)

- **(a) Coordinated omission:** H2 `accept_all` measured with a closed-loop generator (20 users, each waiting for its reply before sending the next). P2's goodput check for `accept_all` must fail: the generator sends less and sees mostly good replies.
- **(b)** H3 `cancel` with the cancel propagation turned off: P3's cancel check must fail.
- **(c)** H7 with the five branches slow together (one draw per request): P7's `wait_all` check must fail.
- **(d)** H4 `per_user` with both per-user limits turned off: P4's `per_user` check must fail.

They are run before the code freeze, too.

## Runs

- **Development runs:** `python run.py --dev` (gates skipped, marked not reportable).
- **Reported runs:** three, after the code freeze, in a quiet window agreed with the other sessions, each passing every gate.
  - `compare.py` checks that the checks' verdicts agree across the three, and that the H7 and H8 results (fake clock) are identical.
  - Real-time numbers are reported per run, with their range.
