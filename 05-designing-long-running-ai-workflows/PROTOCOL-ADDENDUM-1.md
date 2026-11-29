# Protocol addendum 1

Written on 2026-11-29, after `results/freeze-inputs.json` (06:09:06 UTC) and before any code existed: `python/` is still empty. PROTOCOL.md is not edited. This addendum is hashed into `results/freeze-inputs-addendum-1.json` before the first line of code.

## The finding

Two timing predictions measure from the wrong point. Temporal's Start-To-Close timeout runs from the moment an attempt starts, not from the moment its worker dies.

- **W4.4** says the time from the kill to billing's second call is ≥ 3 s, the Start-To-Close timeout.
  - The worker is killed just after billing commits, a fraction of a second after the attempt started.
  - So the retry should arrive about 3 s after the attempt started, which is less than 3 s after the kill.
  - As written, W4.4 would fail on arithmetic alone.
- **W5.4** says the time from the kill to the retry's first model call is ≥ 10 s in W5c.
  - Attempt 1 has been running for about 2.1 s when it is killed (21 calls × 0.1 s).
  - So the retry should arrive about 10 s after the attempt started, which is about 8 s after the kill.
  - As written, W5.4 would fail for W5c on arithmetic alone.

Neither is a finding about Temporal. Both are errors in the protocol, found by working through the timeline while planning the code.

## The change

W4.4 and W5.4 are replaced. The other parts of W4 and W5 are unchanged.

- **W4.4 (timing):** billing's second refund call comes ≥ 3 s and < 10 s after its first refund call. The first call is a stand-in for the attempt's start, since attempt 1's own `ActivityTaskStarted` event is not kept for a retried activity. The time from the kill to the second call is reported, not gated.
- **W5.4 (timing):**
  - W5a and W5b: the retry's first model call comes < 5 s after the kill. The heartbeat timeout notices the dead worker.
  - W5c: the retry's first model call comes ≥ 10 s after attempt 1's first model call, and ≥ 6 s after the kill. Only Start-To-Close notices, and it counts from the attempt's start.

  The 5 s and 6 s bounds leave a gap, so the gate can tell "heartbeat noticed" from "Start-To-Close noticed".

## Rule

`report.py` implements W4.4 and W5.4 as written here. The README lists this addendum under "Deviations".
