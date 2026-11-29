# distributed-ai-systems

Runnable demos of how AI systems behave as distributed systems: queues, workers, rate limits, concurrency and backpressure. They accompany the AI engineering series on [snehalagrawal.com](https://snehalagrawal.com/articles/). Each demo is self-contained and runs locally, with no API keys, no model and no paid services, and each demo's README says what it needs.

| Demo | Article | What it shows |
|---|---|---|
| [01-ai-workload-scaling](01-ai-workload-scaling/) | [Scaling AI Workloads With Async Processing and Workers](https://snehalagrawal.com/articles/scaling-ai-workloads-with-async-processing-and-workers/) | A worker pool for a bulk import against a stand-in provider that enforces separate request, input-token and output-token limits: Little's law, where throughput stops growing and what extra workers produce instead, why a pool needs both a concurrency limit and a rate limit per provider limit, a burst against short-window enforcement, a bulk job starving interactive chat (and what a share, a workspace cap or a separate limit changes), queue length versus age with an estimate at admission, duplicate deliveries against a progress counter, and four levels of cancel. Protocol and configuration frozen before any code; three runs. Python standard library only, no model |
| [02-ai-systems-are-distributed-systems](02-ai-systems-are-distributed-systems/) | [AI Systems Are Distributed Systems Too](https://snehalagrawal.com/articles/ai-systems-are-distributed-systems-too/) | The support assistant as four services in separate processes (app, retrieval, a scripted model, payments) on loopback HTTP, with faults injected on purpose: a dependency stopped, slow or failing; bounded retries inside one deadline; a duplicate question with and without an idempotency key; a refund that payments committed while its reply was lost, under five retry policies (what payments holds versus what the app believes); a retry that makes a new decision; concurrent requests sharing the model's capacity; a stale index and out-of-order updates. JSON logs with one request id across every service, and a merged timeline. Protocol frozen before any code; three runs. Python standard library only, no model |
| [03-synchronous-vs-asynchronous-ai-workflows](03-synchronous-vs-asynchronous-ai-workflows/) | [Synchronous vs Asynchronous AI Workflows](https://snehalagrawal.com/articles/synchronous-vs-asynchronous-ai-workflows/) | One document pipeline (extract, summarize, classify, entities, validate) served two ways: a synchronous `POST /analyze` and a job API (`202` + `Location` + `Retry-After`, a SQLite job table, a separate worker, polling and a hybrid wait), against a scripted model and a stand-in load balancer with an idle timeout. A proxy timeout while the server keeps working, a server deadline below it, a client that disconnects, duplicate submissions with and without an idempotency key, a step that fails after the `202`, an API restart with the work in-process versus in a worker, 24 requests at once against bounded admission, cancel at a step boundary, and the hybrid wait. Protocol frozen before any code; three runs. Python standard library only, no model |
| [06-state-management-in-distributed-ai-systems](06-state-management-in-distributed-ai-systems/) | [State Management in Distributed AI Systems](https://snehalagrawal.com/articles/state-management-in-distributed-ai-systems/) | One support conversation's state written by several real processes in orders forced on purpose, with a scripted model and a fake clock: state in a process versus a store; a whole-transcript rewrite versus appended rows and one run per conversation; a slow summary rewrite over a redaction (blind write versus a version check, then drop, recompute or give up); a job delivered twice (one set of notes or two); a lock held across a model call versus a lease; a worker past its lease (a check on its own record versus a fencing token the receiving service checks); a lagging summary; erasing a phone number from seven stores by transcript, customer id or lineage, a background writer and a rebuild from an export; a stream killed mid-reply with and without a turn row; a provider-side copy after a lost reply. Protocol frozen before any code; a delegated review found two erasure bugs, fixed through a hashed addendum with v1's results kept; three v2 runs. Python standard library only, no model |

## Linting

The repository has one lint setup for every demo: [Ruff](https://docs.astral.sh/ruff/) for Python and [ESLint](https://eslint.org/) for JavaScript.

```bash
npm install                              # ESLint (repository root)
pip install -r requirements-dev.txt      # Ruff
npm run lint                             # both
```

## Conventions

- Every demo has a README with the exact setup that produced the numbers in its article.
- Raw run output (`runs/`) and `.env` files are not committed; the reported copies are in each demo's `results/`.
- Every number a demo produces describes that demo's stand-ins, not a real provider.
