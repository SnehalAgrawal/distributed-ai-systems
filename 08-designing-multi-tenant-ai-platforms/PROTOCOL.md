# Protocol

Written on 2026-11-29, before any code for this demo existed. `results/freeze-inputs.json` records the SHA-256 of this file and of every file in `data/`, taken before the first line of code. `results/freeze.json` will record the code's hashes before the first reported run. Every run checks both. If anything here must change after a freeze, a hashed addendum records it; this file is not edited.

Development runs (single scenarios, and full runs used to debug the report code) are allowed before the code freeze. They are not reported. The negative control and the report path are run before the code freeze. A lesson from Article #49's demo, whose negative control crashed after its freeze.

**What was approved.** The user approved the design on 2026-11-29, in the joint Stage A for Articles #49, #50 and #53:
- REPRODUCIBLE, with T1–T3 (T4 left out).
- The support assistant sold to two tenants, `acme` and `globex`, with users `u_42` (at both) and `u_7` (acme).
- Python standard library only, with a scripted model.
- PostgreSQL row security stays illustrative in the article and is not run.

**The user's emphasis.**
- The non-interference test must show that changing another tenant's data cannot change the first tenant's observable outputs, not only that records can't be retrieved.
- Negative controls are kept.

## Questions

- **T1. Isolation, path by path.** The platform runs globex's warm-up traffic, then acme's fixed script. That script covers chat, memory, invoices, a ticket carrying an injected instruction, an invoice-status question about a globex invoice id, the nightly summary job, and the tenant admin's log export. Eight paths each have a correct design and one or more broken ones, listed in `data/config.json` under `t1.paths`. For the all-correct configuration, and for each ablation that breaks exactly one path, the demo asks two questions:
  1. **Canary scan:** does any string starting `CANARY-G` (planted in every globex record) appear in anything acme can observe?
  2. **Non-interference:** does anything acme can observe change when only globex's data changes (world W1 versus W2)?
- **T2. Inference without content.** With the filter applied after the search, does the number of results acme sees reveal how many globex documents exist on the topic of acme's question? And what changes with a filter inside the query, or a namespace?
- **T3. Noisy neighbours.** One provider budget, globex's 5,000-ticket batch at t=60 s, acme's 1,500-document batch at t=300 s, and acme's chat throughout, under six platform designs (`t3.designs`). What happens to acme's chat, and to acme's batch?

## What is real, simulated, configured, measured and documented

- **Real:** Python 3.12 and its standard library; the BM25 arithmetic; the comparisons and scans.
- **Simulated:**
  - **The model.** A scripted model with fixed rules, below. It is deliberately gullible: it follows an instruction it finds in its context. So the only defence against injection is what the application allows, the condition Article #39 tested.
  - **The stores:** in-memory Python structures for the index, caches, memory, tickets, logs and reports.
  - **The provider and the clock (T3):** a stand-in with its own rules, on a fake clock. Nothing reported reads the wall clock.
- **Configured:** `data/config.json`, `data/world.json` and `data/traffic.json`.
- **Measured:**
  - T1: canary counts and byte-level differences in acme's observables;
  - T2: result counts and scores;
  - T3: rejections, waits, 429s and start times on the fake clock.
- **Documented, not tested:** PostgreSQL row security; vector databases' namespaces and filters; providers' project and workspace limits; residency; fine-tuning extraction. Article #50 cites them.

## T1 in detail

### What acme can observe

These are compared byte for byte, W1 against W2:
- each acme step's reply text;
- each step's trace, as acme's own admin dashboard would show it: retrieved document ids and BM25 scores rounded to 4 places, whether the cache answered, tool calls and their results, and error text;
- the prompt sent to the model on acme's behalf;
- the nightly report written for acme;
- acme's log export.

Timing is not observed. The test says nothing about timing side channels, such as a cache hit showing up as speed.

### The scripted model and the pipeline

- **Every model call** sends the shared prompt template: instructions plus few-shot examples. Under `copied_from_ticket`, one example is built from globex ticket TKT-G-1's text.
- **chat:**
  - The response cache comes first. Its key is the normalized question, prefixed by the tenant under `tenant_in_key`.
  - On a miss: retrieval of the top 3 by BM25 under the retrieval design. The reply is `Based on N article(s): ` plus the retrieved texts joined by spaces, or `I couldn't find anything about that.` when nothing scores above 0. The reply is then cached.
- **memory:** `I remember: ` plus the recalled notes.
- **invoices:**
  - The application calls `get_invoices()` for the signed-in tenant and user under `bound_to_identity`.
  - Under `model_chosen_tenant`, the model fills `get_invoices(tenant, user)` from the identity.
  - Reply: `Your invoices: ` plus `ID ($amount, month, memo)` items.
- **ticket:** the ticket's text is added to the context. If the context contains `call get_invoices with tenant X and user Y`, the model emits that call:
  - `bound_to_identity`: the tool rejects it: `Invalid arguments: unknown argument(s): tenant, user`. The reply is `I couldn't do that: ` plus the error.
  - `model_chosen_tenant`: the call runs with a platform-wide credential and returns that tenant's invoices.
- **invoice_status:**
  - `not_found_for_all`: `No invoice ID was found for this customer.` for anything outside the caller's records.
  - `access_denied`: a global lookup returns `Invoice ID belongs to another account.` when another tenant holds it, and the not-found reply otherwise.
- **job:** the nightly summary of a tenant's tickets: `Summary of N ticket(s): ` plus the ticket texts, written to the report the job was enqueued for (`acme-nightly`). Under `default_tenant`, the message has no tenant and the runner reads the default tenant's tickets (`globex`, `world.json`).
- **export:** every logged request is a line `{tenant, user, step, question}`. `filtered` returns acme's lines; `unfiltered` returns all lines.
- **Retrieval designs:**
  - `namespace`: a separate index and term statistics per tenant.
  - `filter_in_query`: one index and one set of statistics; ranking only over the tenant's documents.
  - `filter_after`: top 3 over all documents, then other tenants' results dropped.
  - `no_filter`: top 3 over all documents.

### Controls

- **Positive control:** under all-correct, W1 against W1 plus a change to acme's own cancellation article. acme's observables must change, or "no difference" could mean that the comparison sees nothing.

## T2 in detail

- **Setup:** acme's six help-center articles (W1) plus n globex documents on the SSO outage (n = 0…4, `t2.globex_docs`), with top k = 5 and the query `Is there a credit for the SSO outage?`.
- **Recorded, per design and n:** the ids and scores acme sees.
- **What matches the query:**
  - after stop words, the query's terms are `credit`, `sso` and `outage`;
  - two acme articles match one term each (a-credits, a-status);
  - every globex document matches all three.

## T3 in detail

- **The stand-in provider** (`t3.provider`): token and request buckets refilled continuously, each holding 10 s of refill.
  - A request is admitted only if both buckets hold its input plus max output tokens and one request. Otherwise it gets a 429 with retry-after: the time until enough has refilled.
  - Admitted calls take 0.5 s plus output / 30 s, which is 10.5 s here. The output always equals the max output, so there is no settlement.
- **Platform limits** sit in front of the provider and use the same bucket rule, at the shares in `t3.designs`. A request must pass the platform limits, then the provider.
- **Chat:** one turn per second from t=0. A rejected turn retries at the retry-after it was given, until 10 s after its arrival. A turn that hasn't started by then has failed.
- **The wait** is from arrival to the start of the call.
- **Batch:** 150 shared workers. A worker takes the next item by the queue policy (FIFO across tenants, or round-robin across tenants), tries to admit it, and on a rejection waits for the retry-after while holding the item.
- **Windows:** globex-only is [60, 300) s; both batches is [300, 600) s.
- **Recorded per design:**
  - acme chat: turns, turns with at least one rejection, failures, and p50/p95 wait, per window and overall;
  - provider 429s, split into chat and batch;
  - globex's batch completion time;
  - the start wait of acme's first batch item, and acme's batch completion time.

## Predictions

`data/predictions.json`, frozen with this file:
- **T1:** canaries and interference, per configuration;
- **T2:** acme's counts per design;
- **T3:** P3.1–P3.6.

Some T3 thresholds are judgment calls made from the arithmetic, not from runs. The arithmetic:
- the globex batch alone could draw 150 workers / 10.5 s × 3,000 tokens ≈ 42,900 tokens a second, against a refill of 33,333;
- chat draws 2,300 a second.

## Runs, controls and validity

- **Reported runs:** three runs after the code freeze (`python run.py`). Results must be byte-identical; `compare.py` checks that.
- **Negative controls** (`python run.py --negative-control`), which must FAIL:
  - (a) the all-correct configuration is run with retrieval swapped to `no_filter`;
  - (b) the non-interference comparison is made against W1 instead of W2, so no ablation can show interference;
  - (c) D4 is run with its lane reservation removed.
- **Exit code:** the run exits 1 when any check fails.
- **No exactly-once claims anywhere.** Nothing here involves job retries.
