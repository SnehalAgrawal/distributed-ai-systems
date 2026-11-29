# 08 · Designing multi-tenant AI platforms

The companion demo for [Designing Multi-Tenant AI Platforms](https://snehalagrawal.com/articles/designing-multi-tenant-ai-platforms/) (Article #50).

**The setting.** The support assistant serves two tenants, `acme` and `globex`.
- `u_42` is a customer at both, because user ids are unique only within a tenant. `u_7` is at acme.
- Every globex record carries a planted canary string (`CANARY-G…`).

**What it asks.** Three questions:
- **T1, isolation path by path:** for eight paths, does globex's data reach anything acme can observe (a canary scan)? And does anything acme can observe change when only globex's data changes (a non-interference test)?
- **T2, inference without content:** can acme learn how many globex documents exist on a topic from its own result counts?
- **T3, noisy neighbours:** what do six platform designs do to acme's chat when globex's batch, and then acme's own, share one provider budget?

**What is real and what is a stand-in.**
- The model is scripted (fixed rules, no inference) and deliberately gullible: it follows an instruction it finds in its context.
- T3's provider is a stand-in with its own rules, on a fake clock. Its chat figures depend on those rules (see "How far the T3 figures generalize").
- Every number describes this demo, not a provider or a product.

**Terms.** These are the same as in Articles #49 and #53:
- **Tenant:** a company using the assistant.
- **User:** one of a tenant's customers.
- **Leak:** another tenant's data in what a tenant can observe.
- **Interference:** a tenant's observable output changes when only another tenant's data changed.
- **Budget:** tokens per minute.
- **Cap:** a limit that protects the others without reserving anything.
- **Reserved capacity:** a share nobody else can use.

**Requirements.** Python 3.10+, standard library only. No model, no network, no ports. A run takes about a minute, most of it the post-freeze T3 variants.

## What it shows

Results from the three reported v4 runs:
- **Frozen checks:** 20 passed and 2 failed in each run. Both failures are predictions about T3, discussed below.
- **Reproducibility:** `results.json` is byte-identical across the three runs.
- **Freezes:** [PROTOCOL.md](PROTOCOL.md) and every prediction were frozen before any code existed.
- **After a delegated review in two rounds:** three hashed addenda added checks made after the freeze. They test how far the figures generalize and don't change the frozen ones (see "Setup").

### T1: canary scan and non-interference, path by path

What acme can observe:
- replies;
- the trace acme's admin dashboard would show: retrieved ids and BM25 scores, cache hits, tool calls, errors;
- the prompts sent on acme's behalf;
- acme's nightly report and acme's log export.

Timing is not observed.

| Path | Design | Canaries in acme's observables | acme's output changed when only globex's data changed |
|---|---|---|---|
| all | every correct design | 0 | no |
| retrieval | namespace per tenant (correct) | 0 | no |
| retrieval | shared index, filter inside the query | 0 | **yes**: the scores in acme's trace, because term statistics are shared |
| retrieval | shared index, filter after the top 3 | 0 | **yes**: a2's reply went from one acme article to "I couldn't find anything about that." when globex added a document |
| retrieval | no filter | 3 (a1, a2) | yes |
| response cache | key without the tenant | 1 (a1: globex's cancellation steps) | yes |
| memory | keyed by user id alone | 1 (a3: globex u_42's note, recalled for acme u_42) | yes |
| background job | the message lost its tenant; the runner used its default | 1 (a7: globex's ticket in acme's nightly report) | yes |
| tools | platform-wide credential, tenant chosen by the model | 1 (a5: an injected instruction in acme's own ticket fetched globex's invoice) | yes |
| errors | "belongs to another account" for another tenant's invoice id | 0 | **yes**: "belongs to another account" when it existed, "not found" when it didn't |
| log export | no tenant filter | 1 (a8) | yes |
| prompt template | a few-shot example copied from a globex ticket | 6 (every model call) | yes |

**Controls.**
- **The three rows in bold:** the canary scan finds nothing, but globex's data still shapes what acme sees. That is the case the non-interference test exists for.
- **Correct tool binding:** under it, the same injected instruction got `Invalid arguments: unknown argument(s): tenant, user`.
- **Positive control:** changing acme's own cancellation article changed a1 and a2. So "no difference" isn't a comparison that sees nothing.
  - It exercises one channel, the help center.
  - Each other observable channel is shown to be compared by at least one ablation: the prompt by the few-shot example, the trace by filter_in_query, the report by the job, the export by the log export.

**What the non-interference test needs** (a post-freeze check, addendum 1).
- **How the frozen W2 was built:** it was aimed at acme's script. It adds a globex document on the topic of acme's step a2, and renames the invoice id acme's step a6 asks about.
- **A W2 that changes only globex's canary strings:** the comparison finds no difference for the three bold rows. Every other ablation is still caught, by its canary or its difference.
- **A W2 that adds one globex document on an unrelated topic:** the comparison catches both shared-index designs again, at a1 and a2.
- **What follows:** a pass covers the changes that were made, so the change has to touch what the tested tenant asks about.

**Correct by construction.** The correct designs are written to be correct. T1 shows that the broken designs break and that the two checks detect it. It doesn't show that any product's namespaces or filters are safe; those need the same tests.

### T2: inference from result counts

Query "Is there a credit for the SSO outage?", top 5, with globex holding 0–4 documents on that topic:

| Design | Results acme sees (0, 1, 2, 3, 4 globex documents) | acme's top score |
|---|---|---|
| namespace | 2, 2, 2, 2, 2 | 1.6972 every time |
| filter inside the query | 2, 2, 2, 2, 2 | 1.6972, 1.2795, 1.0376, 0.8697, 0.7495 |
| filter after the search | 2, 2, 2, 2, 1 | 1.6972, 1.2795, 1.0376, 0.8697, 0.7495 |

- **When the count drops:** only once globex's documents fill the top 5.
- **Why the scores move with every document:** BM25's statistics are shared across the index. That covers document frequencies, the document count and the average document length.
- **Rankings move too, not only scores** (a post-freeze check, addendum 1). With top 1 and the filter inside the query, one globex document containing "outage" moved acme's top result from a-status (1.6972) to a-credits (1.6439).
  - So under a top-k cutoff, another tenant's documents can change which of a tenant's own documents it sees.
  - In the frozen fixture, acme's two matching articles kept their order, so only the scores showed it.
- **Vector search** (general knowledge, not tested here):
  - Exact cosine similarity between two vectors doesn't depend on other documents.
  - Approximate indexes built over every tenant's vectors, filtered approximate search, and score normalisation in hybrid search can.

### T3: one provider budget, two tenants

- **The budget:** a stand-in provider with 2,000,000 tokens and 10,000 requests per minute, as continuously refilled buckets holding 10 s each.
- **The stand-in's rules:**
  - A rejected request costs nothing.
  - Retry-after is exact, to the microsecond.
  - Simultaneous events are handled in the order they were scheduled.
- **The traffic:**
  - acme's chat: one turn a second for 20 minutes, 2,300 tokens each, 10 s deadline;
  - globex's 5,000-ticket batch 60 s in and acme's 1,500-document batch 300 s in, each item 3,000 tokens and 10.5 s;
  - 150 shared batch workers.

| Design | acme chat turns rejected at least once (globex only / both batches) | provider 429s | acme's first batch item waited | globex batch done |
|---|---|---|---|---|
| D1 one FIFO queue, no limits | 174/240 / 226/300 (p95 wait 0.065 s, none failed) | 412,357 batch, 678 chat | 229 s | 547 s |
| D2 per-tenant request limits (50% of RPM) | identical to D1: the request limit never binds | same as D1 | 229 s | 547 s |
| D3 per-tenant token budgets (50% each), fair queue | 0/240 / 145/300 (acme's own batch shares acme's budget) | 0 | 0.08 s | 962 s |
| D4 interactive lane reserved 20%, batch lane 80%, FIFO | 0/240 / 0/300 | 0 | 313 s | 623 s |
| D5 as D4 with a fair queue | 0/240 / 0/300 | 0 | 6.4 s | 792 s |
| D6 per-tenant caps of 70% (140% in total), fair queue | 0/240 / 200/300 | 323 chat, 190,337 batch | 0.03 s | 777 s |

**Reading the last two columns.**
- **acme's first batch item waited:** from acme's batch arriving to its first item starting.
  - In D5 the fair queue handed that item to a worker 0.013 s after it arrived (the `d5_first_item` diagnostic, addendum 3). The rest of the 6.4 s was that worker losing the retry race at the shared batch lane to workers holding globex items: fairness ends at the dequeue. That is why it moves with the order of simultaneous events (below).
- **globex batch done:** the price of protection. Reserved or partitioned capacity sits idle when its owner doesn't use it.
  - With no limits, globex's batch finished at 547 s.
  - With lanes, at 623 s (D4).
  - With a 50% budget it couldn't exceed even while acme was idle, at 962 s (D3).

**Failed predictions.**
- **P3.1:** chat was rejected at least once in 174 of 240 turns, as predicted, but the p95 wait was 0.065 s, not above 1 s.
  - **Why so short:** the stand-in returns an exact retry-after, and a chat turn needs fewer tokens than a batch item, so chat got in within tens of milliseconds and no turn failed.
  - **What that shows:** a share of turns hitting 429s doesn't by itself say how long users wait.
- **P3.3:** in the both-batches window, 145 of 300 turns (48%) were rejected, just under the predicted 50%. Per-tenant token budgets protected acme from globex completely, but not from acme's own batch.

### How far the T3 figures generalize

These are post-freeze checks (addenda 1–3), made after the delegated review. They are not predictions: the review's probes or an exploratory run had shown most of them first. Addendum 2's random seeds 2 and 3 had not been run.

| Variant of the stand-in | D1 chat rejected, globex only (p95, failed) | D2 same as D1? | D3 chat rejected, both batches | D4 and D5 chat rejected | D5 acme's first item | globex done D1 / D4 |
|---|---|---|---|---|---|---|
| as frozen | 174/240 (0.065 s, 0) | yes | 145/300 | 0 | 6.4 s | 547 / 623 s |
| a rejected attempt uses a request at the provider only, if it reached the provider | 174/240 (0.064 s, 0) | yes | 145/300 | 0 | 6.4 s | 561 / 623 s |
| … at the platform's own limiter only | 174/240 (0.065 s, 0) | **no**: 167/240; the request limit binds (440,795 platform rejections) | 145/300 | 0 | 6.4 s | 547 / 623 s |
| … at every limiter on its path, the provider's included | 174/240 (0.064 s, 0) | **no**: 169/240 (467,727 platform rejections) | 147/300 | 0 | 2.3 s | 561 / 646 s |
| simultaneous events in reverse order | 178/240 (0.065 s, 0) | yes | 145/300 | 0 | 0.3 s | 620 / 786 s |
| simultaneous events in random order (3 seeds) | 175–177/240 (0.065 s, 0) | yes | 145/300 | 0 | 0.5–1.1 s | 556–557 / 636–648 s |
| batch retry-after with 0–100% jitter | 173/240 (0.064 s, 0) | yes | 141/300 | 0 | 2.6 s | 568 / 650 s |
| retry-after rounded up to 1 s | **0/240** | yes | **0/300** | 0 | 0.0 s | 688.5 / 792.5 s |
| … and simultaneous events reversed | 168/240 (1.0 s, 0) | yes | 147/300 | 0 | 1.5 s | 688.5 / 792.5 s |
| … and in random order (3 seeds) | 167–176/240 (8.0 s, **19–29 failed**) | yes | 154–161/300 | 0 | 1.0–1.5 s | 563.5–590.5 / 657.5–669.5 s |
| chat 3,000 tokens | 204/240 (4.4 s, 0) | yes | 186/300 | 0 | 6.4 s | 554 / 623 s |
| chat 3,500 tokens | 231/240 (6.6 s, **218 failed**) | yes | 205/300 | 0 | 6.4 s | 513 / 623 s |

What holds under every variant:
- **Lanes:** the interactive lane (D4, D5) never let a chat turn be rejected.
- **Token budgets:** while only globex's batch ran, per-tenant budgets (D3) never let it reject acme's chat. Once acme's own batch ran, its chat was rejected in every variant except the whole-second retry-after with the frozen tie order. (Charging at every limiter, the provider's included, gave D3's chat 14 provider 429s over the whole run, 3 of them after acme's batch had finished; that reading charges the provider for attempts it never received, and charging at the provider only gave 0.)
- **Fair queues:** acme's first batch item started within 7 s with a fair queue (D5), and after more than 200 s with FIFO (D1, D4).
- **Request limits:** a per-tenant request limit (D2) never protected chat meaningfully. At best, 169 of 240 turns were rejected, against 174 with no limit.

What depends on the stand-in:
- **How much D1's chat suffers:** from no rejections at all, to 0.065 s waits, to dozens of failed turns. It depends on retry-after precision, on how simultaneous retries are ordered, and on how chat's size compares with a batch item's.
  - With a whole-second retry-after, globex's retries bunch onto the same instants: 27,202 of 31,446 batch attempts fell on a whole second (the `ceil_mechanism` diagnostic, addendum 3).
  - Chat turns arriving at those instants are then decided by the tie order. Every chat arrival is scheduled at t=0, before any batch event, so in the frozen order chat goes first: it was admitted 597 times at an instant shared with batch attempts, and never rejected. With the order reversed, all 456 chat rejections came at shared instants.
  - OpenAI's guide describes `Retry-After` as "the minimum number of seconds to wait" and recommends adding "a small random delay". OpenAI also documents that "unsuccessful requests contribute to your per-minute limit", which the frozen stand-in doesn't model.
- **Whether D2's request limit binds:** only when the platform's own limiter counts the attempts it rejects. Charging only the attempts that reach the provider leaves D2 identical to D1. OpenAI documents that unsuccessful requests count, without saying exactly how.
- **D5's 6.4 s and every completion time:** these move with the event order.

**Post-freeze expectations that didn't hold.** "Ties reversed and random" expected D3's and D6's chat metrics to equal the baseline.
- D3's did.
- D6's were identical in both reported windows, but its count over the whole run went from 215 to 213 turns under random ties.

The check stays as written and is reported as not met.

## How to run

```bash
cd python
python3 run.py                      # T1-T3 and the post-freeze checks; writes runs/<UTC>/results.json and report.txt; exits 1 if any frozen check fails
python3 run.py --negative-control   # must FAIL; lists the checks that fail only under the controls (12 expected)
python3 compare.py ../runs/A ../runs/B ../runs/C
python3 -m unittest test_demo       # 8 tests
python3 freeze.py                   # checks inputs and code against the freeze files
```

## Setup that produced the reported numbers

**Software.** Python 3.12.13, macOS 26.7.3, Apple silicon.

**Freezes.**
- **Inputs:** [PROTOCOL.md](PROTOCOL.md) and `data/` (including [data/predictions.json](data/predictions.json)) frozen at 2026-11-29T08:21:55Z, before any code existed ([results/freeze-inputs.json](results/freeze-inputs.json)).
- **Code v1:** frozen at 08:25:22Z ([results/v1/freeze.json](results/v1/freeze.json)). The only development change before that freeze was a bug fix: a wrong key lookup for the job runner's default tenant, which crashed the first development run of T1.
- **After the delegated review** (a separate Claude agent, which reproduced v1 exactly):
  - [PROTOCOL-ADDENDUM-1.md](PROTOCOL-ADDENDUM-1.md) and `data/sensitivity-addendum-1.json` were hashed at 08:41:37Z, before any code change.
  - v2's code was frozen at 08:46:02Z.
  - [PROTOCOL-ADDENDUM-2.md](PROTOCOL-ADDENDUM-2.md) and `data/sensitivity-addendum-2.json` were hashed at 08:50:38Z.
  - v3's code was frozen at 08:52:05Z.
  - After round 2 of the review (same kind of agent, fresh copy, v3 reproduced exactly), [PROTOCOL-ADDENDUM-3.md](PROTOCOL-ADDENDUM-3.md) and `data/sensitivity-addendum-3.json` were hashed at 09:08:48Z: rejected attempts charged at the provider only or at the platform only, and two diagnostics.
  - v4's code was frozen at 09:10:52Z ([results/freeze.json](results/freeze.json), 12 files).
- **What changed in v2–v4:** the post-freeze checks, the negative control's comparison, the examples in `results.json`, and a stricter unit test for the worlds.
  - No frozen check changed.
  - Apart from the T1 examples and the new `post_freeze` key, `results.json` is identical to v1's.
  - v1, v2 and v3 are kept in [results/v1/](results/v1/), [results/v2/](results/v2/) and [results/v3/](results/v3/).

**Reported runs.** 20261129T091052Z, 20261129T091213Z and 20261129T091335Z: 20 of 22 frozen checks passed in each. `results.json` is identical in all three (`3f697e9a…`, [results/compare.txt](results/compare.txt)).

**Negative control** ([results/negative-control.txt](results/negative-control.txt)):
- **Result:** the 12 checks that pass in the reported runs fail under the controls, as expected; the 2 failed predictions fail in both.
- **The three controls,** each tested before the first code freeze:
  - (a) the "all correct" run with retrieval unfiltered;
  - (b) every ablation compared against W1 instead of W2, so no interference can show;
  - (c) D4 without its lane reservation.

**Checks.** 8 unit tests pass. Ruff 0.17.6 check and format clean.

**What to expect elsewhere.** The same results: nothing depends on timing or on the machine. Some T3 figures depend on how the simulator orders simultaneous events; the order is fixed, so they reproduce.

## Files

- `python/platform_t1.py`: the platform and its designs, the canary scan and the comparison.
- `python/bm25.py`: BM25, with ranking over one owner's documents or all of them.
- `python/inference_t2.py`: the T2 sweep.
- `python/noisy_t3.py`: the T3 simulation; its keyword options (post-freeze) default to the frozen rules.
- `python/sensitivity.py`: the post-freeze checks.
- `python/common.py`: fixtures, the worlds (W1, W2, PC, and the two post-freeze worlds), and the text rule copied from 02.
- `python/scenarios.py`, `report.py`, `run.py`, `compare.py`, `freeze.py`, `test_demo.py`.
- `data/`:
  - `world.json`: W1, the W2 overlay that changes only globex, and the positive-control overlay that changes only acme;
  - `traffic.json`, `config.json`, `predictions.json`;
  - `sensitivity-addendum-1.json`, `-2.json` and `-3.json`.
