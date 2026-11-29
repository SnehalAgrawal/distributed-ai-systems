"""The key builder published in Article #49, copied verbatim (the article prints its output).

python key_builder.py   prints: True False False False
Kept exactly as published, so it is excluded from formatting.
"""

# fmt: off

import hashlib
import json
import unicodedata


def normalize(text: str) -> str:
    # Only changes you have decided can't change the answer:
    # Unicode form, case, and whitespace. Anything looser is a semantic cache.
    text = unicodedata.normalize("NFKC", text)
    return " ".join(text.casefold().split())


def response_cache_key(*, tenant_id, user_id, model, prompt_version, params,
                       tools_version, index_version, question):
    if not tenant_id:
        raise ValueError("every entry belongs to a tenant")
    parts = {
        "tenant": tenant_id,
        "user": user_id,          # None only for answers that use no account data
        "model": model,           # a pinned snapshot, never a moving alias
        "prompt": prompt_version,
        "params": params,         # temperature, max tokens, output schema, ...
        "tools": tools_version,
        "index": index_version,
        "question": normalize(question),
    }
    blob = json.dumps(parts, sort_keys=True, separators=(",", ":"))
    # Tenant and user stay readable, so a deletion can find every entry by prefix.
    return (f"resp:v1:{tenant_id}:{user_id or 'shared'}:"
            + hashlib.sha256(blob.encode("utf-8")).hexdigest())


if __name__ == "__main__":
    base = dict(tenant_id="acme", user_id=None, model="example-model-2026-10-01",
                prompt_version="support-v7",
                params={"temperature": 0, "max_tokens": 400},
                tools_version="tools-v3", index_version="kb-2026-11-20")
    q = "How do I cancel my subscription?"
    a = response_cache_key(**base, question=q)
    same_words = response_cache_key(**base, question="  how do I  cancel my subscription?")
    new_index = response_cache_key(**{**base, "index_version": "kb-2026-11-24"}, question=q)
    other_tenant = response_cache_key(**{**base, "tenant_id": "globex"}, question=q)
    one_user = response_cache_key(**{**base, "user_id": "u_42"}, question=q)
    print(a == same_words, a == new_index, a == other_tenant, a == one_user)
