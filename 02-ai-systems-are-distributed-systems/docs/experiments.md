# Experiments

Each experiment below says what is simulated, how to trigger it, what the application does, what the logs show and what it teaches. The predictions it is checked against are in [PROTOCOL.md](../PROTOCOL.md). The numbers from the reported runs are in the [README](../README.md#results).

There are two ways to run them.

**All of them, measured** (fresh services per experiment, about 45 seconds):

```bash
cd python
python3 run.py                 # writes ../runs/<UTC time>/: observations.json, and each experiment's logs and databases
python3 report.py ../runs/<UTC time>
python3 run.py --only E8       # one experiment (not a reported run)
```

**By hand**, against a running copy (ports 8440–8443):

```bash
cd python
python3 services.py up
python3 client.py ask "How long does a refund for a duplicate charge take?" --id try-1
python3 timeline.py ../runs/live/logs try-1          # the request, across every service's log
python3 services.py down
rm -rf ../runs/live                                  # start the next experiment from fresh data
```

The commands below assume the services are up. A refund changes the case, so run `down` and `rm -rf ../runs/live` before each refund experiment. Each `--id` names one request: reusing one gets 409 `request_id_in_use`. Faults apply to the next `--times N` matching requests; `python3 client.py faults <service> --clear` removes the rest.

Every timeline in a run directory can be read the same way: `python3 timeline.py ../runs/<stamp>/<experiment>/logs <request id>`. The request ids are in `observations.json`, or listed by `timeline.py <logs> --list`.

---

## E1: Normal requests

- **Simulated:** nothing goes wrong.
- **Trigger:** `python3 client.py ask "How long does a refund for a duplicate charge take?" --id e1`, then `python3 client.py refund CASE-311`.
- **The app:** the question goes to retrieval, then to the model, and is stored as `answered`. The refund asks the model which charge to refund, records the decision, and sends it to payments with the key `CASE-311:refund`.
- **The logs:** the same request id appears in three services' logs for each request: app, retrieval and model for the question; app, model and payments for the refund. Each hop has its own duration, and the app logs one `dependency.call` per attempt.
- **The lesson:** one user action is several network calls to separate processes. The request id is the only thing that ties them together afterwards.

## E2: Model unavailable

- **Simulated:** the model process is stopped. Nothing listens on its port.
- **Trigger:** `python3 services.py stop model`, then ask.
- **The app:** three attempts, each refused at once, with 0.1 and 0.2 s backoffs between them. The reply is `degraded`: a fixed message and the titles of the help-center articles retrieval found. It never writes an answer of its own.
- **The logs:** three `dependency.call` lines with `error_category=connection_refused reached=no`, and no model log line at all for this request, because the model never saw it.
- **The lesson:** retrieval is healthy and the app is healthy, yet the feature is partly down. A refused connection is the one failure where the caller knows nothing happened. It also fails fast: the reply comes in about the length of the backoffs.

## E3: Retrieval unavailable

- **Simulated:** the retrieval process is stopped.
- **Trigger:** `python3 services.py stop retrieval`, ask, then `python3 client.py refund CASE-311`.
- **The app:** the question is `handed_over` after two refused attempts, and the model is never called, because there is nothing to ground an answer in. The refund goes through: that path doesn't use retrieval.
- **The logs:** the model's log has no `generate` line; the refund's lines are normal.
- **The lesson:** the same outage affects one feature and not another. Which paths depend on which services is a design fact worth writing down (Article #44, "Draw the arrows").

## E4: Model timeout and the deadline

- **Simulated:** each of the next three generations takes 3.0 s instead of 0.2 s.
- **Trigger:** `python3 client.py fault model generate slow --seconds 3 --times 3`, then ask.
- **The app:** attempt 1 times out at 1.0 s, attempt 2 at 1.0 s; attempt 3 gets only what is left of the 2.5 s deadline. The reply is `degraded` at about 2.5 s, not at three times 1.0 s plus backoffs.
- **The logs:** the model keeps working after the app has given up. All three generations finish after the app has replied, and every one is marked `client_gone=True`. The third attempt also waited in the model's queue: the two abandoned generations still held both capacity slots.
- **The lesson:** a timeout ends the caller's wait, not the work. Retrying a slow dependency adds load to the thing that is already slow, and abandoned work keeps holding capacity.

## E5: Transient model failure

- **Simulated:** the model returns 503 twice, then recovers.
- **Trigger:** `python3 client.py fault model generate error --status 503 --times 2`, then ask.
- **The app:** attempts get 503, 503, then success; the answer is `answered`.
- **The logs:** `retry.backoff` lines of 100 and 200 ms between the attempts.
- **The lesson:** a bounded retry with backoff absorbs a transient failure, and is safe here because generating text changes nothing outside the model.

## E6: Persistent model failure

- **Simulated:** the model returns 503 every time.
- **Trigger:** `python3 client.py fault model generate error --status 503` (no `--times`: until cleared), then ask.
- **The app:** exactly three attempts, then `degraded`.
- **The logs:** three `served` lines with status 503 in the model's log, and no fourth.
- **The lesson:** retries must stop. Without a bound, a persistent failure becomes a stream of requests to a service that is already failing.

## E7: Duplicate delivery of a question

- **Simulated:** the client's timeout (0.5 s) is shorter than the first generation (0.8 s), so the client gives up and sends again while the app is still working.
- **Trigger, no key:**
  ```bash
  python3 client.py fault model generate slow --seconds 0.8 --times 1
  python3 client.py ask "How long does a refund for a duplicate charge take?" --timeout 0.5 --id e7-1
  python3 client.py ask "How long does a refund for a duplicate charge take?" --id e7-2
  python3 client.py request e7-1          # answered, although its client saw a timeout
  ```
- **Trigger, with a key:** the same, with `--key k-1` on both sends; send again after the 409.
- **The app:**
  - without a key: two requests, two generations, two stored answers in different words (the stand-in alternates its wording; a real model's sampling varies too, but how often isn't measured here);
  - with a key: the repeat gets 409 `in_progress` while the first is running, then the first request's stored answer with `Idempotent-Replayed: true`. The same key with a different question gets 422.
- **The logs:** `idempotency.repeat` lines with `outcome=in_progress`, then `replayed`. With a key, the model's log has one `generate` line.
- **The lesson:** a client timeout doesn't mean the request failed. Here it finished. A request id chosen by the client, plus an idempotency key, turns "send it again" into "tell me how the first one ended".

## E8: A refund whose reply is lost

The article's central case. Each row starts fresh. The fault hits the first `POST /refunds` only.

- **Simulated:** payments commits the refund, then either closes the connection without replying (`commit_then_reset`) or waits past the caller's timeout (`commit_then_delay`). In two rows the delay comes before the commit instead (`delay`): the request reached payments but hasn't been processed when the caller gives up. In one row payments is stopped.
- **Trigger** (one row; reset the data between rows):
  ```bash
  python3 client.py fault payments refund commit_then_reset --times 1
  python3 client.py refund CASE-311 --policy safe        # or naive, key_per_attempt, lookup_only, redecide
  python3 client.py refunds                               # what payments holds
  python3 client.py case CASE-311                         # what the app believes
  ```
  - E8a/E8c (and the control N1): first `python3 client.py setting payments enforce_refundable false`.
  - E8g/E8h: first `python3 client.py setting model decision_script '["PAY-5006", "PAY-5007"]'`.
  - E8j: `fault payments refund delay --seconds 1.5 --times 1`, `--policy lookup_only`, then `python3 client.py reconcile CASE-311` a second later.
- **The app and payments, by row:**

  | Row | Policy | What the caller saw | Payments holds | The app believes |
  |---|---|---|---|---|
  | E8a | no key, blind retry, no amount check | reset, then 201 | 2 refunds on PAY-5006 | refunded (once) |
  | E8b | no key, blind retry, amount check on | reset, then 409 | 1 refund | rejected |
  | E8c | a new key per attempt | reset, then 201 | 2 refunds | refunded |
  | E8d | `safe`: one key | reset, then 200 replayed | 1 | refunded |
  | E8e | `safe`, reply delayed after the commit | timeout, then 200 replayed | 1 | refunded |
  | E8f | `lookup_only` | reset; the lookup finds it | 1 | refunded |
  | E8g | retry re-decides; key from the decision | reset, then 201 on another charge | 2: PAY-5006 and PAY-5007 | refunded |
  | E8h | `safe`, same model script | reset, then replayed | 1, on PAY-5006 | refunded |
  | E8i | `safe`, payments stopped | refused ×3 | 0 | not_sent |
  | E8j | `lookup_only`, delay before the commit | timeout; the lookup finds nothing yet | 1 (arrives later) | outcome_unknown, then refunded after reconcile |
  | E8k | `safe`, delay before the commit | timeout, then 201 | 1 | refunded |
  | N1 | no key, no fault (control) | 201 | 1 | refunded |

  These are the protocol's predictions; the README reports what the runs produced.
- **The logs:** the clearest view of the whole demo. In E8d's timeline, payments logs `status=reset committed=True` for attempt 1 while the app, a millisecond later, logs `outcome=unknown error_category=connection_reset reached=maybe` for the same attempt. Attempt 2 shows `replayed=True` on both sides. In E8k, the first request reaches its transaction after the retry has already committed, and payments logs `replayed=True client_gone=True`: an answer nobody is waiting for.
- **The lessons:**
  - The four cases the caller has to tell apart are all here: never reached (E8i: `not_sent`, and that's certain), reached and timed out before the work (E8j, E8k), succeeded with the reply lost (E8a–E8h), and genuinely unknown until someone asks (E8j).
  - A stable key, sent on every attempt and enforced by payments in the refund's own transaction, makes a retry safe. A new key per attempt (E8c) protects nothing.
  - An amount check catches a repeat of the same refund (E8b), but the app is then told "rejected" for a refund that happened. Its view and payments' view disagree until someone looks.
  - In an AI system, a retry can re-decide (E8g). If the step that is retried includes the model's decision, the second attempt can choose a different charge, and a key derived from the decision is a new key. Recording the decision first (E8h) removes the problem.
  - "Not found" is not "didn't happen" while a request may still be in flight (E8j). Keep the state unknown, and look again.
  - The result is phrased as what each side holds: the app sent two requests; payments holds one refund. Nothing here makes a request run exactly once.

## E9: Concurrent requests on a shared dependency

- **Simulated:** 2, then 16, clients ask at the same moment. The model has two slots and each generation takes 0.2 s.
- **Trigger:** `python3 run.py --only E9` (it needs the synchronised start). By hand, roughly: `for i in $(seq 16); do python3 client.py ask "How long does a refund for a duplicate charge take?" --id c$i & done; wait`.
- **The app:** with 2, every answer comes back in about one generation time. With 16, requests queue at the model. The ones still waiting at the app's 1.0 s timeout give up and retry, which adds more requests to the same queue, and some run out of deadline and are `degraded`.
- **The logs:** the model's `queue_wait_ms` grows past a second; it serves more generations than there were questions; some are `client_gone`, generated for requests the app had already abandoned. Retrieval's own handling stays under a millisecond, and the calls the app makes to it under 1.5 ms.
- **The lesson:** requests that share nothing in the code share the model's capacity, so one user's latency depends on everyone else's traffic. Timeouts and retries that are sensible for one request add load when every request does them at once. Article #53 covers admission control and fairness, which this demo doesn't implement.

## E10: The index is a copy (secondary)

- **Simulated:** the help center changes and the index isn't rebuilt; then two change events arrive in the wrong order.
- **Trigger, stale copy:**
  ```bash
  curl -s -X PUT localhost:8441/articles/hc-pro-plan -d '{"body": "The Pro plan costs $30 per month, billed monthly."}'
  python3 client.py ask "How much does the Pro plan cost per month?"     # still $25, from version 1
  curl -s localhost:8441/index/status                                    # hc-pro-plan: indexed 1, source 2
  curl -s -X POST localhost:8441/reindex
  ```
- **Trigger, out of order:** edit, then delete `hc-holiday-discount`; read its events from `GET /history?article_id=hc-holiday-discount`; post the delete (version 3) to `/index/apply?mode=arrival`, then the edit (version 2). Repeat on fresh data with `mode=versioned`.
- **The app:** answers from whatever the index holds. With the stale index it quotes $25, and the answer cites version 1. Applied in arrival order, the deleted discount comes back and is quoted. With version checks, the older edit is ignored and a tombstone at version 3 keeps the article deleted.
- **The logs:** retrieval's `search` line lists the hits with their versions (`hc-pro-plan@1`); the ignored event is logged with `outcome=ignored_stale_event`.
- **The lesson:** every derived copy lags its source, and the copy doesn't say so unless it carries the version it was built from. Changes to the same item need a version, and the consumer should ignore anything older than what it holds. Article #48 covers state across services in depth.

---

The four experiments below were added by [PROTOCOL-ADDENDUM-1](../PROTOCOL-ADDENDUM-1.md), after the delegated review found the defects they check. Each also ran against the v1 code as the reviewer's probe, with the result given under "v1".

## E11: A reply that arrives one byte at a time

- **Simulated:** the model sends its reply body one byte every 0.04 s. A reply is about 300 bytes, so about 12 s.
- **Trigger:** `python3 client.py fault model generate drip --seconds 0.04`, then ask.
- **The app:** each attempt is cut at its time by the watchdog in `shared/calls.py`, so the three attempts end at 1.0 s, 1.0 s and what's left of the deadline, and the reply is `degraded` at about 2.5 s.
- **v1:** the socket timeout limits silence, and bytes kept arriving, so the call ran past the deadline (the reviewer's probe: 3.69 s against 2.5 s).
- **The lesson:** a timeout on a socket isn't a limit on a call. A streamed model reply is exactly this shape, so bound the attempt by the clock, not by the gaps between bytes.

## E12: Two refund requests for one case at the same moment

- **Simulated:** two `safe` refunds for CASE-311 start together; the model is scripted to pick PAY-5006 for one and PAY-5007 for the other.
- **Trigger:** `python3 run.py --only E12` (it needs the synchronised start).
- **The app:** both ask the model. Only one decision can be recorded (`UPDATE ... WHERE decision_charge IS NULL`); the other request uses it and logs `decision.discarded`. Both send the same charge under the same key, so payments holds one refund, and both requests report `refunded`.
- **v1:** both decisions were recorded; the second request sent the other charge under the same key, got 422, and told its customer the refund was declined.
- **The lesson:** "record the decision first" needs the record to be a claim. Reading "no decision yet" and then writing one is a race when two requests do it at once.

## E13: The same request id sent twice

- **Trigger:**
  ```bash
  python3 client.py ask "How long does a refund for a duplicate charge take?" --id r1
  python3 client.py ask "How long does a refund for a duplicate charge take?" --id r1               # 409 request_id_in_use
  python3 client.py ask "How long does a refund for a duplicate charge take?" --id r1 --key K2      # 409, and K2 isn't claimed
  python3 client.py ask "How long does a refund for a duplicate charge take?" --id r2 --key K2      # 200
  ```
- **The app:** checks the key, the request id and writes the request in one transaction, so a refused request claims nothing.
- **v1:** the second send gave HTTP 500, and the third left K2 claimed for good: every later send with K2 got 409 "in progress".
- **The lesson:** anything an error path claims, it must release, and the simplest way is to claim it in the same transaction as everything else the request writes.

## E14: A rebuild doesn't forget a delete

- **Trigger:** as in E10b with `mode=versioned`, but deliver only the delete, then `curl -s -X POST localhost:8441/reindex`, then deliver the edit.
- **The app:** the rebuild keeps a tombstone at version 3 for the deleted article, so the late edit (version 2) is ignored, and the discount stays gone.
- **v1:** the rebuild dropped the tombstone, and the late edit brought the article back.
- **The lesson:** a version check needs something to compare against. Anything that rebuilds a copy has to keep the deletes too.

## E15: A reply whose headers arrive one byte at a time

Added by [PROTOCOL-ADDENDUM-2](../PROTOCOL-ADDENDUM-2.md), after round 2 of the review.

- **Simulated:** the model sends its whole reply, status line and headers included, one byte every 0.04 s.
- **Trigger:** `python3 client.py fault model generate drip_all --seconds 0.04`, then ask.
- **The app:** each attempt is cut at its time and counted as a timeout, wherever the cut lands; the reply is HTTP 200 `degraded` at about 2.5 s.
- **v2:** when the cut landed in the headers, the HTTP library took the closed connection as the end of the headers and returned a 200 with an empty body. The client reported success, and the app crashed reading the answer (HTTP 500).
- **The lesson:** after cutting a call short, don't ask the library what it made of the pieces: a cut call is a timeout. And check that a "successful" reply contains what a reply must.
