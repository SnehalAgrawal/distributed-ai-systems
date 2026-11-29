# Protocol addendum 2

Written on 2026-11-29 during development: after development runs of every scenario, and before the code freeze and any reported run. PROTOCOL.md and addendum 1 are not edited. This addendum is hashed into `results/freeze-inputs-addendum-2.json` before the code freeze. It changes no prediction.

## The finding

Validity rule 5 says no surviving worker may write a traceback to stderr, "except for the expected workflow-task failure warnings in W6 and W7". The development runs showed that the SDK also logs a traceback for every failed or cancelled activity attempt ("Completing activity as failed ..."). The scenarios inject those failures on purpose:
- W10a/b: `SummaryInvalid`, raised by the validation;
- W10c: `ModelUnavailable`, the scripted 503s;
- W8c: `CancelledError: Activity cancelled`, the cancellation delivered at a heartbeat.

As written, the rule would make every run invalid because of failures the protocol itself injects. Its purpose is to catch unexpected crashes, not to forbid the SDK's logging.

## The change

A traceback in a surviving worker's stderr is **expected** when its final exception line is one of these, in the scenarios listed:

| Final exception | Scenarios |
|---|---|
| `RestrictedWorkflowAccessError` | W6a, W6b, W6c |
| a non-determinism error (`[TMPRL1100] Nondeterminism error`) | W6d, W6e, W7f |
| `temporalio.exceptions.ApplicationError: SummaryInvalid` | W10a, W10b |
| `temporalio.exceptions.ApplicationError: ModelUnavailable` | W10c |
| `asyncio.exceptions.CancelledError` | W8c, W8d |

`report.py` counts and lists the expected tracebacks per scenario. Any other traceback in a surviving worker, and any traceback at all in the stand-ins or the approval API, makes the run invalid. Killed workers' stderr stays excluded. The dev server's log is not checked.

## Development runs, recorded before the freeze

Three development runs covered every scenario between 06:18 and 06:26 UTC. They were on battery, so they are not valid and are not reported. One firm prediction failed in them: W7h (`None` → 24 h was replayed without a non-determinism error). Under the protocol's rules, it stays a firm prediction and will be reported as FAIL if the reported runs agree. It is not adjusted.
