# Protocol

Written on 2026-11-29, before any code for this demo existed. `results/freeze-inputs.json` records the SHA-256 of this file and of the three files in `data/`, taken before the first line of code was written. `results/freeze.json` will record the code's hashes, taken before the first reported run. Every run checks both. If anything here has to change after a freeze, the README records it under "Deviations"; this file is not edited.

Development runs (single experiments, and full runs used to debug the report code) are allowed before the code freeze. They are not reported.

The design was approved by the user on 2026-11-29 (the article's Stage A): the support assistant from the series, four services as separate OS processes on loopback HTTP, Python standard library only, a scripted model and no real one, experiments E1–E10 with E10 kept secondary, no claim of exactly-once execution. A prediction the results contradict is reported as FAIL and discussed. It is never adjusted after seeing the output.

## Question

Article #44 claims that an AI application is a distributed system: every model call, retrieval and tool call is a message to another process, so the application inherits partial failure, unknown outcomes, duplicates, copies of data that drift and events that arrive out of order. With four real processes on one machine and faults injected on purpose, what can be observed about:

1. how a caller tells apart a request that never reached a service, one that reached it and timed out, and one that succeeded but whose reply was lost (E2, E4, E8);
2. what the application does when one dependency is down and the others are healthy (E2, E3);
3. what bounded retries and one deadline per request do with a transient and a persistent failure (E4, E5, E6);
4. what a duplicate delivery of the same request does, with and without an idempotency key (E7, E8);
5. what a refund whose reply was lost leaves in the payment system under different retry policies, and what the application believes happened (E8);
6. what concurrent requests do to each other through one shared dependency with limited capacity (E9);
7. what an index that is a copy of the help center serves after the source changes, and what applying changes in arrival order does (E10, secondary);
8. whether one request can be followed across every process's log (all experiments).

## What is simulated, configured, measured and documented

- **Real:** four OS processes (`app`, `retrieval`, `model`, `payments`), each a `ThreadingHTTPServer` bound to 127.0.0.1, talking HTTP/1.0 through `urllib`. Each service with state keeps it in its own SQLite file. Connection refusals are real (the process is stopped). Timeouts are real (`urllib`'s socket timeout fires). A lost reply is a real closed connection.
- **Simulated:** the model and the payment system. The model is a scripted stand-in: a fixed generation time, a fixed number of concurrent slots, answers built from the retrieved text, a decision that follows a configured script. It runs no inference. **No number here says anything about a real model provider or payment API.** The payment service follows the shape of documented idempotent payment APIs (a key stored with the result in the same transaction, a repeat returns the saved result, the same key with a different body is rejected); it is not any provider's implementation.
- **Injected:** every failure, through a loopback-only `/admin/faults` endpoint on each service, applied to a counted number of requests (deterministic), or by stopping a process.
- **Configured:** every timeout, attempt limit, backoff, deadline, capacity, generation time and fault, in `data/config.json`. Fixtures in `data/helpcenter.json` and `data/billing.json`.
- **Measured:** each service's JSON Lines log (event, request id, attempt, duration, outcome, error category, queue wait); the application's stored state; the rows the payment service holds; the reply the client got and how long it took (`time.monotonic()` in the client, `time.time()` in the logs, one machine and one clock).
- **Documented (not tested here):** what real providers and payment APIs do. Article #44 quotes their documentation.

## The system

```text
client (experiment code or client.py)
   │ HTTP, X-Request-Id, optional Idempotency-Key
   ▼
app :8450 ── app.db: requests, idempotency keys, cases, recorded decisions, refund attempts
   ├──► retrieval :8451 ── retrieval.db: articles (the source), article history, index (a copy)
   ├──► model     :8452 ── no state; capacity 2; scripted answers and decisions
   └──► payments  :8453 ── payments.db: charges, refunds, idempotency keys (the system of record for money)
```

Experiments use ports 8450–8453; `services.py up` for a reader uses 8440–8443; tests use 8460–8463.

### Where authoritative state lives

| State | Owner | Everyone else holds |
|---|---|---|
| A request's status and stored answer | app (`requests`) | nothing; ask `GET /requests/{id}` |
| A case's decision and refund status | app (`cases`, `refund_attempts`) | — |
| Whether money was refunded | payments (`refunds`) | the app's `cases.state` is the app's belief, which can be wrong (E8) |
| Help-center content | retrieval (`articles`, the source) | the index is a copy (E10) |

### Request lifecycles

**`POST /ask`** `{"question": ...}`
1. The app gives the request an id (or takes `X-Request-Id`), stores it as `received`. With an `Idempotency-Key`, it first claims the key (below).
2. `retrieval POST /search` (a read: retried on refused, timeout, reset or 5xx; 2 attempts; 0.5 s each).
3. No search result → `handed_over` (no model call). Search failed → `handed_over`.
4. `model POST /generate` (no business side effect: retried on refused, timeout, reset or 5xx; 3 attempts; 1.0 s each; backoff 0.1 then 0.2 s).
5. Success → `answered`. Model failed → `degraded`: a fixed message plus the titles of the matching articles, never an invented answer.
6. Every attempt's timeout is the smaller of its own timeout and what is left of the request's deadline (2.5 s from receipt). An attempt is not started with less than 0.05 s left.

**Idempotency at the app:** the key is claimed in `app.db` in one transaction with the SHA-256 of the body. A repeat of a claimed key: different body → 422 `idempotency_key_reused`; still running → 409 `in_progress` with `Retry-After`; finished → the stored response, with the header `Idempotent-Replayed: true` and the original request id. A request without a key is always a new request.

**`POST /cases/{case_id}/refund`** `{"policy": ...}` (the case is already approved by a person; approvals are articles #39 and #40)
1. Decide: ask the model which charge to refund (`model POST /decide`). Record the decision (charge, amount) in `app.db` before acting. If the case already has a recorded decision, use it (policy `safe`, `lookup_only`).
2. Act: `payments POST /refunds` `{"charge_id", "amount_cents"}`, 1.0 s timeout, within a 4.0 s deadline.
3. Classify each attempt: `ok` (201, or 200 replayed) · `rejected` (4xx) · `not_reached` (connection refused) · `unknown` (timeout, reset, 5xx).
4. The case ends as `refunded`, `rejected`, `not_sent` (every attempt was refused: the request never reached payments) or `outcome_unknown`. The reply to the customer for `outcome_unknown` says the refund is being checked; it never says it failed.
5. `POST /cases/{case_id}/reconcile` looks the refund up by the case's idempotency key (`payments GET /refunds?idempotency_key=`) and moves `outcome_unknown` to `refunded` if payments holds it. Not finding it doesn't move the case to failed: the original request may still be in flight (E8j).

**Refund policies** (`policy` in the request body; `safe` is the default and the only one a real system should use; the others are named anti-patterns for the experiments):

| Policy | Key sent to payments | On `unknown` | Model asked again on retry |
|---|---|---|---|
| `safe` | `{case_id}:refund`, the same on every attempt | retry with the same key (3 attempts, inside the deadline); still unknown → look up by key; still not found → `outcome_unknown` | no: the recorded decision is reused |
| `lookup_only` | `{case_id}:refund` | no retry; look up by key once | no |
| `naive` | none | retry (3 attempts) | no |
| `key_per_attempt` | a new random key per attempt | retry (3 attempts) | no |
| `redecide` | `{case_id}:{charge_id}`, derived from the decision | retry the whole step: ask the model again, then send | yes |

**Payments:** `POST /refunds` runs in one SQLite `BEGIN IMMEDIATE` transaction:
- with a key already stored: same body → 200 with the saved result and `"replayed": true`; different body → 422;
- if `enforce_refundable` is on, a refund that would take the charge's refunded total past its amount → 409 `exceeds_refundable` (real payment APIs reject over-refunds; E8a and E8c turn the check off to show what a blind retry does where no such check exists, for example partial refunds or credits);
- otherwise insert the refund (and the key) and commit → 201.

### Faults (configured per experiment)

| Mode | Where | What happens | What the caller sees |
|---|---|---|---|
| process stopped | any | SIGTERM, graceful drain, exit | `connection_refused`: the request never reached the service |
| `error` | any | reply with the status, before any work | `http_5xx` |
| `delay` | any | wait `seconds` before handling (the work happens after the wait) | `timeout` if longer than the caller's timeout; the work still happens later |
| `slow` | model | the generation takes `seconds` instead of the default, holding a capacity slot | `timeout` if longer than the caller's timeout; the model finishes anyway |
| `commit_then_reset` | payments | commit the refund, then close the connection without a reply | `connection_reset`: the work happened |
| `commit_then_delay` | payments | commit the refund, then wait `seconds` before replying | `timeout`: the work happened |

Each fault applies to the next `times` matching requests (`null`: until cleared). Faults and settings changed at runtime are logged by the service that holds them and can be read back with `GET /admin/faults` and `GET /admin/settings`.

### The model stand-in (scripted)

- `POST /generate`: waits for one of `capacity` (2) slots, holds it for `generate_s` (0.2 s), and answers with the sentence of the top source that shares the most terms with the question, prefixed by one of two wordings that alternate with each call the process serves (call 1, 3, 5... "According to ..."; call 2, 4, 6... "The help-center article ... says"). The alternation stands for a model's sampling variation; it is a script, not a measurement of how often real outputs differ.
- `POST /decide`: holds a slot for `decide_s` (0.2 s) and returns the next charge in its decision script (default: `PAY-5006` every time).
- Before sending a reply, it checks whether the caller has closed the connection and logs `client_gone`. It never stops work early: a client that leaves doesn't cancel a generation.

### The index (retrieval)

- `articles` is the source: edits (`PUT /articles/{id}`) and deletes (`DELETE /articles/{id}`) bump the article's version and append to `history`.
- The index is a copy, built from the source only by `POST /reindex` (a full rebuild) or by applying change events (`POST /index/apply`). Neither runs automatically, so how far the copy lags is set by the experiment.
- `POST /index/apply?mode=arrival` applies each event as it arrives. `mode=versioned` ignores an event whose version is not newer than the one the index holds, and keeps a tombstone for a delete.
- `GET /index/status` lists the articles whose indexed version differs from the source.
- Search: lowercase word terms, stop words removed, a trailing "s" removed from words longer than three letters; score = shared terms (title and body); results with score at least 2; top 2.

### Logs

Every service writes JSON Lines to its own file. Fields: `ts` (wall clock), `service`, `event`, `request_id`, and where they apply `op`, `dependency`, `attempt`, `timeout_s`, `duration_ms`, `outcome`, `error_category`, `status`, `queue_wait_ms`, `client_gone`, `state`. Error categories: `connection_refused`, `timeout`, `connection_reset`, `http_5xx`, `http_4xx`, `invalid_response`, `deadline_exceeded`. Question and answer text are never logged, only their length. `trace.py` merges the four logs for one request id.

## Calibration

Each run measures, before the experiments: 20 `time.sleep(0.05)` overshoots, and 20 `GET /health` round trips to a running app. A run is valid only if the median overshoot is at most 5 ms and the median round trip at most 20 ms. Timing tolerance: ±0.3 s where a prediction names a time.

## Experiments and predictions

Every experiment starts the four services fresh (new SQLite files, new logs, faults cleared) and stops them with SIGTERM at the end.

**P0 (every experiment):** every service stopped with SIGTERM exits with status 0 after draining its in-flight requests; no log file contains the text of any configured question.

### E1: Normal requests

- Ask `refund_time`. Then `POST /cases/CASE-311/refund` with policy `safe`.
- **P1.1:** the ask ends `answered`; its answer contains "5 to 10 business days"; its request id appears in the logs of app, retrieval and model (3 services), and in no payments log line.
- **P1.2:** the refund ends `refunded` for `PAY-5006`; its request id appears in the logs of app, model and payments (3 services); payments holds 1 refund.
- **P1.3:** no model reply was marked `client_gone`; one attempt per dependency call.

### E2: Model unavailable (process stopped)

- Stop the model process. Ask `refund_time`.
- **P2:** `degraded`; the reply lists the article "Duplicate charges"; model attempts 3, all `connection_refused`; retrieval 1 attempt, `ok`; the reply arrives in under 1.0 s (a refused connection fails fast; only the backoffs wait).

### E3: Retrieval unavailable (process stopped)

- Stop the retrieval process. Ask `refund_time`. Then refund CASE-311 (`safe`).
- **P3.1:** the ask ends `handed_over`; retrieval attempts 2, both `connection_refused`; the model served 0 generate calls (no answer without sources).
- **P3.2:** the refund ends `refunded`, and payments holds 1 refund: a path that doesn't need retrieval keeps working.

### E4: Model timeout and the deadline

- Model fault `slow` 3.0 s, 3 times. Ask `refund_time`. Then wait until the model has finished all work (up to 8 s).
- **P4.1:** `degraded`; model attempts 3, the last ending `timeout` or `deadline_exceeded`, none `ok`; the reply arrives within 2.5 s ± 0.3 s (the deadline, not 3 × 1.0 s plus backoff).
- **P4.2:** the model log shows 3 generations served, every one `client_gone`, every one finished after the app replied: the work continued after nobody was waiting.
- **P4.3:** the third attempt waited at least 0.4 s for a capacity slot, because the abandoned first two generations still held both slots.

### E5: Transient model failure

- Model fault `error` 503, 2 times. Ask `refund_time`.
- **P5:** `answered`; model attempts 3: `http_5xx`, `http_5xx`, `ok`; the backoffs (0.1 and 0.2 s) appear between attempts in the app log; the reply arrives in under 1.0 s.

### E6: Persistent model failure

- Model fault `error` 503, every time. Ask `refund_time`.
- **P6:** `degraded`; model attempts 3, all `http_5xx`, then no more (bounded); the model served exactly 3 generate requests; the reply arrives in under 1.0 s.

### E7: Duplicate delivery of `/ask`

The client's timeout is 0.5 s; the first model generation is slowed to 1.0 s, so the client gives up on its first send while the app is still working.

- **E7a, no key:** send, time out, send again (same body, no key).
  - **P7a:** the app holds 2 requests for one question, both `answered`; the model served 2 generations; the two stored answers differ in wording (the scripted alternation); the first request is `answered` in `GET /requests/{id}` although its client saw a timeout.
- **E7b, with a key:** send with `Idempotency-Key`, time out, send again; on 409 wait 0.6 s and send again, at most 6 sends.
  - **P7b:** at least one 409 `in_progress`; the final reply is 200 with `Idempotent-Replayed: true` and the first send's request id; the app holds 1 request; the model served 1 generation.
- **E7c, same key, different question:**
  - **P7c:** 422 `idempotency_key_reused`; no new model call.

### E8: A refund whose reply is lost (the article's central case)

Each row starts fresh services. The fault applies to the first `POST /refunds` only. "Payments holds" counts the rows in payments' `refunds` table at the end of the row. The model's decision script is `PAY-5006` unless stated.

| Row | Policy | Fault | Prediction |
|---|---|---|---|
| E8a | `naive`, refundable check off | `commit_then_reset` | app attempts 2 (`connection_reset`, then `ok`); app state `refunded`; **payments holds 2 refunds, both on PAY-5006** |
| E8b | `naive`, check on | `commit_then_reset` | attempts 2 (`connection_reset`, then 409 `exceeds_refundable`); app state `rejected`; **payments holds 1 refund**: the app believes it failed, payments holds the refund |
| E8c | `key_per_attempt`, check off | `commit_then_reset` | attempts 2; two different keys; app state `refunded`; **payments holds 2 refunds** |
| E8d | `safe` | `commit_then_reset` | attempts 2 (`connection_reset`, then `ok` with `replayed: true`); app state `refunded`; **payments holds 1 refund** |
| E8e | `safe` | `commit_then_delay` 2.0 s | attempts 2 (`timeout`, then `ok`, replayed); app state `refunded`; payments holds 1 refund |
| E8f | `lookup_only` | `commit_then_reset` | attempts 1 (`connection_reset`); the lookup by key finds the refund; app state `refunded`; payments holds 1 refund |
| E8g | `redecide`, script PAY-5006 then PAY-5007 | `commit_then_reset` | attempts 2; model decisions 2; **payments holds 2 refunds, one on PAY-5006 and one on PAY-5007**; the refundable check doesn't catch it (different charges) and neither do the keys (different decisions) |
| E8h | `safe`, the same script | `commit_then_reset` | model decisions 1; payments holds 1 refund, on PAY-5006 |
| E8i | `safe` | payments stopped | attempts 3, all `connection_refused`; app state `not_sent`; payments (restarted on the same file) holds 0 refunds |
| E8j | `lookup_only`, then reconcile | `delay` 1.5 s before the commit | attempt 1 `timeout`; the lookup made right after it finds nothing; app state `outcome_unknown` (not `rejected`, not `not_sent`); payments then commits; a reconcile 1.0 s after the reply moves the case to `refunded`; payments holds 1 refund |
| E8k | `safe` | `delay` 1.5 s before the commit | attempt 1 `timeout`, attempt 2 `ok` (not replayed: it commits first); the first request reaches its transaction later and gets the saved result (payments logs `replayed`); app state `refunded`; payments holds 1 refund |

- **P8 (each row):** the prediction in the table.
- **P8.x (across rows):** a stable key sent on every attempt (E8d, E8e, E8k) or a lookup (E8f, E8j) leaves 1 refund; no key (E8a), a new key per attempt (E8c) or a new decision (E8g) leaves 2 where no other check stops them.
- **Phrasing rule:** results are stated as "the app sent N requests; payments holds M refunds", never as "the refund ran exactly once".

### E9: Concurrent requests on a shared dependency

- `n` clients ask `refund_time` at the same moment, for n = 2 and n = 16. Model capacity 2, generation 0.2 s. After the replies, wait 4.0 s for the model to drain.
- **P9.1 (n = 2):** all `answered`; the longest queue wait at the model is under 0.1 s.
- **P9.2 (n = 16):** the longest queue wait at the model is at least 1.0 s; at least one request ends `degraded`; the model served more generate requests than there were questions (retries after timeouts); at least one generation was `client_gone` (work the app had already abandoned); the longest retrieval call stays under 0.1 s (the dependency that isn't shared isn't slowed).
- Reported, not predicted: per-request latency, how many answered and degraded, generations served, `client_gone` count.

### E10: The index is a copy (secondary)

- **E10a, stale copy:** edit `hc-pro-plan` in the source ($25 → $30). Ask `price`. Then `POST /reindex` and ask again.
  - **P10a:** before the rebuild, the answer contains "$25", its source is `hc-pro-plan` version 1, and `GET /index/status` lists `hc-pro-plan` (indexed 1, source 2); after it, the answer contains "$30", version 2, and the status lists nothing.
- **E10b, out of order:** edit `hc-holiday-discount` (version 2), then delete it (version 3). Deliver the two change events to `/index/apply` in reverse order (the delete first), once with `mode=arrival` and once, on fresh services, with `mode=versioned`. Then ask `discount`.
  - **P10b:** with `arrival`, the deleted article is back in the index (version 2) and the answer quotes it; with `versioned`, the older edit is ignored (logged), the index holds a tombstone at version 3, and the ask ends `handed_over` or cites no `hc-holiday-discount` source.

### Negative controls

- **N1 (each run):** E8a's setup without the fault. Prediction: attempts 1, payments holds 1 refund. The duplicate in E8a comes from the lost reply, not from the code path.
- **N2:** `report.py --negative-control` re-runs the checks with two expectations changed on purpose: E8a expects 1 refund, and E7b expects 2 generations. It must report both as FAIL and exit 1.

## Repeats

Three full runs after the code freeze, on the same machine, with nothing else deliberately running. The report's stable section (every PASS/FAIL line and the counts that don't depend on timing: states, attempts, error categories, refunds held, generations served in E1–E8 and E10) is compared by SHA-256 across the runs. Measured times and E9's counts vary from run to run and are reported as ranges. A prediction that passes in some runs and fails in others is reported as unstable, with its numbers.
