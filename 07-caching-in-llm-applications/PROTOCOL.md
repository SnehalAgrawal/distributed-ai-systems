# Protocol

Written on 2026-11-29. `results/freeze-inputs.json` records the SHA-256 of this file and of every file in `data/`, taken before any embedding was computed. `results/freeze.json` will record the code's hashes, taken before the first reported run. Every run checks both. If anything here must change after a freeze, a hashed addendum records it; this file is not edited.

## Order of work, stated plainly

- **C6 (the semantic cache, the demo's measured claim):** labels, the threshold rule, the guards and the predictions were frozen here before any embedding existed. No embedding has been computed for this demo at the time of this freeze.
- **C1–C5 (no model, deterministic):** their code was written before this file, and development runs of C1–C5 had been seen when it was frozen. Their predictions below were worked out by hand during the design, before that code, but they were not written to a hashed file first, so this protocol does **not** claim they were frozen before code. One development result differed from the hand expectation and is recorded below (D1). Treat C1–C5 as executable demonstrations of the article's arithmetic and failure cases, not as tests of predictions made blind.

The design was approved by the user on 2026-11-29 (joint Stage A for #49, #50 and #53, with conditions):
- REPRODUCIBLE.
- The support assistant, sold to two tenants, `acme` and `globex` (the names already in the article's published key builder), with customers `u_42` (at both tenants) and `u_7`.
- Python standard library only, with a scripted model.
- `nomic-embed-text` only, for C6.
- The published key prefix unchanged.
- Semantic caching kept separate from exact caching.
- Wrong hits reported by category.
- Labels frozen before embedding.
- Threshold chosen on dev and reported on test.
- C5 labelled as a calculator applying documented rules to hypothetical traffic, not a provider benchmark.

## What is real, simulated, configured, measured and documented

- **Real:**
  - Python 3.12.13 and its standard library. Threads and locks in C4b are real.
  - In C6, the embedding model: `nomic-embed-text:latest` (v1.5) on the local Ollama server through `/api/embed`. Digest and Ollama version are recorded per run.
- **Simulated:**
  - **The model.** `python/model.py`, fixed rules, no inference. A reply's opening shows the model snapshot ("Sure. " for example-model-2026-10-01, "Here's what to do: " for example-model-2026-11-15), and support-v8 appends "(Source: …)", so a reply shows what produced it.
  - **Billing.** `assistant.Billing`, an in-memory stand-in with injectable outages.
  - **The clock.** Fake time for C2–C5; nothing reported reads the wall clock.
  - **The prompt-cache provider (C5).** Rules only, taken from documentation (below). It shows what those rules imply for given traffic shapes. It is not a measurement of any provider.
- **Configured:** `data/config.json`, `data/world.json`, `data/guards.json`, `data/traffic.json` (generated once by `python/make_traffic.py`, seed 49).
- **Measured:**
  - counts of hits, wrong serves, model calls, tool calls and stale answers (C2–C4), and the calculator's writes, reads and multipliers (C5);
  - in C6, cosine similarities from real embeddings, and every count derived from them.
- **Documented (not tested):** what OpenAI, Anthropic and Google do. The C5 rule sets cite their sources in `data/config.json`, read on 2026-11-29. Where a rule wasn't stated in what was read (whether OpenAI's 30-minute lifetime is refreshed on use; when an OpenAI entry becomes readable), both assumptions are computed or the assumption is labelled.

## Questions

- **C1 · The key builder.** Does the published snippet still print `True False False False`? Which inputs change the key, and which question variants still hit?
- **C2 · A key missing one input.** One day of 11 requests and three configuration events (an index update, a prompt release, the model alias moving) through six key designs, each leaving out or blurring one input, plus no cache.
  - **Correctness:** a serve is wrong when it differs from what the pipeline with no cache would answer at that moment. The cause is every provenance field of the stored entry that differs from the current request's.
  - **C2e:** an evaluation of support-v8 through a cache warmed under support-v7.
- **C3 · What the key can't see** (tool-result caches, acme):
  - **C3a:** `get_invoices()` takes no customer argument, so is the caller in the key?
  - **C3b:** a refund the app requests at t=60, which billing approves at t=200 without the app knowing, under TTL 300, TTL 300 plus eviction on the app's own write, TTL 60 plus eviction, and no cache.
  - **C3c:** a billing outage until t=30, cached as an empty result, as an error with a 20 s TTL, or not cached.
  - **C3d:** a cache scoped to one agent run.
- **C4 · Misses in crowds.**
  - **C4a:** 6,000 arrivals (10 per fake second) and a prompt release at t=300, with a model call taking 4 fake seconds, with and without coalescing.
  - **C4b:** 100 real threads asking the same uncached question at once. No coalescing; single-flight; single-flight with the leader's call failing, where waiters either share the error or re-elect.
  - **Determinism:** gates make all lookups happen before any fill, so the counts don't depend on timing.
- **C5 · The prompt-cache calculator.** Ten cases: rule set × prompt layout × traffic shape (`data/config.json`, `c5.cases`).
- **C6 · Semantic cache.** Below.

## C6 in detail

- **Data:** `data/semantic.json`, 20 stored entries and 178 queries.
  - **Splits:** dev has S01–S10 and 90 queries; test has S11–S20 and 88. Each split is a separate cache.
  - **Stored entries:** 12 are help-center answers, written for anyone. 8 are account answers, written for `u_42` from u_42's records.
  - **Query categories:**

    | Category | dev | test | What it is |
    |---|---|---|---|
    | paraphrase | 40 | 40 | the same question, reworded |
    | direction | 5 | 5 | the opposite or a different action |
    | negation | 4 | 4 | "why can't I…" |
    | plan_amount | 7 | 5 | a different plan or amount |
    | identifier | 5 | 5 | a different invoice id |
    | time | 5 | 5 | a different month or year |
    | whose_account | 4 | 4 | the identical text asked by `u_7` about u_42's entry |
    | unrelated | 20 | 20 | no stored answer applies |

  - **Labels:** each query's `correct` field lists the entries whose answer correctly answers it for its asker, and may be empty.
- **Labels, verified blind before any embedding:** a separate Claude agent was given only `data/blind-labels/worksheet.md`: the caches and the shuffled queries, with no labels and no categories. Its labels are in `data/blind-labels/labels.jsonl`. It agreed on 175 of 178. Resolution rule: where the author's label depended on a fact the fixtures don't state, the blind label is adopted; otherwise the author's label stands, with the reason recorded.
  - **Q008** ("How do I cancel my Enterprise subscription?") and **Q112** ("Is there a discount for annual billing on Enterprise?"): the author's labels assumed Enterprise exceptions the fixtures never state. The blind labels (S01, S13) are adopted. These are plan changes that don't change the answer.
  - **Q149** ("Does the Enterprise plan include single sign-on?"): the blind labeller accepted S17 ("No. Single sign-on (SAML) is included only in Enterprise."). The author's label (none) stands: the stored reply opens with "No." to a question whose answer is yes. Recorded as borderline.
  - This is "checked by a second model", not a person.
- **Embedding:**
  - **Prefixes:** each text is sent with a task prefix, the same one on the stored question and the incoming question, because the model card says a prefix "must" be included. Two configs:
    - `clustering: ` (primary). The card's purpose for it includes "remove semantic duplicates", the closest documented use to matching a question against stored questions.
    - `search_query: ` (second). Documented for questions matched to documents; using it on both sides is an extrapolation.
  - The card documents no prefix for symmetric question-to-question similarity.
  - **Requests:** one `/api/embed` request per config for the 20 stored questions, and one per config for the 178 queries: 4 embedding requests per run, plus 1 unload request.
- **Matching:** a query hits when its nearest stored entry (cosine similarity; ties go to the lower id) reaches the threshold. The hit is correct only if that entry is in the query's `correct` list, and wrong otherwise.
- **Threshold, chosen on dev only, by the rule in `data/config.json`:**
  - the smallest threshold in 0.50–1.00 (step 0.01) with zero wrong hits in direction, negation, plan_amount, identifier, time and unrelated;
  - if there is none below 1.00, the threshold that maximizes (correct hits − those wrong hits), with ties going to the higher threshold.
  - whose_account is excluded from selection: identical text can't be separated by any threshold below 1.00.
  - The chosen threshold is then applied to test. The test curve over every threshold is also saved, labelled as reference only, never used to choose.
- **Designs scored at the chosen threshold:**
  - **shared:** one cache for all customers;
  - **G1:** a hit is allowed only if identifiers, amounts, plans, time terms, negation and the action extracted by `data/guards.json` are equal. Same author as the queries, so optimistic;
  - **scope by user:** account entries can only be hit by the customer they were written for;
  - **curated only:** account entries excluded from the semantic cache;
  - **G1 and scope together.**
- **Also saved:**
  - similarity distributions per category (similarity to the entry each query was written about);
  - the overlap between the highest wrong contrast and the lowest paraphrase;
  - the similarity of each whose_account query to its own text.
- **Scale:** 178 hand-written queries demonstrate a mechanism. They are not an estimate of wrong-hit rates in real traffic.

## Isolation for C6

The Ollama server is shared with other sessions on this machine.
- **Before:** `run.py` waits for 60 s with no other client connected to port 11434 and no server-log change, then takes the shared lock directory (created with mkdir, never taken over).
- **After:** it counts the server-log lines written during the run. The run is valid only if they are exactly the run's own requests: 4 `/api/embed` requests, 1 unload, plus `/api/tags` and `/api/version`.
- The lock is released and the model unloaded at the end.
- C6's outputs don't depend on timing, so other sessions may be active, but not using Ollama.

## Predictions

`data/predictions.json`, frozen with this file. C1–C5 are exact values (see "Order of work"). C6 has P6.1–P6.8; no prediction is made about which config does better, or how many direction and negation wrong hits G1 leaves.

## Runs, controls and validity

- **Reported runs:** three runs, after the code freeze (`python run.py`), checked against the predictions by `report.py`. `compare.py` checks that the three runs' results are identical (C1–C5) and that the C6 similarity digests match (P6.8).
- **Negative controls** (`python run.py --negative-control`), which must FAIL:
  - (a) C2's `full` design is served by the key without the user, so request 5 serves another customer's refund status;
  - (b) C6 is scored with labels ignored (every hit counted correct), so P6.2 cannot pass.
  - The report must show both failures and the run must exit 1.
- **Validity:** a run is invalid if the inputs or the code differ from their freezes, or if C6's isolation count doesn't match.

## Development changes before the code freeze (D-list)

- **D1:** C4b's re-elect design returns the leader's error to the leader's own caller, and only the waiters retry, which is what Go's singleflight does. The hand expectation had been 100 served and 0 errors; the code gives 99 and 1, and the prediction records 99 and 1. Kept as is, because it is a common design, and the article will say so.
