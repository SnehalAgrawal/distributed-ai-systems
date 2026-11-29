# Protocol addendum 1

Written on 2026-11-29 after the delegated review of the frozen demo (a separate Claude agent; checked by a second model, not by a person), and before any code was changed. `results/freeze-addendum-1.json` records this file's SHA-256, taken before the first code change. `PROTOCOL.md` is not edited; where this addendum changes it, this addendum wins.

The reviewer re-ran the demo from a scratch copy. It reproduced the reported results exactly: 60/60, stable digest `c14556ec…`, and the same negative control. It also found four real defects with its own probes, outside the frozen scenarios. The author re-ran each probe against the frozen code and got the same results. The v1 results stay unchanged in `results/v1/`.

## Findings, fixes, and new scenarios

### A1 (reviewer F1, high): two concurrent refunds for one case each record their own decision

**Finding.** `app/server.py` reads the case, sees no recorded decision, asks the model, and then writes the decision with an unconditional UPDATE. Two concurrent `safe` refunds for CASE-311, with the model scripted PAY-5006 then PAY-5007, each recorded a decision.
- Payments' key left one refund.
- The second request sent the other charge under the same key, got 422, and its customer was told the refund was declined.
- The case ended `rejected`, or `refunded` against the wrong charge.

This undermines the article's prescription "record the decision, then act on the record".

**Fix.** Recording a decision becomes a claim: `UPDATE cases ... WHERE case_id = ? AND decision_charge IS NULL`.
- The request whose update succeeds records its decision.
- Any other request re-reads the case, uses the recorded decision, and logs `decision.discarded` with the charge its own model call proposed.

The anti-pattern policy `redecide` keeps the unconditional write, because it exists to show what re-deciding does.

**E12.** Two `safe` refunds for CASE-311 sent at the same moment (a barrier), with the model scripted PAY-5006 then PAY-5007, on fresh services, three trials.

**P12 (each trial):**
- the model serves 2 decide calls;
- the app records exactly 1 decision;
- both replies are `refunded`, with the recorded charge as their decision;
- payments holds 1 refund, on that charge;
- the app logs at least one `decision.discarded`.

Which request wins isn't predicted.

### A2 (reviewer F2, medium): reusing `X-Request-Id` gives 500 and can leave an idempotency key claimed for good

**Finding.** The app inserts the request row after claiming the key, outside the code that releases the key on failure, and the request id is the table's primary key. Each send below reused id `r1`:

| Send | Result |
|---|---|
| a second send with no key | 500 |
| with a new key | 500, and the key stays `in_progress`: later sends with that key get 409 forever |

**Fix.** The key claim and the request row are written in one transaction, in this order:
1. A repeat of a known key is answered as a repeat (409 in progress, 422 different body, or the stored reply), whatever its request id.
2. Otherwise, a request id already used gets 409 `request_id_in_use`, and nothing is claimed.
3. Otherwise, the key (if any) and the request row are inserted together.

Any exception after the claim releases the key. `PROTOCOL.md`'s "a request without a key is always a new request" becomes: "...unless its `X-Request-Id` is already taken, which gets 409".

**E13.** On fresh services, ask `refund_time`:

| Send | Request id | Key |
|---|---|---|
| a | `r1` | none |
| b | `r1` | none |
| c | `r1` | `K2` |
| d | `r2` | `K2` |
| e | `r2` | `K2` |

**P13:**
- a 200 `answered`;
- b 409 `request_id_in_use`;
- c 409 `request_id_in_use`;
- d 200 `answered` (the key was not left claimed);
- e 200 with `Idempotent-Replayed: true` and request id `r2`;
- the app's log has no `error` event, and no reply is a 5xx.

### A3 (reviewer F3, medium): an attempt's timeout limits silence, not duration, so the deadline doesn't bound a slow reply

**Finding.** `shared/calls.py` passes `timeout=` to `urllib`, which applies it to each blocking socket operation. A reply that arrives one byte every 40 ms never trips it. The reviewer's probe:

| Setting | Value |
|---|---|
| attempt timeout | 1.0 s |
| deadline | 2.5 s |
| what the call did | succeeded after 3.69 s |

The article's claim that one budget for the whole request "is what bounds it" holds only because the demo's services reply in one write. Article #37's review recorded the same gap in that demo's example code.

**Fix.** Each attempt also gets a wall-clock watchdog. The client still uses `urllib`. A connection subclass registers its socket, and a timer shuts the socket down when the attempt's timeout (already cut to the deadline) has passed. An attempt cut this way is classified `timeout`, `reached=maybe`. A reply that completes before the timer is accepted.

A new fault mode `drip` (all services) sends the status line and headers at once, then the body one byte every `seconds`.

**E11.** Model fault `drip`, 0.04 s per byte, on every generate. Ask `refund_time`.

**P11:**
- `degraded`;
- model attempts 3, all `timeout`;
- the reply arrives within 2.5 s ± 0.3 s;
- no attempt lasts longer than its timeout plus 0.1 s.

(A generate reply is about 300 bytes, about 12 s at this rate. Under the v1 code, the first attempt would have succeeded after about 12 s.)

### A4 (reviewer F4, low to medium): a full rebuild drops tombstones

**Finding.** `POST /reindex` deletes the index and re-inserts only live articles. After a versioned delete (v3) and a rebuild, a late edit (v2) applied with `mode=versioned` found nothing to compare against, and brought the deleted article back.

**Fix.** A rebuild keeps a tombstone, at the source version, for every article deleted in the source.

**E14.** Edit `hc-holiday-discount` (v2), then delete it (v3). Apply the delete with `mode=versioned`. `POST /reindex`. Then apply the edit with `mode=versioned`, and ask `discount`.

**P14:**
- the late edit is not applied;
- the index holds a tombstone at version 3;
- the ask cites no `hc-holiday-discount` source.

### A5 (reviewer S4 and F11, low): small code corrections

- The service base's `error` log event keeps the exception type and drops the exception message, so no request text can reach the log through an error.
- `freeze.py`'s docstring says the input manifest was taken before any code existed. That is true of `freeze-inputs-v1.json`, not of the second input freeze; the docstring is corrected.

### A6: one measurement added

E9 also reports the longest app-side retrieval call (the app's `dependency.call` duration). The v1 figure was retrieval's own handling time, which the article described as the call (reviewer F5). This is a measurement only, with no prediction.

## What must not change

The 60 original checks keep their expectations, and their stable section must be byte-identical to v1's: digest `c14556eca9c62853a9a0b5efffdf4bbabe1063e99b860936f516dd4ef9e09799`. The new checks P11–P14 go in a separate stable section with their own digest. The negative control is unchanged: E8a expects 1 refund, and E7b expects 2 generations; both must FAIL, with exit 1.

## Runs

Three runs after the v2 code freeze, under the same calibration rule as v1. Every post-freeze run is listed, valid or not.

## Text corrections (no code; recorded here so they are traceable)

| Finding | Correction |
|---|---|
| F5 | Retrieval's figure is its own handling time; the app-side calls are reported separately (A6) |
| F6 | "Identical counts" becomes "identical stable output"; E9's counts vary |
| F7 | The failure-category table: a 5xx can come from a proxy that never reached the service; a 4xx usually, not always, repeats; which faults went to which service |
| F9 | The cause of the battery-time calibration failures isn't established |
| F10 | The refund-amount check was off in three rows: E8a, E8c and N1 |
| F12 | Commands use `python3` |
| S1 | Excerpts are labelled with their run |
| S2 | The scripted wording "stands in for" sampling variation |
| S3 | "As real payment APIs do" becomes a labelled general statement |
| F8 | The demo is pushed before the article; publication order is unchanged |
