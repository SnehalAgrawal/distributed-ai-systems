# 05-designing-long-running-ai-workflows

The demo for the article [Designing Long-Running AI Workflows](https://snehalagrawal.com/articles/designing-long-running-ai-workflows/) (#47 in the series).

A customer of the series' support product was charged twice for an annual Pro renewal (INV-1203, $300.00, charges CH-7201 and CH-7202) and wants the duplicate refunded. The amount is above what the assistant may refund on its own, so the case waits for finance: a reminder after 24 hours, an escalation after another 24, and a final deadline a week later, after which nothing is refunded and the customer is told. Once approved, the refund is issued and the case waits for the payment provider to confirm it settled, then for the customer's reply.

The demo runs that case as a **Temporal workflow on a real Temporal dev server**, with the worker in a separate process that is killed on purpose, and asks what the engine does and what it leaves to you:

- a worker killed while the case waits (does it resume, and is the model asked again?);
- an activity that ran twice after its worker died (what does billing hold?);
- a long activity that saves progress in heartbeats and dies halfway;
- non-determinism in workflow code (what the Python SDK's sandbox catches, and what it lets through);
- changing the workflow's code while cases are in flight, with and without `workflow.patched`;
- cancellation versus termination of a case that already issued a refund;
- a wait that ends with no decision, and a signal that did not come through the approval API;
- the default retry policy against an error that can never succeed.

This is an educational example. The customer, the billing records and the people are fictional, and nothing here is a production implementation.

**What is real and what is a stand-in.**
- **Real:** the Temporal dev server and the Temporal Python SDK, with the SDK's default workflow sandbox. Workers are separate OS processes, killed with SIGKILL. Timers and timeouts run in real time on the server.
- **Stand-ins:** the model, billing (the system of record for money), comms (messages to finance and the customer) and the approval API. Each is a small HTTP server on 127.0.0.1 with its own SQLite file.
  - The model is scripted. It runs no inference, and every reply carries a call number, so a repeated call is visible. **No number here says anything about a real model or payment provider.**
- **Not tested:** production clusters, Temporal Cloud, scale, Worker Versioning, other engines.

  Three runs in agreement show that this setup repeats, not that anything is reliable in production.

## Requirements

- macOS on Apple silicon was used, with Python 3.12.13. The SDK needs Python 3.11 or later; the repository's other demos target 3.10.
- `temporalio==1.36.1`, the Temporal Python SDK, in a virtual environment in this folder.
- Temporal CLI 1.10.1 (it reports Server 1.32.2). `run.py` checks the binary's SHA-256 against `data/config.json`. The file is `.tools/temporal`, which is not committed.

  For another platform, download your platform's archive from the same release; `run.py` will then refuse the hash, which is expected.

  ```bash
  mkdir -p .tools/dl && cd .tools/dl
  curl -sSLO https://github.com/temporalio/cli/releases/download/v1.10.1/temporal_cli_1.10.1_darwin_arm64.tar.gz
  curl -sSLO https://github.com/temporalio/cli/releases/download/v1.10.1/checksums.txt
  shasum -a 256 -c --ignore-missing checksums.txt     # temporal_cli_1.10.1_darwin_arm64.tar.gz: OK
  tar -xzf temporal_cli_1.10.1_darwin_arm64.tar.gz -C .. temporal
  cd ../.. && shasum -a 256 .tools/temporal           # 3aa75ebc866fc7a995a560b748546902ac294ae071121ef091ccff48d5bcd8be
  python3.12 -m venv .venv && .venv/bin/pip install temporalio==1.36.1
  ```
- Free ports: 7470–7472 for the dev server and 8470–8473 for the stand-ins. The tests use the same ports + 5. `run.py` checks them.
- No model, API key or network beyond 127.0.0.1. No Ollama.

## Run it

```bash
cd python
../.venv/bin/python -m unittest test_demo.py      # 12 tests: stand-in rules, and three workflow paths on the dev server
../.venv/bin/python run.py                        # every scenario once, about 6 minutes; writes runs/<UTC time>/
../.venv/bin/python report.py ../runs/<t>         # checks every prediction; exit 1 on any firm FAIL or invalid run
../.venv/bin/python report.py ../runs/<t> --negative-control   # two firm predictions flipped on purpose
../.venv/bin/python compare.py ../runs/<a> ../runs/<b> ../runs/<c>   # identical stable digests? timing ranges
```

A reported run refuses to start unless the freezes match, the versions match, the ports are free and the machine is on AC power. `run.py --dev` skips the freeze and power checks and marks the run invalid; `--dev --only W1 W4a` runs some scenarios.

Case time is scaled: **1 hour of case time = 0.1 s**, so a 24-hour wait is a 2.4 s durable timer on the server, and the case's 216 hours of waits (W1) take about 22 s. Activity timeouts and retry intervals are real seconds; they are the engine's, not the case's.

## What is where

| File | What it is |
|---|---|
| `PROTOCOL.md` | Scenarios, predictions and decision rules, written and hashed before any code |
| `PROTOCOL-ADDENDUM-1.md`, `-2.md`, `-3.md` | Three corrections to the protocol, each hashed before the code it governs (see Deviations) |
| `data/case.json` | The case, the charges, the reviewers and their limits, the prompt versions |
| `data/config.json` | Versions and hashes, ports, the time scale, waits, activity timeouts and retry settings |
| `python/dispute.py` | The dispute workflow, in four code versions with one type name: v1, v1-naive, v2-unpatched, v2-patched |
| `python/probes.py` | Probe workflows: a long heartbeating activity, seven ways to choose a prompt version, a wait with three timeouts, a retried validation |
| `python/activities.py` | Every activity: model calls, messages, approval checks, the refund, the long summary |
| `python/worker.py` | A worker process (one version of each workflow, every activity) |
| `python/standins.py` | The model, billing and comms stand-ins (one process, three ports, three SQLite files) |
| `python/approvals.py` | The approval API: checks the reviewer, stores the approval, then signals |
| `python/cluster.py` | Starts and kills the processes; reads event histories |
| `python/scenarios.py` | The scenarios, with barriers on observed events (never fixed sleeps, apart from the protocol's observation windows) |
| `python/run.py`, `report.py`, `compare.py`, `freeze.py` | Run, check, compare, freeze |
| `results/` | Freezes, the three reported runs' reports, the comparison, the negative control, one run's observations; `v1/` holds the reports from the first code freeze |

## Results

**Three reported runs** (20261129T064858Z, 20261129T065508Z, 20261129T070118Z):
- 06:48–07:07 UTC on 2026-11-29, about 6 minutes each, on AC power, with load averages of 2.02, 2.6 and 2.06 at the start.
- All three are valid. Each one:
  - passes 58 of 59 firm and timing checks; the one FAIL is W7h, the same in all three (below);
  - holds 3 of 3 uncertain predictions.
- Their stable digests are identical: `32201f7d0885750223b795f2d4f6751aec04f2d7de872c79fd61c44b17c81071`.
- The negative control, with W4.2 (W4a) and W9b(ii) flipped, fails those two and exits 1.

The reports are in `results/report-<run>.txt`, the comparison is in `results/compare.txt`, and one run's observations are in `results/run-20261129T070118Z/`. The event histories stay in `runs/` and are not committed: SDK stack traces and probe inputs in them carry absolute local paths. `run.py` writes them again on every run.

Counts below are the same in all three runs unless a range is given. Timings are the range across the three runs, and they describe this machine running these stand-ins.

| | Scenario | Observed |
|---|---|---|
| W1 | The case end to end | `refunded`; 2 model calls; billing holds 1 refund (CH-7202, $300.00); 5 messages (ask, reminder, escalation, confirmation, close). Timers: two fired, then two cancelled by signals, then the reply wait fired. |
| W2a | Worker killed during the first 24 h wait; the timer fired with no worker; a new worker started | `refunded`; **2 model calls, no summary requested after the kill**; 1 reminder; the history (without workflow-task events) is identical to W1's |
| W2b | Worker killed during the escalation wait; the timer fired, *then* finance approved, both with no worker | `refunded`; **no escalation sent** (uncertain prediction, held): the new worker applied the approval before the timeout |
| W4a | Worker killed after billing committed the refund; key from recorded data, billing enforces it | billing called twice; **holds 1 refund**; the second call was answered as a repeat; the activity completed on attempt 2 |
| W4b | The same, billing doesn't enforce keys | billing called twice; **holds 2 refunds** |
| W4c | The same, a new `uuid4()` key per attempt | billing called twice; **holds 2 refunds** |
| | Retry timing | the second call came 3.518–3.533 s after the first: the 3 s Start-To-Close timeout, plus the 0.5 s retry interval |
| W5a | 40-chunk activity killed after chunk 20; resume from heartbeat details | resumed at **chunk 15 or 16**, not 20 (5–6 model calls made twice: the redone chunks plus the call in flight at the kill; 45–46 calls in all); retry 2.56–2.59 s after the kill |
| W5b | The same, details ignored | resumed at chunk 0; 61 model calls (21 repeated) |
| W5c | No heartbeat timeout | resumed at chunk 1 (the first heartbeat had reached the server; 60 calls); retry 8.86–8.87 s after the kill, 11.00–11.02 s after the attempt started |
| W6a–c | `datetime.now()`, `uuid.uuid4()`, `Path.read_text()` in workflow code | **refused by the sandbox** (`RestrictedWorkflowAccessError`) on the first run; no activity scheduled; workflow **Running**, not Failed |
| W6d, W6e | `sqlite3` read, and a value read at import time by a module imported with `imports_passed_through()` | ran normally on v3; **after the change to v4 and a new worker: non-determinism error** ("Activity type of scheduled event 'summarize_case' does not match ... 'extract_payments'"); stuck Running |
| W6f | Version resolved in an activity | finished on v3, as recorded, after the change |
| W7a–c | Replayer: W1's history on v1, v2 without a patch, v2 with `patched` | ok; non-determinism error; ok |
| W7d | Case waiting for finance moved to v2 without a patch | **no error**; the old case ran the new `fraud_check` and finished |
| W7e | The same with `patched` | `patched` returned true: the old case took the **new** path (marker recorded, `fraud_check` ran) |
| W7f | Case past the refund moved to v2 without a patch | non-determinism error ("... 'issue_refund' does not match ... 'fraud_check'"); stuck Running; no confirmation sent |
| W7g | The same with `patched` | old path, no `fraud_check`; finished `refunded` |
| W7h | Replayer: a no-timeout history on code that adds a 24 h timeout | **replayed without error: FAIL** of a firm prediction (see below) |
| W7i | A 24 h history on code with no timeout | non-determinism error ("No command scheduled for event ... TimerStarted") |
| W7j | 24 h → 12 h | replayed without error (uncertain prediction, held) |
| W8a | Cancel a refunded case waiting for settlement | Canceled; the settlement timer was cancelled; finance told (`refund_issued: true`); `cancelled_after_refund` recorded; billing still holds 1 refund |
| W8b | Terminate the same | Terminated; nobody told; nothing recorded; billing still holds 1 refund |
| W8c | Cancel a 40-chunk activity after call 10, with a heartbeat timeout | stopped after **6–7 more model calls** |
| W8d | The same, no heartbeat timeout | **all 30 remaining chunks paid for**. In both W8c and W8d the workflow had closed as Canceled within milliseconds of the request. Without a heartbeat timeout the SDK throttles heartbeats to 30 s by default, and this activity lasted about 4 s, so W8d can't separate "never told" from "told late" (see Review) |
| W9a | No decision ever | reminder, escalation, then `expired`, after 168 h of case time; 0 refunds; 1 model call |
| W9b i | Support agent (limit $0) approves through the approval API | 403 (the stand-in's own rule); no signal recorded; 0 refunds. The stand-in takes the reviewer id from the request and authenticates nobody |
| W9b ii | A direct `finance_decided` signal with a made-up approval id, to v1-naive | the server recorded it; **the workflow refunded** $300.00 |
| W9b iii | The same signal to v1 (verifies approvals) | recorded; rejected ("no such approval"); 0 refunds. A real approval through the API then gave 1 refund. |
| W10a | Validation that can never pass, default retry policy | after 20 s: **5 attempts, workflow Running, no failure event in the history** |
| W10b | Same, `maximum_attempts=3`, `SummaryInvalid` non-retryable | 1 attempt; 1 `ActivityTaskFailed`; handed to a person |
| W10c | 503, 503, then valid; `maximum_attempts=3` | succeeded on attempt 3 |

**W7h, the failed prediction.** The protocol predicted, from the SDK's `wait_condition` docstring ("changing from `None` to a positive value (or the inverse) constitutes a nondeterministic change to workflow code"), that replaying a history recorded with no timeout against code that adds a 24 h timeout would raise a non-determinism error. It didn't, in any run, on SDK 1.36.1 with a history in which the `go` signal arrived during the wait. The inverse change (W7i) was detected.
- The demo doesn't test what adding the timeout does to a case that is still waiting, and it makes no claim about the cause.
- What it shows is narrower: a replay test passed on a change the SDK's documentation calls non-deterministic.
- The prediction stays failed. It was not adjusted.

**Two observations the table leaves out.**
- After a SIGKILL (W2a, W2b), the next workflow task first went to the dead worker's sticky queue and waited out its schedule-to-start timeout, about 10 s of real time, before the new worker got it (`WorkflowTaskTimedOut`, `SCHEDULE_TO_START`, in the histories).
- "Stuck Running" (W6a–e, W7f) was observed for 2 s per scenario before the harness terminated the workflow. That the SDK keeps retrying such a workflow task is documented behaviour, not something the demo waited out.

**What these numbers don't show.** Everything ran on one dev server with an in-process SQLite file per scenario, on one machine. No production cluster, Temporal Cloud, Worker Versioning, history-size limit or real provider was tested. Three runs in agreement show that this setup repeats.

## Deviations

- **Addendum 1** (06:11:28 UTC, before any code). W4.4 and W5.4 measured the retry delay from the kill. Temporal's Start-To-Close timeout runs from the attempt's start, so both would have failed on arithmetic alone. They now measure from the attempt's start, which is billing's first call in W4 and attempt 1's first model call in W5.
- **Addendum 2** (06:26:08 UTC, after development runs, before the code freeze). Validity rule 5 would have rejected every run, because the SDK logs a traceback for each activity failure that the scenarios inject on purpose. The addendum lists the expected exceptions per scenario; any other traceback still invalidates a run.
- **Development runs** (06:18–06:30 UTC, on battery, not reported). One firm prediction failed in them, W7h. It stayed firm and was not adjusted.
- **Addendum 3** (07:08:10 UTC, after the three reported runs, before any code change).
  - The frozen digest included W5a's model-call count, which follows the heartbeat lag. So run 2's digest (`4d4772f3…`) differed from runs 1 and 3 (`b4c0e13b…`), although every verdict was the same.
  - The protocol leaves W5's exact counts out of the digest. `report.py` now does too, for W5a and W5c; W5b's 61 stays in. The code was re-frozen at 07:09:48 UTC, and the first freeze is kept as `results/freeze-v1.json`.
  - No scenario was re-run. The three runs were reported again from the same observation files, whose hashes matched `results/observations-sha256.txt`. The first reports are kept in `results/v1/`.
  - All three of the addendum's predictions held: identical digests, unchanged verdict lines, and the negative control still exits 1.
  - Not stated in the addendum: `freeze.py` changed as well. It now also checks `freeze-inputs-addendum-3.json`; the hash change is visible between `results/freeze-v1.json` and `results/freeze.json`. The addendum is hashed, so it isn't edited; it is recorded here instead.
- **Where the tooling is looser than the protocol** (found in review, documented, not changed):
  - Addendum 2 says an expected traceback is recognised by its final exception line. `report.py` matches the pattern anywhere in the traceback block.
  - PROTOCOL.md says `compare.py` checks the three runs' validity and firm passes. It compares only the digests; validity and firm passes are checked by `report.py` on each run.
  - PROTOCOL.md W4 says billing's held reply ends on release or when the connection closes. The code ends it on release only, or after 60 s. The harness releases it right after the new worker starts, so this didn't affect a result.

## Review

A separate Claude agent reviewed the demo and the article from a scratch copy: checked by a second model, not by a person. It was given the material, not the author's conclusions.

**Reproduction.** In the reviewer's copy, the 12 unit tests pass. A fourth full run (`--dev`, on battery; 20261129T073039Z) gave the same stable digest, `32201f7d…c81071`, and the same verdicts: 58/59 checks with W7h failing, and 3/3 uncertain predictions held. Its timings were within a few milliseconds of the reported ranges.

**Probes outside the frozen scenarios.** These were run by the reviewer and are not part of the reported runs:

| Probe | Result |
|---|---|
| W6e's module imported without `imports_passed_through()` | refused when the worker validated the workflow (`Path.read_text` restricted), before anything ran |
| W5a with the kill delayed 0, 0.8 and 1.8 s after chunk 20 | resumed at chunk 16, 15 and 20 (45, 46 and 41 model calls): the loss is up to one throttling interval of work |
| A 45 s activity, cancelled at about 3 s, no heartbeat timeout | told about 28 s after the cancel, at its first heartbeat after the 30 s default throttle (`not_found=True`: the workflow was gone). With a 2 s heartbeat timeout: told 1.2 s after the cancel |
| W7h with an activity scheduled while the case waited, or in the same activation as the wait | adding the timeout **was** detected (`Timer machine does not handle this event ... ActivityTaskScheduled`) |
| W2b's sequence (timer fired, then the approval, no worker) with workflow logic flag 2, the 1.36.0 single-batch ordering, switched on | the escalation was sent, then the approval taken. Legacy ordering: no escalation. A simplified workflow, and a graceful worker shutdown rather than SIGKILL |
| W7d's and W7e's histories replayed on v1 | both fail: rolling the deploy back would break the cases that took the new path |
| The approval API called with `reviewer: fin-1` by anyone | 200, approval stored, signal sent: the stand-in authenticates nobody |

All of the reviewer's findings were checked against the data and applied to this README and the article. None needed a change to the frozen code.
