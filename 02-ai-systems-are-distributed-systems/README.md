# 02-ai-systems-are-distributed-systems

Companion code for **[AI Systems Are Distributed Systems Too](https://snehalagrawal.com/articles/ai-systems-are-distributed-systems-too/)** (Article #44).

An AI application isn't one API call to a model. It is a set of processes that talk over a network, fail independently, hold different views of the same state, and sometimes can't tell whether something happened. This demo builds the series' support assistant as four separate services and breaks them on purpose, so the article's claims can be run and watched instead of only read:

1. **Network boundaries.** A refused connection, a timeout and a dropped reply are different failures, and only the first means "nothing happened".
2. **Partial failure.** One dependency down while the others are healthy, and what the user gets.
3. **Timeouts, retries, deadlines.** A transient failure, a persistent one, a slow dependency that keeps working after the caller gave up, and a reply that arrives a byte at a time.
4. **Duplicates and idempotency.** The same question sent twice; a refund that payments committed while its reply was lost, under five retry policies; a retry that makes a new decision; two refund requests for one case at the same moment.
5. **State.** What the app believes about a refund versus what payments holds; an index that is a copy of the help center.
6. **A shared dependency.** Concurrent requests queueing for the model's capacity.
7. **Observability.** One request id across four processes' logs, merged into a timeline.

It is a small reference implementation: four processes and a client, not a platform. It needs Python 3.10 or later and nothing else: no packages, no Docker, no model, no API key. The experiments take about 45 seconds.

**This is an educational example.** It is not anyone's production system. The model and the payment system are stand-ins, and every number below describes them on one laptop, not a real provider.

A delegated review (a separate Claude agent, so checked by a second model, not by a person) ran three rounds. Round 1 reproduced the first results exactly and found four real defects in the frozen code; round 2 found one more in the first fix, and three smaller issues; round 3 found nothing new. Each set of fixes is in an addendum ([1](PROTOCOL-ADDENDUM-1.md), [2](PROTOCOL-ADDENDUM-2.md)) written and hashed before any code changed, and each earlier set of results is kept (`results/v1/`, `results/v2/`). See "Review and addenda" below.

## What is real, simulated, injected and measured

This matters for every number below.

- **Real:** four OS processes (`app`, `retrieval`, `model`, `payments`), each an HTTP server on 127.0.0.1, talking HTTP/1.0 through `urllib`. Each service with state keeps it in its own SQLite file. A refused connection is a stopped process. A timeout is a real attempt running out of time. A lost reply is a connection closed without one.
- **Simulated:**
  - **The model** is a scripted stand-in. It has a fixed generation time (0.2 s) and two capacity slots. Its answers are built from the retrieved text. Its refund decisions follow a configured script. Two wordings alternate to stand in for sampling variation, so the demo shows what a different output does, not how often a real model produces one.
  - **The payment service** follows the shape of documented idempotent payment APIs: a key stored with the result in the refund's own transaction, a repeat that returns the saved result, and the same key with a different body rejected. It isn't any provider's implementation.
- **Injected:** every failure, through a loopback-only `/admin/faults` endpoint on each service, applied to a counted number of requests. So the outcomes are deterministic: apart from E9 and which request wins E12's race, the counts are identical in every run.
- **Measured:** the services' own JSON Lines logs, the app's stored state, the rows payments holds, and the replies and reply times the client saw.

[PROTOCOL.md](PROTOCOL.md) lists the first 60 checks, written and hashed before any code; [PROTOCOL-ADDENDUM-1.md](PROTOCOL-ADDENDUM-1.md) adds 13 and [PROTOCOL-ADDENDUM-2.md](PROTOCOL-ADDENDUM-2.md) 3.

## The system

```text
client.py / experiments ──HTTP──► app :8440 ── app.db (requests, idempotency keys, cases, decisions, attempts)
                                   ├──► retrieval :8441 ── retrieval.db (articles = source, index = a copy)
                                   ├──► model     :8442 ── no state; 2 slots; scripted
                                   └──► payments  :8443 ── payments.db (charges, refunds, keys: the system of record)
```

| Service | Owns | Never |
|---|---|---|
| `app` | Request status and answers, `/ask` idempotency keys, each case's recorded decision and its *belief* about the refund; every timeout, retry, deadline and error category | Holds money or content; asks the model to decide again because a reply was lost |
| `retrieval` | Help-center articles (the source) and their history; the index, a copy | Updates the index by itself |
| `model` | Nothing | Stops a generation because its caller left |
| `payments` | Charges, refunds and refund keys, written in one transaction | Trusts the caller's view |

[docs/architecture.md](docs/architecture.md) has the request lifecycles, the five refund policies, the error categories, the faults, the log fields and the shutdown sequence. In short:

- **`POST /ask`** goes to retrieval (2 attempts × 0.5 s), then the model (3 attempts × 1.0 s, backoff 0.1 then 0.2 s), all inside one 2.5 s deadline.
  - Every attempt is cut at its time by a watchdog, so a slow reply can't outlast the deadline, and a cut anywhere in a reply is a timeout, never a reply.
  - The answer is `answered`, `degraded` (model failed: matching article titles, no invented answer) or `handed_over` (no sources).
  - A request id already used gets 409.
- **`POST /cases/CASE-311/refund`** has the model decide which charge to refund, then *claims* the decision. Only one decision per case is ever recorded, and a request that loses the claim uses the recorded one. The refund then goes to payments with an idempotency key.
  - Every attempt is classified `ok`, `rejected`, `not_reached` or `unknown`.
  - The case ends `refunded`, `rejected`, `not_sent` or `outcome_unknown`.
  - `outcome_unknown` is resolved by looking the key up in payments, never by asking the model again.

## Run it

```bash
cd python
python3 -m unittest discover -s tests -t .    # 33 tests, about 13 s (services in threads, plus one real process)
python3 run.py                                # every experiment once, about 45 s; writes ../runs/<UTC time>/
python3 report.py ../runs/<UTC time>          # checks every prediction: exit 1 if any fails, 2 if all pass but the run is invalid
python3 report.py ../runs/<UTC time> --negative-control   # two expectations changed on purpose: must FAIL, exit 1
python3 compare.py ../runs/<a> ../runs/<b> ../runs/<c>    # repeat runs: stable output identical? ranges of the rest
```

`python3 run.py --only E8` runs one experiment. Each experiment starts the services fresh on ports 8450–8453 and leaves its logs and databases under `runs/<stamp>/<experiment>/` (not committed).

**By hand** (ports 8440–8443):

```bash
python3 services.py up                      # start all four; logs in ../runs/live/logs
python3 services.py status
python3 client.py ask "How long does a refund for a duplicate charge take?" --id try-1
python3 services.py stop model              # SIGTERM: drains in-flight requests, then exits
python3 client.py ask "How long does a refund for a duplicate charge take?" --id try-2    # degraded
python3 timeline.py ../runs/live/logs try-2 # the request across every service's log
python3 services.py start model
python3 client.py fault payments refund commit_then_reset --times 1
python3 client.py refund CASE-311           # policy safe: payments holds 1 refund
python3 client.py refunds                   # what payments holds
python3 services.py down
rm -rf ../runs/live                         # fresh data for the next try
```

Each `--id` names one request; reusing one gets 409 `request_id_in_use`.

[docs/experiments.md](docs/experiments.md) gives every experiment: what is simulated, the commands to trigger it by hand, what the app does, what the logs show, and the lesson.

**Lint and format** (from the repository root): `ruff check 02-ai-systems-are-distributed-systems` and `ruff format --check 02-ai-systems-are-distributed-systems`. Both pass with Ruff 0.17.6.

## The runs described here

- **Three reported runs (v3)** on 2026-11-29: 06:11:32, 06:12:20 and 06:13:08 UTC, about 45 s each.
- **Setup:** Python 3.12.13 on macOS 26.7.3, Apple M4 Pro, on battery power, with other programs running (one-minute load average 2.2 to 2.7).
- **Calibration:** the median overshoot of a 50 ms sleep was 3.51, 4.30 and 3.54 ms (the protocol's limit is 5 ms). The median `/health` round trip was 0.34–0.42 ms.
- **Freezes:**
  - Inputs: `PROTOCOL.md` and `data/`, first hashed at 04:42:08 UTC before any code existed, then re-frozen at 04:59:19 after one configuration change (D1).
  - v1 code: frozen at 04:59:19.
  - Addendum 1: hashed at 05:56:01, before any code change. v2 inputs and code: frozen at 06:00:16.
  - Addendum 2: hashed at 06:09:11, before any code change. v3 inputs and code (29 files): frozen at 06:11:22.
  - Every reported run matched both of its freeze's manifests.
- **Runs not reported:** fourteen runs were made after the three freezes (7, 4 and 3), and five of them failed calibration. Four were v1 runs: three on battery power and one on AC. One was a v2 run, on battery. They are listed in `results/v1/invalid-runs.txt` and `results/v2/invalid-runs.txt`.
  - The cause wasn't established: other battery-powered runs, including the v3 runs above, calibrated as valid.
  - Every one of these runs passed every prediction its freeze had, with the same stable digests as that freeze's reported runs, so leaving them out changes no result.
- **Tests:** the unit tests also pass on Python 3.14.7. No Python 3.10 was available to run them on. The code avoids 3.11+ features, and Ruff checks syntax against 3.10.

## Results

**Predictions:**
- 76 per run (60 from PROTOCOL.md, 13 from addendum 1, 3 from addendum 2), and every run passed all 76.
- **The 60 original checks:** their stable section is byte-identical to v1's (SHA-256 `c14556ec…`) in every v2 and v3 run. The fixes changed nothing those checks see.
- **Addendum 1's 13 checks:** byte-identical to v2's (`0d73ba2c…`).
- **Addendum 2's 3 checks:** identical across the three runs (`7f7c0b1b…`).
- **N1, the control row in each run** (E8a's setup without the fault): 1 attempt, 1 refund. The duplicate in E8a comes from the lost reply, not from the code path.
- **The negative control** (`report.py --negative-control`, run 3) reports its two changed expectations as FAIL and exits 1.

Times are ranges across the three v3 runs (`results/compare.txt`). Counts are the same in every run unless a range is given.

### Failure, partial failure, retries (E1–E6, E11, E15)

| Experiment | What the client got | What the logs show | Reply time |
|---|---|---|---|
| E1 normal | `answered`; refund `refunded` (PAY-5006) | the question's request id in 3 logs (app, retrieval, model); the refund's in 3 (app, model, payments); 1 attempt per call | 0.209–0.210 s; 0.238–0.240 s |
| E2 model stopped | `degraded`, listing "Duplicate charges" | model: `connection_refused` ×3, `reached=no`; retrieval: 1 ok | 0.311–0.318 s |
| E3 retrieval stopped | `handed_over`; model served 0 generations. The refund still `refunded` | retrieval: `connection_refused` ×2 | 0.056–0.059 s |
| E4 model slow (3.0 s) | `degraded` at the 2.5 s deadline | attempt timeouts 1.0, 1.0, then 0.186–0.189 s (what was left); all 3 generations finished after the reply (+0.50, +1.61, +3.50–3.51 s), each `client_gone=True`; the third waited 691–694 ms for a slot | 2.507 s |
| E5 two 503s | `answered` on attempt 3 | `http_5xx`, `http_5xx`, ok; backoffs 100 and 200 ms | 0.518–0.521 s |
| E6 503 every time | `degraded` after exactly 3 attempts | model served 3 requests, all 503 | 0.313–0.317 s |
| E11 reply body sent one byte per 0.04 s | `degraded` at the deadline | 3 timeouts: the attempts lasted 1,000.5–1,005.2, 1,003.6–1,005.3 and 184.7–189.5 ms against timeouts of 1.0, 1.0 and 0.182–0.187 s | 2.504–2.508 s |
| E15 whole reply (status line, headers, body) sent one byte per 0.04 s | HTTP 200 `degraded` at the deadline, no app error | 3 timeouts: 1,000.5–1,004.8, 1,001.3–1,005.3 and 183.0–188.8 ms | 2.504–2.507 s |

E2 and E4 are the same outcome for the user (`degraded`) at very different speeds. A refused connection fails in about the length of the backoffs, while a slow dependency takes the whole deadline. E4's model log shows three full generations that nobody received, and the third waited for a slot that the abandoned first two were still holding.

E11 is the case a socket timeout alone doesn't catch. Bytes keep arriving, so the socket is never silent for a whole second; a generate reply is about 300 bytes, about 12 s at this rate. The attempt's watchdog cuts each attempt at its time. Under the v1 code, the reviewer's probe showed a call running 3.69 s against a 2.5 s deadline. E15 is the case the first watchdog got wrong: under v2, a cut in the headers looked like a complete reply with an empty body, the call reported success, and the app answered HTTP 500.

From v3 run 1, the app gives up while the model keeps working (E4):

```text
+   1002.2 ms  app    dependency.call  dependency=model op=generate attempt=1 timeout_s=1.0 ... error_category=timeout reached=maybe
+   2108.8 ms  app    dependency.call  dependency=model op=generate attempt=2 timeout_s=1.0 ... error_category=timeout reached=maybe
+   2503.3 ms  app    dependency.call  dependency=model op=generate attempt=3 timeout_s=0.186 ... error_category=timeout reached=maybe
+   2504.9 ms  app    request.completed  kind=ask state=degraded duration_ms=2503.4
+   3006.8 ms  model  served  op=generate attempt=1 status=200 ... client_gone=True queue_wait_ms=0.0
+   4111.3 ms  model  served  op=generate attempt=2 status=200 ... client_gone=True queue_wait_ms=0.0
+   6012.1 ms  model  served  op=generate attempt=3 status=200 ... client_gone=True queue_wait_ms=691.1
```

### Duplicate questions (E7, E13)

In E7, the client's timeout is 0.5 s and the first generation takes 0.8 s.

| | Client sends | App holds | Model generations | Notes |
|---|---|---|---|---|
| E7a no key | 2 (the first timed out at 0.501–0.502 s) | 2 requests, both `answered` | 2 | the two stored answers are worded differently; the first was answered although its client saw a timeout |
| E7b with a key | 3: timeout, 409 `in_progress`, 200 `Idempotent-Replayed: true` with the first request's id | 1 request | 1 | |
| E7c same key, other question | 1 | — | 0 new | 422 `idempotency_key_reused` |
| E13 the same request id sent again | 5: `r1` → 200; `r1` again → 409 `request_id_in_use`; `r1` with key K2 → 409, and K2 isn't claimed; `r2` with K2 → 200; `r2` with K2 again → 200 replayed | 2 requests | 2 | no 5xx, no `error` event. Under v1, the second send gave 500, and K2 stayed claimed for good |

### A refund whose reply was lost (E8, E12)

CASE-311: the customer was charged twice ($25, PAY-5006 and PAY-5007), and a person approved refunding one charge. The fault hits the first `POST /refunds` of each row.

| Row | Policy | Fault | Attempts the app saw | App's state | Payments holds |
|---|---|---|---|---|---|
| E8a | no key, blind retry, no amount check | commit, then reset | reset, 201 | refunded | **2** (both PAY-5006) |
| E8b | no key, blind retry, amount check | commit, then reset | reset, 409 `exceeds_refundable` | **rejected** | 1 |
| E8c | new key per attempt, no amount check | commit, then reset | reset, 201 | refunded | **2** |
| E8d | `safe` (one key) | commit, then reset | reset, 200 replayed | refunded | 1 |
| E8e | `safe` | commit, then 2.0 s before replying | timeout, 200 replayed | refunded | 1 |
| E8f | `lookup_only` | commit, then reset | reset; the lookup finds it | refunded | 1 |
| E8g | retry re-decides (script PAY-5006, PAY-5007) | commit, then reset | reset, 201; 2 decisions | refunded | **2: PAY-5006 and PAY-5007** |
| E8h | `safe`, same script | commit, then reset | reset, 200 replayed; 1 decision | refunded | 1 (PAY-5006) |
| E8i | `safe` | payments stopped | refused ×3 | not_sent | 0 |
| E8j | `lookup_only`, then reconcile | 1.5 s before the commit | timeout; the lookup finds **0** | **outcome_unknown**, then refunded after reconcile | 1 |
| E8k | `safe` | 1.5 s before the commit | timeout, 201; the first request reaches its transaction later and is replayed to nobody | refunded | 1 |
| N1 | no key, no amount check (control) | none | 201 | refunded | 1 |

The amount check is off in three rows: E8a, E8c and N1.

**E12: two `safe` refunds for CASE-311 at the same moment**, with the model scripted PAY-5006 then PAY-5007, three trials per run.
- In every trial of every run:
  - the model made 2 decisions;
  - the app recorded 1 decision, and logged the other as `decision.discarded`;
  - both requests ended `refunded` on the recorded charge;
  - payments held 1 refund.
- Which request wins isn't predicted. In the v3 runs, the request that chose PAY-5006 won every trial; in the v2 runs the winner varied. Either charge is a valid refund of the duplicate.
- Under v1, the reviewer's probe on the same race got 2 recorded decisions. One customer was told the refund was declined, and the case ended `rejected`, or `refunded` against the wrong charge.

What the rows show:

- **The same lost reply leaves 1 or 2 refunds, depending only on the caller's policy.**
  - A stable key, sent on every attempt and enforced in payments' transaction (E8d, E8e, E8k), leaves 1. So does looking the key up (E8f, E8j).
  - No key (E8a), a new key per attempt (E8c), or a retry that asks the model again (E8g) leaves 2.
  - The result is what each side holds: the app sent 2 requests, and payments holds 1 refund. Nothing here makes a request run exactly once.
- **An amount check is not a substitute.** In E8b it stopped the second refund. But the app then recorded `rejected` and told the customer the refund was declined, while payments held the refund. The two services disagreed until someone looked.
- **In an AI system a retry can re-decide** (E8g). The model chose a different charge on the retry. The key, derived from the decision, was new, and the amount check didn't apply to a different charge. The customer was refunded for both charges, one of which they owed.
  - Recording the decision before acting (E8h) left one refund on the decided charge.
  - Recording has to be a claim (E12): reading "no decision yet" and then writing one isn't safe when two requests do it at once.
- **"Not found" isn't "didn't happen"** (E8j). The lookup right after the timeout found nothing, because the refund was still on its way. The app kept `outcome_unknown` rather than `failed`, and a reconcile 1.0 s later found the refund.
- **Only a refused connection is a known failure** (E8i): `not_sent`, 0 refunds.

From v3 run 1, E8a and E8d side by side (abridged). Both runs look the same from the app's side until attempt 2:

```text
E8a (no key)
+  231.8 ms  payments  served           op=refund attempt=1 status=reset refund_id=R-1 charge_id=PAY-5006 committed=True
+  232.6 ms  app       dependency.call  op=refund attempt=1 outcome=unknown error_category=connection_reset reached=maybe
+  358.1 ms  payments  served           op=refund attempt=2 status=201 refund_id=R-2 charge_id=PAY-5006 committed=True
+  360.6 ms  app       request.completed  state=refunded attempts=2

E8d (safe: key CASE-311:refund)
+  232.7 ms  payments  served           op=refund attempt=1 status=reset refund_id=R-1 idempotency_key=CASE-311:refund committed=True
+  233.3 ms  app       dependency.call  op=refund attempt=1 outcome=unknown error_category=connection_reset reached=maybe
+  359.9 ms  payments  served           op=refund attempt=2 status=200 idempotency_key=CASE-311:refund refund_id=R-1 replayed=True
+  362.2 ms  app       request.completed  state=refunded attempts=2
```

E8j, from v3 run 1: the lookup at 1214 ms finds nothing, and the refund commits at 1739 ms, after the app has replied:

```text
+ 1212.8 ms  app       dependency.call   op=refund attempt=1 outcome=unknown error_category=timeout reached=maybe
+ 1214.1 ms  app       refund.lookup     idempotency_key=CASE-311:refund found=0
+ 1214.8 ms  app       request.completed state=outcome_unknown policy=lookup_only
+ 1738.7 ms  payments  served            op=refund attempt=1 status=201 client_gone=True refund_id=R-1 committed=True
```

### A shared dependency (E9)

The model has 2 slots and each generation takes 0.2 s.

| Clients at once | Answered | Degraded | Generations served | Abandoned (`client_gone`) | Longest model queue wait | Retrieval: own handling / call seen by the app | Reply time (min / median / max) |
|---|---|---|---|---|---|---|---|
| 2 | 2 | 0 | 2 | 0 | 0 ms | 0.4–0.6 ms / 0.8–1.3 ms | 0.21 s for both |
| 16 | 14 | 2 | 24 | 10 | 1,366–1,372 ms | 0.4–0.7 ms / 0.9–1.1 ms | 0.21 / 1.02–1.03 / 2.57 s |

With 16 clients, requests queued at the model past the app's 1.0 s timeout. The app retried, so the model served 24 generations for 16 questions, 10 of them for requests the app had already abandoned. Calls to retrieval stayed under 1.5 ms throughout. The counts happened to match in all three v3 runs, but they can vary, because the order in which threads get the model's slots isn't fixed: the six v1 and v2 reported runs gave 12–14 answered, 2–4 degraded, 24–28 generations and 10–16 abandoned. The predictions are inequalities, and they held in every run.

### The index is a copy (E10, E14; secondary)

| | Result |
|---|---|
| E10a: price edited in the source ($25 → $30), no rebuild | the answer says $25 and cites `hc-pro-plan` version 1; `/index/status` lists it (indexed 1, source 2). After `POST /reindex`: $30, version 2, nothing stale |
| E10b: edit (v2) then delete (v3) of the holiday discount, events delivered delete first | arrival order: the index holds v2 again, and the answer quotes the withdrawn discount. Versioned: the edit is ignored (logged `ignored_stale_event`), the index holds a tombstone at v3, and the answer cites only `hc-pro-plan` |
| E14: versioned delete (v3), then a full rebuild, then the late edit (v2) | the tombstone survives the rebuild at v3, the late edit is ignored, and the answer cites no `hc-holiday-discount`. Under v1, the rebuild dropped the tombstone and the late edit brought the article back |

## Review and addenda

The delegated review ran on 2026-11-29, in three rounds.

**Round 1** re-ran the v1 demo from a scratch copy and got the same digest, the same counts and timings in range. It also checked every number and quote in the article against the results and sources. Its four code findings were each confirmed with its own probe, and then by the author against the frozen code:

| | Finding | Fix (PROTOCOL-ADDENDUM-1) | Scenario |
|---|---|---|---|
| A1 (high) | Two concurrent refunds each recorded their own decision: one customer was told "declined", and the case ended against the wrong charge, while payments' key kept the money right | Recording a decision is a claim (`... WHERE decision_charge IS NULL`); the loser uses the recorded decision | E12 |
| A2 (medium) | A reused `X-Request-Id` gave 500, and with a key left that key claimed for good | The key claim and the request row are written in one transaction; a used id gets 409 and claims nothing | E13 |
| A3 (medium) | An attempt's timeout limited silence, not duration: a reply sent a byte at a time ran 3.69 s against a 2.5 s deadline | A watchdog shuts each attempt's socket at its time; a `drip` fault mode | E11 |
| A4 (low–medium) | A full rebuild dropped tombstones, so a late edit could bring a deleted article back | Rebuilds keep a tombstone for every article deleted in the source | E14 |

Also changed: the `error` log event keeps only the exception type (A5); E9 reports the app-side retrieval call (A6).

**Round 2** re-ran its probes against v2. A1, A2 and A4 were resolved, and the v2 results reproduced. It found:

| | Finding | Fix (PROTOCOL-ADDENDUM-2) | Scenario |
|---|---|---|---|
| B1 (medium) | The watchdog's cut during the status line or headers was reported as success with an empty body; the app answered HTTP 500 (`KeyError`) instead of `degraded`, and a refund could have been recorded from a reply never read | A cut anywhere is a timeout; a 2xx with an empty body is `invalid_response`; a `drip_all` fault mode | E15 |
| B2 (low) | A request that raised after admission stayed `received` for good | It ends `failed`, in the transaction that frees its key | a test |
| B3 (low) | The claim and the key protect a case only if every request for it uses them | Documented in `docs/architecture.md` | — |
| B4 (low) | `report.py` exited 0 for an invalid run | Exit 2 when every prediction passes but the run is invalid | — |

**Round 3** re-ran every probe against v3 and probed the B1 change: replies completing just before the timer, cut error bodies, refunds whose replies were cut. All of round 2's findings were resolved, and nothing new was found. Two notes it left are documented here:
- A reply that completes within about 5 ms of an attempt's deadline can be counted as a timeout, which errs toward "unknown".
- The `drip` faults apply to successful replies only; error replies are sent whole.

The reviewer's text findings were applied to this README, the docs and the article.

## Limits

- **One machine.**
  - Every process shares one clock, so `timeline.py` can merge logs by time. Across machines it couldn't, and a real system propagates trace and span ids instead (#34).
  - Loopback networking doesn't drop or reorder packets. Every network failure here is injected.
  - The demo has no proxy or load balancer. In a real deployment, a 502, 503 or 504 may come from one that never reached the service.
- **The stand-ins decide the outcomes.**
  - The model alternates two wordings, and its decision script makes the E8g retry choose another charge. The demo shows the consequence of a different output, not how likely one is from a real model.
  - Payments behaves the way its code says; real payment APIs document their own rules.
- **Tests and addenda show the fixes work in these scenarios, not that the code is complete.** The review found four defects that 60 passing checks didn't, and then one in the first fix that 73 passing checks didn't.
- **Not implemented, on purpose** (each is another article):
  - a lease or expiry on an `in_progress` key or an unfinished case, so a crashed app can't leave them claimed (#38, #46, #47);
  - queues and workers (#46);
  - 202-and-poll for slow work (#45);
  - durable workflows (#47);
  - state across many services (#48);
  - admission control and fairness (#53);
  - circuit breakers and retry budgets (#37);
  - approval of the refund by a person (#39, #40);
  - authentication between services (#39).
- **Timing numbers** are this laptop's, with other programs running. The counts don't depend on timing, except E9's and the winner of E12's race, which are given as ranges or not predicted.

## Files

| Path | What it is |
|---|---|
| `PROTOCOL.md`, `PROTOCOL-ADDENDUM-1.md`, `PROTOCOL-ADDENDUM-2.md` | The questions, the system, every fault and every prediction, written before any code; each review round's findings, fixes and new predictions, written before the fixes |
| `data/config.json` | Every port, timeout, attempt limit, backoff, deadline, capacity, generation time and experiment fault |
| `data/helpcenter.json`, `data/billing.json` | Fixtures: six help-center articles and two edits; three charges and the approved case |
| `python/shared/` | `calls.py` (HTTP client, error categories, the attempt watchdog, retries, deadline), `service.py` (server, faults, admin, graceful shutdown), `log.py`, `db.py`, `config.py`, `text.py` |
| `python/app/`, `retrieval/`, `model/`, `payments/` | The four services (`python3 -m <service>.server`) |
| `python/services.py` | Start and stop the services; the `Cluster` the experiments use |
| `python/client.py`, `python/timeline.py` | The reader's client; one request across every log |
| `python/experiments.py`, `run.py`, `report.py`, `compare.py`, `freeze.py` | Experiments, run, check, compare, freeze |
| `python/tests/` | 33 tests: error categories and the watchdog against real sockets (including cuts in the headers and replies without a length), the retry policy with a fake clock, each service's rules, the app end to end (including the review's app-level cases), and a real process drained by SIGTERM |
| `docs/architecture.md`, `docs/experiments.md` | The design in detail; each experiment by hand |
| `results/freeze-inputs-v1.json` | The input hashes before any code |
| `results/freeze-addendum-1.json`, `freeze-addendum-2.json` | Each addendum's hash before its fixes |
| `results/freeze-inputs.json`, `results/freeze.json` | The v3 input and code hashes before the reported runs |
| `results/report-run1.txt` … `report-run3.txt`, `compare.txt`, `negative-control.txt`, `observations-run1.json`, `invalid-runs.txt` | The reported v3 runs |
| `results/v1/`, `results/v2/` | The earlier runs, freezes and invalid runs, unchanged |

## Development changes before the first code freeze

Found in development runs and tests, fixed before the v1 freeze:
- `shared/http.py` became `shared/calls.py`, and `trace.py` became `timeline.py`, so neither shadows a standard-library module. PROTOCOL.md still says `trace.py`.
- `urllib` sends header names capitalised (`Idempotency-key`), so the services read headers case-insensitively.
- `GET /index/entries/{id}` was added to retrieval, so P10b's tombstone can be observed directly.
- **A real bug:** retrieval put a field named `op` into its log line for applied index events. That collided with the line's own `op`, so the service raised an exception after replying, and the log line was lost. Tests found it. The field is now `event_op`, and the service base renames any colliding field instead of failing.

## Deviations from PROTOCOL.md

- **D1. E7's slowed generation is 0.8 s, not 1.0 s.**
  - **What happened:** in the first development run, the 1.0 s generation equalled the app's own 1.0 s model timeout. The app's attempt timed out and retried inside the first request, so E7a showed 3 generations and E7b 2, instead of 2 and 1.
  - **Why that mattered:** the extra generation came from the configuration, not from the duplicate delivery the experiment is about.
  - **The fix:** 0.8 s is still longer than the client's 0.5 s timeout and shorter than the app's.
  - **Records:** changed in `data/config.json` before the code freeze. The original hashes are in `results/freeze-inputs-v1.json`. `PROTOCOL.md` is unchanged and still says 1.0 s.
- **D2. An extra validity condition: no traceback in any service's stderr.** Added after the logging bug above had gone unnoticed in a development run. A run with a traceback is reported as invalid, as a failed calibration is.
- **D3. Not every post-freeze run is valid.** Five post-freeze runs failed the calibration rule: four in v1, one in v2, none in v3. The three valid runs of each freeze are its reported ones, and every invalid run is listed.
- **D4. Formatting.** `ruff format` was applied to this demo only. The repository's other demo isn't formatted with it, and the root configuration sets no formatter.
- **D5. PROTOCOL-ADDENDUM-1.** The review's four code defects were fixed after the v1 freeze. The process:
  1. the addendum was written and hashed before any code change;
  2. the v1 results were moved to `results/v1/`;
  3. inputs and code were re-frozen;
  4. three new runs were made.

  `PROTOCOL.md`'s "a request without a key is always a new request" now reads "unless its `X-Request-Id` is already taken, which gets 409". `freeze.py`'s docstring was corrected in the same freeze: the manifest taken before any code is `freeze-inputs-v1.json`.
- **D6. PROTOCOL-ADDENDUM-2.** Round 2's findings were fixed the same way: the addendum was hashed before any code change, the v2 results were moved to `results/v2/`, inputs and code were re-frozen, and three new runs were made. `report.py`'s exit codes changed (B4): 1 for a failed prediction, 2 for an invalid run where everything passed.
