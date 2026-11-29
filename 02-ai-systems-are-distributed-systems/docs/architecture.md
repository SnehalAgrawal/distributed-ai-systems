# Architecture

The support assistant from the series, split into four services that run as separate OS processes and talk HTTP over 127.0.0.1. It is small on purpose: a reader should be able to hold all of it in their head, and every boundary in it is there because a failure crosses it.

```text
                      client (client.py, or the experiments)
                         │  HTTP · X-Request-Id · Idempotency-Key (optional)
                         ▼
                ┌──────────────────┐
                │ app        :8440 │  app.db: requests, idempotency keys, cases,
                │                  │          recorded decisions, refund attempts
                └──┬──────┬──────┬─┘
        search     │      │      │   refunds, lookups
     ┌─────────────┘      │      └──────────────┐
     ▼                    ▼                     ▼
┌──────────────────┐ ┌──────────────────┐ ┌──────────────────┐
│ retrieval  :8441 │ │ model      :8442 │ │ payments   :8443 │
│ retrieval.db:    │ │ no state         │ │ payments.db:     │
│ articles (source)│ │ capacity: 2      │ │ charges, refunds,│
│ history, index   │ │ scripted         │ │ idempotency keys │
│ (a copy)         │ │                  │ │ (system of record)│
└──────────────────┘ └──────────────────┘ └──────────────────┘
```

Ports 8440–8443 are for `services.py up`. The experiments use 8450–8453 and the subprocess test 8460–8463, so a reader's running copy and a measured run never collide.

## The services

| Service | Responsibility | Owns (authoritative) | Never |
|---|---|---|---|
| `app` | The only service a client talks to. Coordinates the others, applies timeouts, retries and one deadline per request, classifies every failure, decides what the user is told | Request status and stored answers; idempotency keys for `/ask`; each case's recorded decision and the app's belief about its refund | Holds money or help-center content; asks the model to decide again because a reply was lost (policy `safe`) |
| `retrieval` | Search over the help center | The articles (the source) and their change history | Updates its index by itself: the index changes only on `POST /reindex` (a full rebuild that keeps a tombstone for every deleted article) or `POST /index/apply` |
| `model` | A stand-in for a hosted model: slow, capacity-limited, scripted | Nothing | Stops a generation because the caller left |
| `payments` | Refunds | Charges, refunds and refund idempotency keys, written in one transaction | Trusts the caller's idea of what happened |

Each service is one `ThreadingHTTPServer` bound to 127.0.0.1 (`shared/service.py`), one thread per request, HTTP/1.0 (one request per connection). Services with state keep it in their own SQLite file; no service reads another's file.

## Where the truth lives

| Question | Ask | Not |
|---|---|---|
| Did the refund happen? | `payments GET /refunds?idempotency_key=...` | the app's `cases.state`, which is what the app believes from the replies it got |
| What did this request return? | `app GET /requests/{id}` | the client's own memory, which may be a timeout |
| What does the help center say? | `retrieval GET /articles/{id}` (the source) | a search result, which comes from the index, a copy |
| Is the index behind? | `retrieval GET /index/status` | — |

## Request lifecycles

### `POST /ask`

1. The app takes the caller's `X-Request-Id` or makes one. In one transaction it checks the `Idempotency-Key` (if any), checks the request id, and stores the request as `received` together with the key claim (with the SHA-256 of the body):
   - a new key and a new id: this request owns the key;
   - a request id already used (and no known key): 409 `request_id_in_use`, and nothing is claimed;
   - the same key, a different body: 422 `idempotency_key_reused`;
   - the same key, still running: 409 `in_progress` with `Retry-After`;
   - the same key, finished: the stored response, `Idempotent-Replayed: true`, and the original request id.
2. `retrieval POST /search`. A read, so retried: 2 attempts, 0.5 s each, on refused, timeout, reset or 5xx.
3. Search failed → `handed_over` (`retrieval_unavailable`). No results → `handed_over` (`no_sources`). Neither calls the model: no answer without sources.
4. `model POST /generate`. No business side effect, so retried: 3 attempts, 1.0 s each, backoff 0.1 s then 0.2 s.
5. Success → `answered`. Failure → `degraded`: a fixed message and the titles of the matching articles.

Every attempt's timeout is the smaller of its own timeout and what is left of the request's 2.5 s deadline, and no attempt starts with less than 0.05 s left. A socket timeout only limits silence (a reply that arrives a byte at a time never trips it), so each attempt also has a watchdog that shuts its socket down when its time is up (`shared/calls.py`; addendum 1, A3, scenario E11). If the watchdog cut an attempt anywhere (status line, headers or body), the attempt is a timeout, whatever the HTTP library made of the cut connection; and a 2xx reply with an empty body is `invalid_response` (addendum 2, B1, scenario E15). A request that fails inside the app ends `failed` and frees its key (B2).

### `POST /cases/{case_id}/refund`

The case (CASE-311: the customer was charged twice for invoice INV-2026-10, PAY-5006 and PAY-5007, $25 each) is already approved by a person; approvals are articles #39 and #40.

1. **Decide.** `model POST /decide` returns which charge to refund. The app checks it is one of the case's charges and the approved amount, then records it in `app.db` **before acting**. Recording is a claim: `UPDATE ... WHERE decision_charge IS NULL`. When two requests decide at once, the one whose write succeeds records its decision, and the other uses that decision and logs `decision.discarded` with its own (addendum A1, scenario E12). With a decision already recorded, the app reuses it without asking the model.
2. **Act.** `payments POST /refunds` with the policy's idempotency key, 1.0 s timeout, inside a 4.0 s deadline.
3. **Classify each attempt.**

   | Outcome | When | What the app knows |
   |---|---|---|
   | `ok` | 201, or 200 with `replayed: true` | payments holds the refund |
   | `rejected` | 4xx | payments refused it |
   | `not_reached` | connection refused | the request never got there: nothing happened |
   | `unknown` | timeout, reset, 5xx, unreadable reply | it may or may not have happened |

4. **Conclude only what the attempts show:** `refunded`, `rejected`, `not_sent` (every attempt refused), or `outcome_unknown`. For `outcome_unknown`, policy `safe` and `lookup_only` look the key up in payments first. The customer is told the refund is being checked, never that it failed.
5. **Reconcile.** `POST /cases/{id}/reconcile` looks the case's key up again later and moves `outcome_unknown` to `refunded` if payments holds it. Not finding it leaves `outcome_unknown`: the original request may still be on its way (E8j).

### Refund policies

`safe` is the default and the one to copy. The others exist so the experiments can show what each mistake leaves in payments. The protection is collective: the decision claim and the case's key protect a case only if every request for it uses them. A `redecide` or `key_per_attempt` request racing a `safe` one can still leave two refunds, or a `safe` request recording `rejected` for a refund another request made (the review's probes showed both; addendum 2, B3).

| Policy | Key sent to payments | On `unknown` | Model asked again on retry |
|---|---|---|---|
| `safe` | `{case}:refund`, the same on every attempt | retry with the same key; still unknown → look it up | no |
| `lookup_only` | `{case}:refund` | look it up once, no retry | no |
| `naive` | none | retry | no |
| `key_per_attempt` | a new random key each attempt | retry | no |
| `redecide` | `{case}:{charge}`, derived from the decision | retry the whole step, decision included | yes |

### How payments handles a refund

One SQLite `BEGIN IMMEDIATE` transaction:

1. A key already stored with the same body → 200, the saved result, `"replayed": true`. A different body → 422.
2. With `enforce_refundable` on (the default), a refund that would take the charge's refunded total past its amount → 409 `exceeds_refundable`.
3. Otherwise insert the refund and the key together, and commit → 201.

Because the key and the refund are written in one transaction, two concurrent requests with the same key leave one refund (`tests/test_services.py` sends five at once).

## Errors a caller can see

`shared/calls.py` turns every network outcome into a category, and records whether the request reached the service:

| Category | Cause | Reached? | Safe to retry? |
|---|---|---|---|
| `connection_refused` | nothing listening (process stopped) | no | yes: nothing happened |
| `timeout` | no complete reply within the attempt's time (silence, or a reply too slow to finish) | maybe | only with a way to recognise the repeat |
| `connection_reset` | connection closed without a complete reply | maybe | only with a way to recognise the repeat |
| `http_5xx` | the service, or a proxy in front of it, replied with an error | yes here; in a real deployment a proxy may answer without reaching the service | depends on the service; treated as unknown for refunds |
| `http_4xx` | the service rejected the request | yes | usually not: the same request usually gets the same answer (408, 409 "in progress" and 429 are exceptions) |
| `invalid_response` | a reply that isn't the expected JSON | yes | — |
| `deadline_exceeded` | not an error from the network: the request's own budget ran out before an attempt could start | — | — |

## Faults

Each service accepts `POST /admin/faults` from 127.0.0.1 only. A rule applies to the next `times` requests for one operation (`null`: until cleared), so experiments are deterministic. Stopping a process is the fault for "unavailable".

| Mode | Services | Effect |
|---|---|---|
| `error` | all | reply with `status` (default 503) before doing anything |
| `delay` | all | wait `seconds`, then handle the request normally: the work happens late |
| `drip` | all | handle the request normally, then send the reply body one byte every `seconds` |
| `drip_all` | all | handle the request normally, then send the whole reply (status line, headers and body) one byte every `seconds` |

`drip` and `drip_all` apply to successful replies; error replies are sent whole.
| `slow` | model | the generation takes `seconds`, holding a capacity slot |
| `commit_then_reset` | payments | commit the refund, then close the connection without replying |
| `commit_then_delay` | payments | commit the refund, then wait `seconds` before replying |

`POST /admin/settings` changes the two runtime settings that exist: payments' `enforce_refundable` and the model's `decision_script`. Every change is logged, and `GET` returns the current values.

## Logs

One JSON Lines file per service. Every line has `t` (seconds since the epoch, for merging), `ts` (readable), `service`, `event` and, where there is one, `request_id`. Other fields where they apply: `op`, `dependency`, `attempt`, `timeout_s`, `duration_ms`, `outcome`, `error_category`, `status`, `reached`, `queue_wait_ms`, `client_gone`, `state`, `idempotency_key`, `replayed`, `committed`.

The events that matter most:

| Event | Written by | Meaning |
|---|---|---|
| `request.received` / `request.completed` | app | a request's start and end, with its final state |
| `dependency.call` | app | one attempt at one dependency: outcome, category, duration |
| `retry.backoff`, `dependency.skipped` | app | a wait between attempts; an attempt not started because the deadline had run out |
| `served` | every service | one request handled: status (`reset` for a dropped connection), duration, `client_gone` |
| `fault.applied` | every service | an injected fault took effect on this request |
| `decision.recorded`, `refund.lookup`, `refund.reconciled` | app | the refund path's milestones |

Text is never logged: questions, answers and prompts appear only as lengths (`question_chars`, `answer_chars`, `prompt_chars`), and an `error` event keeps only the exception's type, not its message (addendum A5). Each run checks that no log file contains any configured question; that check covers the questions, so the rule for answers rests on the code.

`python3 timeline.py <logs dir> <request id>` merges the four logs for one request. That works here because all four processes share one clock. Across machines it wouldn't, and a real system would propagate trace and span ids instead (Article #34).

## Shutdown

On SIGTERM a service:
1. stops its accept loop and closes the listening socket, so new callers get `connection_refused` at once instead of hanging;
2. waits (up to 5 s) for the requests already in flight, which were counted before their threads started;
3. closes its files, logs `service.stopped` with `drained`, and exits 0 (1 if something was still running).

`tests/test_lifecycle.py` checks this against a real process: a refund in flight when SIGTERM arrives still gets its 201, a new connection is refused, and the exit status is 0.

## What a production system would add

The demo leaves these out on purpose; each has its own article.

| Not here | Where |
|---|---|
| A lease or expiry on an `in_progress` idempotency key (if the app dies mid-request, the key stays claimed) | #38, #46, #47 |
| Rebuilding the index without losing deletes is done here by keeping tombstones (addendum A4); garbage-collecting old tombstones safely isn't | #48 |
| Queues, workers, redelivery, dead letters | #46 |
| Returning 202 and a job for slow work; what the user sees while waiting | #45 |
| Durable workflows that resume after a crash | #47 |
| State spread across many services, and recovery | #48 |
| Admission control, fairness, load shedding | #53 |
| Circuit breakers, retry budgets, jitter | #37 |
| A person approving the refund | #39, #40 |
| Trace and span ids, sampling, retention | #34, #41 |
| Authentication between services, TLS | #39 |
