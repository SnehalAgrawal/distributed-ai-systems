"""The support assistant with its caches, in one process, on a fake clock.

- `Platform` holds what can change during a day: the prompt version, what the model alias points to, the index
  version, and billing's records. `oracle()` answers with no cache at all; every served reply is compared with it.
- `ResponseCache` keys entries with the published key builder (key_builder.py), under one of six designs that
  each leave out or blur one input. Each entry records its provenance: what produced it.
- `ToolCache` caches read-only tool results with a TTL, with or without the caller in the key.
- `SingleFlight` lets one request compute a missing entry while identical requests wait for it.
"""

import copy
import hashlib
import json
import threading

import model
from common import CONFIG, WORLD
from key_builder import normalize, response_cache_key

INTENTS = WORLD["intents"]


def route(question):
    q = normalize(question)
    for name in INTENTS["order"]:
        if any(k in q for k in INTENTS[name]["keywords"]):
            return name
    raise ValueError(f"no route for {question!r}")


class Billing:
    """Stand-in for the billing system: invoices and refund state per tenant and user, with injectable outages."""

    def __init__(self):
        self.users = {t: copy.deepcopy(WORLD["tenants"][t]["users"]) for t in WORLD["tenants"]}
        self.reads = 0
        self.writes = 0
        self.down_until = {}  # (tenant, user) -> fake time until which get_invoices fails

    def get_invoices(self, tenant, user, now=0):
        self.reads += 1
        if now < self.down_until.get((tenant, user), -1):
            return {"error": "503 from billing"}
        return {"invoices": copy.deepcopy(self.users[tenant][user]["invoices"])}

    def get_refund_status(self, tenant, user, now=0):
        self.reads += 1
        return copy.deepcopy(self.users[tenant][user]["refund"])

    def set_refund(self, tenant, user, refund):
        self.writes += 1
        self.users[tenant][user]["refund"] = dict(refund)


class Platform:
    def __init__(self, start=None):
        s = dict(CONFIG["start"], **(start or {}))
        self.prompt_version = s["prompt_version"]
        self.alias = s["model_alias"]
        self.alias_points_to = s["alias_points_to"]
        self.index_version = s["index_version"]
        self.tools_version = s["tools_version"]
        self.params = s["params"]
        self.billing = Billing()
        self.model_calls = 0

    def apply(self, event):
        if event["event"] == "index":
            self.index_version = event["to"]
        elif event["event"] == "prompt":
            self.prompt_version = event["to"]
        elif event["event"] == "alias":
            self.alias_points_to = event["to"]
        else:
            raise ValueError(event)

    def provenance(self, tenant, user, question):
        """Everything that shapes the answer to this request right now."""
        intent = route(question)
        account = INTENTS[intent]["route"] == "account"
        return {
            "tenant": tenant,
            "user": user if account else None,
            "snapshot": self.alias_points_to,
            "prompt": self.prompt_version,
            "index": self.index_version,
            "intent": intent,
        }

    def generate(self, tenant, user, question, now=0, count=True):
        """One pass through the pipeline with no cache: route, retrieve or call a tool, call the model."""
        intent = route(question)
        spec = INTENTS[intent]
        if count:
            self.model_calls += 1
        if spec["route"] == "help_center":
            text = WORLD["tenants"][tenant]["help_center"][self.index_version][spec["article"]]
            return model.reply(
                snapshot=self.alias_points_to,
                prompt_version=self.prompt_version,
                article_id=spec["article"],
                article_text=text,
            )
        tool = spec["tool"]
        reader = getattr(self.billing, tool)
        reads_before = self.billing.reads
        result = reader(tenant, user, now)
        if not count:  # the oracle must not disturb the counters it is compared against
            self.billing.reads = reads_before
        return model.reply(
            snapshot=self.alias_points_to, prompt_version=self.prompt_version, tool=tool, tool_result=result
        )

    def oracle(self, tenant, user, question, now=0):
        return self.generate(tenant, user, question, now, count=False)


def design_key(design, platform, tenant, user, question):
    """The published key builder, fed the inputs each design passes (one input left out or blurred)."""
    prov = platform.provenance(tenant, user, question)
    inputs = {
        "tenant_id": tenant,
        "user_id": prov["user"],
        "model": platform.alias_points_to,
        "prompt_version": platform.prompt_version,
        "params": platform.params,
        "tools_version": platform.tools_version,
        "index_version": platform.index_version,
        "question": question,
    }
    if design == "no_tenant":
        inputs["tenant_id"] = "all"
    elif design == "no_user":
        inputs["user_id"] = None
    elif design == "no_prompt":
        inputs["prompt_version"] = "support"
    elif design == "alias":
        inputs["model"] = platform.alias
    elif design == "no_index":
        inputs["index_version"] = "kb"
    elif design != "full":
        raise ValueError(design)
    return response_cache_key(**inputs)


CAUSE_FIELDS = ("tenant", "user", "snapshot", "prompt", "index")
CAUSE_NAMES = {"tenant": "tenant", "user": "user", "snapshot": "model", "prompt": "prompt", "index": "index"}


class ResponseCache:
    def __init__(self, design):
        self.design = design
        self.entries = {}

    def serve(self, platform, tenant, user, question, now=0):
        """Returns (reply, hit, entry_provenance)."""
        if self.design == "off":
            return platform.generate(tenant, user, question, now), False, None
        key = design_key(self.design, platform, tenant, user, question)
        if key in self.entries:
            entry = self.entries[key]
            return entry["reply"], True, entry["provenance"]
        reply = platform.generate(tenant, user, question, now)
        prov = platform.provenance(tenant, user, question)
        self.entries[key] = {"reply": reply, "provenance": prov}  # every reply here passed the (trivial) checks
        return reply, False, prov


def check_serve(platform, tenant, user, question, reply, entry_prov, now=0):
    """A serve is wrong when it differs from what the pipeline with no cache would answer now.
    The cause is every provenance field of the entry that differs from the current request's."""
    expected = platform.oracle(tenant, user, question, now)
    if reply == expected:
        return None
    current = platform.provenance(tenant, user, question)
    causes = [CAUSE_NAMES[f] for f in CAUSE_FIELDS if entry_prov and entry_prov[f] != current[f]]
    return causes or ["unexplained"]


def tool_key(tenant, user, tool, args, schema="tools-v3", with_caller=True):
    arg_hash = hashlib.sha256(json.dumps(args, sort_keys=True).encode()).hexdigest()[:16]
    if with_caller:
        return f"tool:v1:{tenant}:{user}:{tool}:{schema}:{arg_hash}"
    return f"tool:v1:{tool}:{schema}:{arg_hash}"


class ToolCache:
    """Read-only tool results with a TTL; an entry is valid while now < expires_at."""

    def __init__(self, ttl, error_ttl=0, error_as="error", with_caller=True):
        self.ttl, self.error_ttl, self.error_as, self.with_caller = ttl, error_ttl, error_as, with_caller
        self.entries = {}

    def get(self, key, now):
        e = self.entries.get(key)
        if e and now < e["expires_at"]:
            return e
        return None

    def call(self, billing, tenant, user, tool, now):
        key = tool_key(tenant, user, tool, {}, with_caller=self.with_caller)
        e = self.get(key, now)
        if e:
            return e["value"], True
        value = getattr(billing, tool)(tenant, user, now)
        ttl = self.ttl
        if value.get("error"):
            ttl = self.error_ttl
            if self.error_as == "empty":
                value = {"invoices": []}  # the failure stored as if it were an empty result
        if ttl > 0:
            self.entries[key] = {"value": value, "expires_at": now + ttl}
        return value, False

    def evict(self, tenant, user, tool):
        self.entries.pop(tool_key(tenant, user, tool, {}, with_caller=self.with_caller), None)


class SingleFlight:
    """Request coalescing: one caller computes a missing key; identical callers wait for its result.

    on_failure="share": waiters receive the leader's error.
    on_failure="reelect": waiters retry; the first to retry becomes the next leader.
    A result is stored in `cache` before the in-flight entry is removed, under the same lock, so a caller that
    arrives later finds it there.
    """

    def __init__(self, cache, on_failure="share"):
        self.cache = cache
        self.on_failure = on_failure
        self.lock = threading.Lock()
        self.inflight = {}  # key -> {"done": Event, "result": ..., "error": ..., "waiters": int}

    def waiters(self, key):
        with self.lock:
            f = self.inflight.get(key)
            return f["waiters"] if f else 0

    def do(self, key, fn):
        while True:
            with self.lock:
                if key in self.cache:
                    return self.cache[key]
                f = self.inflight.get(key)
                if f is None:
                    f = {"done": threading.Event(), "result": None, "error": None, "waiters": 0}
                    self.inflight[key] = f
                    leader = True
                else:
                    f["waiters"] += 1
                    leader = False
            if leader:
                try:
                    result = fn()
                except Exception as exc:  # handed to the waiters
                    with self.lock:
                        f["error"] = exc
                        del self.inflight[key]
                    f["done"].set()
                    raise
                with self.lock:
                    self.cache[key] = result
                    f["result"] = result
                    del self.inflight[key]
                f["done"].set()
                return result
            f["done"].wait()
            if f["error"] is None:
                return f["result"]
            if self.on_failure == "share":
                raise f["error"]
            # reelect: loop and try again
