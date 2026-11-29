# Protocol addendum 2

Written on 2026-11-29, after round 2 of the delegated review, and before any code was changed. `results/freeze-addendum-2.json` records this file's SHA-256, taken before the first code change. Neither `PROTOCOL.md` nor `PROTOCOL-ADDENDUM-1.md` is edited. The v2 results stay unchanged in `results/v2/`.

## What round 2 found

The reviewer re-ran its four probes against the v2 code:
- **F1, F2 and F4:** resolved.
- **The reported v2 results:** they reproduce (both digests, a byte-identical v1 stable section, the same negative control).
- **F3:** only partly resolved. The author re-ran the reviewer's `probe_drip2.py` and `probe_drip_app.py` against the v2 code and got the same results.

### B1 (reviewer N1, medium): a watchdog cut during the status line or headers is reported as success

**Finding.** `shared/calls.py` checks `watch.fired` only when an exception is raised. Against a server that drips its whole reply, status line and headers included:
- the watchdog cut the connection at 1.0 s;
- `http.client` took the end of the connection as the end of the headers;
- the call returned `ok=True`, status 200, with an empty body (`{}`).

**Its consequences:**
- In the app, `drafted.body["text"]` raised `KeyError`, and the user got HTTP 500 instead of `degraded`.
- A reply without `Content-Length` cut the same way was reported as `invalid_response`, `reached=yes`, instead of `timeout`.
- On the refund path, by reading the code: a 2xx cut this way would be classified `ok`, and the case recorded `refunded` from a reply that was never read.

A3's own words ("an attempt cut this way is classified timeout"; "a reply that completes before the timer is accepted") were therefore not true of the v2 code. A3's `drip` fault sends the headers in one write, so E11 couldn't see this.

**Fix.**
- If the watchdog fired, the attempt is `timeout`, `reached=maybe`, whatever else happened: an exception, an HTTP error status, or what looks like a complete reply. A reply is accepted only if it was fully read before the watchdog fired.
- In addition, a 2xx reply with an empty body is `invalid_response`, because every service in the demo replies with a JSON object.
- A new fault mode, `drip_all`, sends the whole reply (status line, headers and body) one byte every `seconds`.

**E15.** Model fault `drip_all`, 0.04 s per byte, on every generate. Ask `refund_time`.

**P15:**
- `degraded`, HTTP 200;
- model attempts 3, all `timeout`;
- the reply arrives within 2.5 s ± 0.3 s;
- the app's log has no `error` event;
- no attempt lasts longer than its timeout plus 0.1 s.

Tests are added for the `drip_all` case and for a cut reply that has no `Content-Length`.

### B2 (reviewer N2, low): a request that fails after admission stays `received` for good

**Finding.** When `_answer` raised, the app released the idempotency key but left the request row at `received`. `GET /requests/{id}` then reported `received` indefinitely, and the id stayed taken.

**Fix.** The same error path sets the row's state to `failed`, in the transaction that releases the key.

A test checks that a request whose dependency call raises in the app ends `failed`. No scenario is added: with B1 fixed, the demo's faults no longer make `_answer` raise.

### B3 (reviewer N3, low, documentation): the claim protects a case only if every request for it uses the claim

**Finding.** The anti-pattern policies skip the claim on purpose. A `redecide` request racing a `safe` one, for example, can leave two refunds, and a `key_per_attempt` request can commit first under a key the `safe` request doesn't know.

**Fix.** No code change. `docs/architecture.md` says it: the protection holds only when every writer for a case uses the claim and the case's key.

### B4 (reviewer N4, low): `report.py` exits 0 for an invalid run

**Fix.** `report.py` exits 1 if any prediction fails, and 2 if every prediction passes but the run is invalid (freeze mismatch, calibration, or a traceback). The negative control still exits 1. The README documents the codes.

## What must not change

| Stable section | Digest | Rule |
|---|---|---|
| The 60 original checks | `c14556ec…` | byte-identical |
| Addendum 1's 13 checks | `0d73ba2c…` | byte-identical |
| P15 and its P0 line | new | a third section, with its own digest |

The negative control is unchanged.

## Runs

Three runs after the v3 freeze, under the same calibration rule. Every post-freeze run is listed.
