# Protocol addendum 1

Written on 2026-11-29, after round 1 of the delegated review (a separate Claude agent, working on a scratch copy, which reproduced the reported runs) and before any diagnostic code.

- **Hashes:** the SHA-256 of this file is recorded in `results/freeze-inputs-addendum-1.json` before the diagnostic script is written.
- **What stays as it was:** no earlier input, no frozen code and no reported result changes. The review found no code defect, so the three reported runs stand.
- **Status of these checks:** post-freeze diagnostics, not predictions. The reviewer's probes had already shown their outcomes; this addendum makes them reproducible from the demo.

## Findings that need numbers

1. **The explanation of failed prediction P8 was wrong.** The article said the ramped release finished later mainly because halving on every 429 kept it below the provider's limit. The review's probes put most of the gap in the setup:
   - releasing everything drains quickly only by taking the provider's whole limit from new arrivals;
   - a release that leaves room for 20 new requests a second can use at most 30 of the 50.
2. **Two H8 numbers depend on alignment:** the 10,500 rejections of new traffic and release-all's 25.0 s drain. The release starts exactly at a provider window's start, and the fixed 1 s retry equals the window length.
3. **Three wording points need a number from the recorded runs:**
   - H5's 0.03 s is a p95, not a maximum;
   - H2's "replies generated after they left" includes replies that had started before the user left;
   - H4's acme users were partly protected under per-tenant limits.

## Diagnostics

The script is `postfreeze/diagnostics.py`, outside `python/`, so the code freeze is untouched. It imports the frozen `sim` and `common` modules. Its output goes to `results/postfreeze-1.txt`.

- **D0, the copy is faithful:** H8 is re-implemented as a copy of `sim.h8` with switches. With every switch at its default, the copy must reproduce `sim.h8` exactly for both designs, or the script stops.
- **D1, where the drain gap comes from (H8):**
  - (a) a throttle that knows the stand-in's limit and releases, at the start of each second, exactly that second's limit minus the 20 new arrivals;
  - (b) the ramped release without halving (it adds 10 a second and never halves).
  - Reported for each: drain time, 429s after recovery, and peak attempts per second.
- **D2, what release-all costs new arrivals (H8):**
  - for normal requests that arrived 120–150 s, the mean and maximum wait from arrival to admission;
  - for each design, the number of distinct normal requests refused at least once.
- **D3, alignment (H8):**
  - the provider's 1 s windows shifted by 0.3, 0.5 and 0.7 s relative to the release;
  - ties within a tick ordered with normal requests first, and shuffled (seed 7).
- **D4, from the three reported runs' recorded files (no new run):**
  - H5 priority: the maximum live TTFT;
  - H2 accept_all: of the replies whose user gave up, how many had started at the stand-in before the user left, and how many finished after;
  - H4: acme users' TTFT median and p95 under `none` and `per_tenant`.

## Not run

- **H5 with randomly spaced (Poisson) arrivals.** The reviewer probed it once. It's a real-time run and would need a quiet window, so no number from it is reported.

## Documentation fix, no number

- **The README said Python 3.10+.** The code catches the built-in `TimeoutError` from `asyncio.wait_for`, and `asyncio.TimeoutError` became that same class only in Python 3.11. The README now says 3.11+. The code is frozen and stays as it is.
