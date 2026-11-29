# 07 · Caching in LLM applications

The companion demo for [Caching in LLM Applications](https://snehalagrawal.com/articles/caching-in-llm-applications/) (Article #49).

**The setting.** The support assistant serves two tenants, `acme` and `globex`: companies whose customers use it. `u_42` is a customer at both, and `u_7` at acme. The demo puts each kind of cache from the article in front of that assistant and breaks it on purpose:
- an exact response cache, under six key designs;
- tool-result caches;
- request coalescing;
- a prompt-cache calculator;
- a semantic cache.

**What is real and what is a stand-in.**
- **Scripted:** the model, with fixed rules and no inference. Every reply shows which model snapshot and prompt version wrote it, so a stale or misdirected answer is visible.
- **Real:** the embedding model behind the semantic cache, `nomic-embed-text`.
- **Every number describes this demo, not a provider.**

**Terms.**
- **Tenant:** a company using the assistant.
- **User:** one of a tenant's customers.
- **Hit:** a request answered from a cache.
- **Wrong hit:** a hit whose stored answer isn't a correct answer to the request it was served for.

**Requirements.** Python 3.10+ (standard library), and for C6 a local [Ollama](https://ollama.com) with `nomic-embed-text` pulled. No API keys, and no network beyond 127.0.0.1. A run takes about 70 s: 60 of them waiting for the shared Ollama server to be quiet, then about 5 s of work.

## What it shows

Results from the three reported runs (v3, after [PROTOCOL-ADDENDUM-1.md](PROTOCOL-ADDENDUM-1.md) and [PROTOCOL-ADDENDUM-2.md](PROTOCOL-ADDENDUM-2.md)): 53 checks passed and 1 failed in each, with identical results.
- **What the count means:** most of the 53 are values seen during development, or true by construction; the protocol says so.
- **The blind predictions** are C6's P6.1–P6.5.
- **The failed check** is one of them, P6.5, and is discussed below.

| | Question | Result |
|---|---|---|
| C1 | The key builder published in the article | Still prints `True False False False` ([python/key_builder.py](python/key_builder.py), copied unchanged). Each of the 8 inputs changes the key. Extra spaces, capitals, a trailing newline or a full-width letter give the same key; a missing or moved question mark doesn't |
| C2 | One day (11 requests, 3 changes) through six key designs; a serve is wrong when it differs from what the uncached pipeline answers at that moment | Full key: 2 hits, 0 wrong, 9 model calls. Tenant left out: 3 wrong (globex got acme's answers). User left out: 1 wrong (u_7 got u_42's refund status). Prompt version left out: 1 wrong (a v7 answer after v8). Alias instead of snapshot: 2 wrong. Index version left out: 1 wrong. Every hit the full key didn't get was wrong. **C2e:** an evaluation of v8 through a cache warmed under v7 graded 6 of 6 v7 answers when the prompt version wasn't in the key |
| C3 | Tool-result caches | **a:** with the caller left out, u_7 was served u_42's invoice list. **b:** refund status: a 5-min TTL gave 3 stale answers out of 5; evicting on the app's own write gave 1 (billing's own approval stayed invisible until expiry); a 1-min TTL with eviction gave 0, for 4 lookups instead of 5. **c:** a 30 s billing outage cached as an empty result gave "It appears that no invoices were found." 3 times out of 3; cached as an error for 20 s, it gave 1 "couldn't check" and then the real list. **d:** a cache scoped to one agent run: 2 billing reads instead of 4 in run 1, and the read after its own write saw the new refund (INV-1003). With the eviction turned off (negative control) it saw the stale INV-1002 |
| C4 | Misses in crowds | **a:** 6,000 requests at 10/s, model call 4 s, prompt release at t=300 s. Without coalescing: 40 model calls in the 4 s after the release (0 in the 10 s before), 105 in total. With coalescing: 11 in the 10 s after, 22 in total. **b:** 100 real threads, one uncached question. No coalescing: 100 calls. Single-flight: 1 call, 100 answers. Leader fails, waiters share the error: 1 call, 100 errors. Leader fails, waiters re-elect: 2 calls, 99 answers (the leader's own caller gets its error, as in Go's singleflight) |
| C5 | Calculator: documented prompt-cache rules applied to hypothetical traffic; not a benchmark | Stable prefix, busy acme (every 10 s): 1 write, 359 reads, cached part x0.10. Timestamp on top: 360 writes, x1.25. Sparse globex (every 20 min) on 5-min rules: 24 writes, x1.25; on 1-h rules: 1 write, x0.18; OpenAI 30 min (a read refreshes the lifetime, as OpenAI documents): x0.15. The config also computes a not-refreshed case (x0.68), labelled an assumption there; it contradicts the documentation (addendum 2) and is not used in the article. 5,000 tickets sent at once: 5,000 writes, x1.25; 50 at a time: 50 writes, x0.11; one first, then the rest: 1 write, x0.10. A 900-token prefix: never cached |
| C6 | Semantic cache: 20 stored questions in two caches, 178 hand-labelled queries, nomic-embed-text with `clustering:` on both sides, threshold chosen on dev, reported on test | No threshold separates paraphrases from changed questions (P6.1). Dev rule chose 0.82. On test: 37/40 paraphrases hit, and 21 of the 22 changed questions whose stored answer was wrong for them hit too: action 5/5, negation 4/4, plan or amount 3/3, invoice number 5/5, month 4/5. The same words from another customer scored 1.00 and hit 4/4. Unrelated: 1/20. The median invoice-number change (0.979) sat closer to its stored question than the median paraphrase (0.951). `search_query:` chose 0.78: 20 wrong hits, 32/40 paraphrases |

**Guarded designs, on test, at 0.82 (`clustering:`):**
- **Exact agreement on ids, amounts, plans, time words, negation and action (G1):** wrong hits outside "another customer" fell from 22 to 2, and paraphrase hits from 37 to 33. The survivors:
  - "How much was my last invoice?" got the next-invoice answer. The frozen time list has "last month" but not "last invoice", so P6.5 (zero wrong hits in identifier, plan and time) **failed**.
  - "Can I get invoices in euros?" got the next-invoice answer too.
  - The same author wrote the queries and the word lists, so G1's numbers are optimistic.
  - Known blind spots, found by the delegated review: plans are compared as a set, so "Pro to Basic" equals "Basic to Pro" unless an action verb differs; "may" and "march" in the time list also match the verbs (which can only cause misses).
- **Account entries scoped to their customer:** the 4 cross-customer hits went to 0, by construction.
- **Help-center entries only:** no personal entry was served to another customer, but paraphrase hits fell to 21/40, and the action and negation wrong hits stayed.

## How to run

```bash
cd python
python3 run.py                      # C1-C6; waits for a quiet Ollama, takes the shared lock, writes runs/<UTC>/report.txt
python3 run.py --no-lock            # the same on a machine where nothing else uses Ollama
python3 run.py --skip-c6            # C1-C5 only, no Ollama (not a reportable run)
python3 run.py --negative-control   # must FAIL and exit 1
python3 compare.py ../runs/A ../runs/B ../runs/C
python3 -m unittest test_demo       # 14 tests, no model
python3 freeze.py                   # checks inputs and code against the freeze files
```

`run.py` exits 1 when any check fails. With P6.5 failing, every reported run exits 1. It refuses to run if any frozen file changed.

## Setup that produced the reported numbers

**Software.** Python 3.12.13, macOS 26.7.3, Apple silicon, on AC power. C6 used Ollama 0.40.19 with `nomic-embed-text:latest` (v1.5, 137M parameters, F16, digest `0a109f422b47e3a30ba2b10eca18548e944e8a23073ee3f3e947efcf3c45e59f`) through `/api/embed`. It returns unit-length vectors (norms 0.999999–1.000001) of 768 dimensions.

**Freezes.**
- **Inputs:** [PROTOCOL.md](PROTOCOL.md) and `data/` frozen at 2026-11-29T06:55:57Z ([results/freeze-inputs.json](results/freeze-inputs.json)), before any embedding was computed.
- **Labels:** labels in `data/semantic.json`. A separate Claude agent labelled the queries blind from [data/blind-labels/worksheet.md](data/blind-labels/worksheet.md) ([labels.jsonl](data/blind-labels/labels.jsonl)) and agreed on 175 of 178; the protocol records how the three were settled. That's a second model, not a person.
- **v1:** code frozen at 07:01:26Z. Three runs: 53/54 each, identical. Kept unchanged in [results/v1/](results/v1/).
- **Addendum 1:** hashed at 07:07:53Z ([results/freeze-inputs-addendum-1.json](results/freeze-inputs-addendum-1.json)). The negative control crashed on an empty list; `semantic.overlap()` was fixed and `freeze.py` now counts addenda as inputs.
- **v2:** code frozen at 07:08:13Z. Three runs, 20261129T070927Z, 20261129T071033Z and 20261129T071139Z: 53/54 each. Kept unchanged in [results/v2/](results/v2/).
- **Delegated review:** a separate Claude agent reproduced v2 exactly (same four digests). It found that C3d's "read after own write" check could not fail and that a test was misnamed, plus article findings. Following up its note on the source record, the author found that a C5 label contradicted OpenAI's documentation.
- **Addendum 2:** written before the code change and hashed at 07:33:05Z, before the v3 code freeze with `data/predictions-addendum-2.json` ([results/freeze-inputs-addendum-2.json](results/freeze-inputs-addendum-2.json)).
- **v3 (reported):** code frozen at 07:33:35Z ([results/freeze.json](results/freeze.json), 14 files). Three runs, 20261129T074129Z, 20261129T074233Z and 20261129T074340Z: 53/54 each.

**Reproducibility.**
- v3: C1–C5 digest `024e4a41…`, changed from v1/v2's `db6d5f4a…` only because C3d gained two fields, as addendum 2 predicted. Similarity digests `c43860e9…` (clustering) and `22365226…` (search_query), and analysis digest `dce63bd0…`, are identical in v1, v2 and v3 ([results/compare.txt](results/compare.txt)).
- Negative control ([results/negative-control.txt](results/negative-control.txt)), v3: FAIL on C2 full, C3d (with the eviction off, run 1's read after its own write was the stale INV-1002), P6.1 (×4), P6.2 (×2), P6.3 and P6.4; exit 1. P6.3 and P6.4 were not listed in addendum 1: with labels ignored, the threshold rule fell to 0.50.

**Isolation (C6).** Before each run: 60 s with no other client on port 11434 and no server-log change, then the shared lock. During each run, the server log held exactly `POST /api/embed` ×5, `GET /api/tags` ×1 and `GET /api/version` ×1.

**Checks.** Unit tests: 14, passing. Ruff 0.17.6 check and format clean; `key_builder.py` is excluded from formatting (`# fmt: off`) so that it stays exactly as published.

**What to expect elsewhere.** The same shape. Another embedding model, version or machine can move every similarity; C1–C5 depend only on fixtures and fake clocks.

## Order of work and deviations

- **C6:** labels, the threshold rule, the guards and the predictions were frozen before any embedding.
- **C1–C5:** code and development runs came before PROTOCOL.md, so their predictions are not claimed as blind ([PROTOCOL.md](PROTOCOL.md), "Order of work").
- **D1:** C4b's re-elect design returns the leader's error to its own caller (99 answers, 1 error), not 100 and 0 as first expected.
- **D2:** after the inputs freeze, one C6 development run (20261129T065951Z) checked the plumbing before the code freeze. Its similarity digests equal the reported ones. Per-query outcomes were then added to the output, which changes no scoring.
- **D3:** the negative control was not run before the v1 code freeze. It crashed, and that needed addendum 1.
- **D4:** the delegated review's code findings were fixed through addendum 2 (above). Its article findings were applied to the article.

## Files

- `python/key_builder.py`: the article's key builder, unchanged.
- `python/assistant.py`: routing, the platform's changing configuration, billing, the response cache and its six designs, tool caches, single-flight.
- `python/model.py`: the scripted model.
- `python/promptcache.py`: the C5 calculator.
- `python/semantic.py`: embeddings, matching, the threshold rule, guards.
- `python/ollama_lock.py`: the shared lock and isolation checks.
- `python/scenarios.py`, `report.py`, `run.py`, `compare.py`, `freeze.py`, `make_traffic.py` (generated `data/traffic.json` once), `test_demo.py`.
- `data/`: fixtures, the C6 question set and blind labels, guards, predictions. `results/`: the reported copies.
