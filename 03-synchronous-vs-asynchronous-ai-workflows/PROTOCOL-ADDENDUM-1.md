# Protocol addendum 1: the calibration gate

Written on 2026-11-29 at about 05:15 UTC, after the code freeze (05:03:29 UTC) and **before any reported run**. Its SHA-256 is recorded in `results/freeze-inputs.json` together with the changed `data/config.json`. The original input freeze is kept as `results/freeze-inputs-v1.json`. `PROTOCOL.md` is not edited.

## Finding

`run.py` measures the median overshoot of 20 sleeps of 50 ms and stops if it isn't under `tolerances.sleep_overshoot_s` (5 ms). On this machine, today:

- the first full run was refused at 5.0 ms (on battery power);
- the development runs measured 5.0 to 7.6 ms on battery;
- after the laptop was connected to AC power and the load average fell below 3, separate measurements gave medians of 3.76 to 5.03 ms, with a maximum of 5.05 to 5.10 ms in every sample, with the default launch, under `caffeinate -i`, and under `taskpolicy -l 0 -t 0`.

The same check measured 1.1 ms for #42's demo on 2026-11-24 on macOS 26.6.2. This machine now reports macOS 26.7.3. The OS update is a plausible cause, not a tested one. With medians this close to the limit, whether a run passes the gate is chance, so the gate no longer separates a good environment from a bad one.

## Change

`tolerances.sleep_overshoot_s` in `data/config.json` changes from 0.005 to **0.010**. Nothing else changes: no code, no scenario, no prediction, no other tolerance.

## Why the predictions still hold

The gate exists so that configured durations stay close to nominal. The longest sequential chain in any prediction is `large`, 27 calls. At 10 ms of extra delay per call, that adds 0.27 s, inside the ±0.4 s time tolerance (`tolerances.time_s`). The development run at a 7.6 ms median passed all 108 checks; that run was not reported and doesn't count as evidence for the reported runs. If a reported timing check fails because of overshoot, it is reported as FAIL, not adjusted.

## Prediction about this change

The three reported runs will pass the gate (medians under 10 ms) and record their measured overshoot in `observations.json` and in each report.
