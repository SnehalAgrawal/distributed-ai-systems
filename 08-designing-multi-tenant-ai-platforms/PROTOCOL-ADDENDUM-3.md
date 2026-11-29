# Protocol addendum 3

Written on 2026-11-29, after round 2 of the delegated review (the same kind of separate Claude agent, working on a fresh copy, which reproduced v3 exactly) and before any code change.

- **Hashes:** the SHA-256 of this file and of `data/sensitivity-addendum-3.json` are recorded in `results/freeze-inputs-addendum-3.json` before the change.
- **What stays as it was:** no earlier input is edited.
- **The v3 results:** kept unchanged in `results/v3/`.

## Findings

1. **`charge_rejected` (addendum 1) charges more than the documented rule implies.**
   - It charges a request unit at every request bucket on the attempt's path, including the provider's for attempts the platform itself rejected. The provider never received those.
   - The review's probe found:
     - D2's limit binds because the platform's own limiter counts the attempts it rejects;
     - charging only attempts that reach the provider leaves D2 identical to D1.
   - OpenAI documents that "unsuccessful requests contribute to your per-minute limit", but not exactly how. So "as OpenAI documents" was too strong for this variant.
   - The variant's charging also produced 14 provider 429s on D3's chat, 3 of them after acme's batch had finished.
2. **Two explanations rest on probes that aren't in the reported results:**
   - whole-second retry-after bunching retries onto the same instants, and chat winning ties under the default order;
   - D5's first acme item being dequeued almost at once and then losing admission races.
3. **The "ties reversed and random" check didn't show the cause of its mismatch,** which was D6's whole-run count. The report header also said every post-freeze outcome was known from the probes, but addendum 2's seeds 2 and 3 had not been run.

## Change

1. **`noisy_t3.Sim(charge_rejected=…)` also accepts two scoped values:**
   - `"provider"`: a rejected attempt is charged one request at the provider only if it passed the platform's limits;
   - `"platform"`: it is charged one request at the platform's own request buckets only.

   `True` keeps the addendum 1 meaning (every request bucket on the path), so v3's variants reproduce.
2. **`data/sensitivity-addendum-3.json`** adds two variants: `charge_rejected_provider_only` and `charge_rejected_platform_only`.
3. **`sensitivity.py`** adds two diagnostics. They are recorded under `post_freeze.diagnostics` and don't change any simulated outcome:
   - **`ceil_mechanism`:** for D1 under `retry_ceil_1s` and under `retry_ceil_1s_ties_reversed`, it records:
     - the share of batch admission attempts made at a whole second;
     - chat rejections;
     - how many chat rejections happened at an instant shared with at least one batch attempt;
     - how many chat attempts at such instants were admitted.
   - **`d5_first_item`:** for D5 as frozen and under ties reversed, the time from acme's batch arriving to its first item being dequeued, and to that item being admitted.
4. **Report wording:**
   - the "ties reversed and random" line also prints D6's whole-run chat count against the baseline;
   - the post-freeze header says that addendum 2's seeds 2 and 3 were not run beforehand.

## Expectations for v4

- **D1. Everything in v3 is unchanged.** `results.json` differs from v3 only by the two new variants and `post_freeze.diagnostics`. Each run is still 20 PASS and 2 FAIL.
- **D2. `charge_rejected_provider_only`:** D2's chat metrics equal D1's, and D2 has 0 platform rejections. This is known from the review's probe.
- **D3. `charge_rejected_platform_only`:** D2's chat metrics differ from D1's, and D2 has more than 0 platform rejections. This is known from the review's probe.
- **D4. Under `charge_rejected_provider_only`,** D3's chat gets 0 provider 429s. This is known from the review's probe.
- **D5. `ceil_mechanism`:**
  - under `retry_ceil_1s`, more than half of D1's batch attempts are at whole seconds, D1 has 0 chat rejections, and chat attempts at shared instants are admitted;
  - under ties reversed, every chat rejection happens at a shared instant.

  The probe's figures were about 81%, and every rejection at a tied instant.
- **D6. `d5_first_item`:** as frozen, acme's first item is dequeued within 0.1 s and admitted 6.388 s after its batch arrived. The review's probe found 0.013 s and 6.388 s.
