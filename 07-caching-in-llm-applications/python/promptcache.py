"""C5: a calculator that applies documented prompt-cache rules to hypothetical traffic. Not a provider benchmark.

Rules (data/config.json, c5.rules): a lifetime (refreshed on read or not), write and read price multipliers,
a minimum cacheable length, and one availability rule: an entry can be read only after the request that wrote it
has started its response. A request whose cacheable prefix matches a readable, unexpired entry reads it; otherwise
it writes (if the prefix reaches the minimum) or is processed uncached.
"""

from common import CONFIG

C5 = CONFIG["c5"]


def start_times(traffic):
    n = traffic["requests"]
    if "every_s" in traffic:
        return [i * traffic["every_s"] for i in range(n)]
    c, d = traffic["concurrency"], C5["request_duration_s"]
    if traffic.get("warm_first"):
        # one request first; the rest start once its response has started, in waves of `c`
        return [0.0] + [C5["response_starts_after_s"] + ((i - 1) // c) * d for i in range(1, n)]
    return [(i // c) * d for i in range(n)]


def prefix_tokens(layout):
    p = C5["short_prompt"] if layout == "short" else C5["prompt"]
    return p["tools"] + p["system"] + p["policy"], p["account"] + p["conversation"] + p["question"]


def simulate_starts(rule, cached_part, starts, timestamp_on_top=False):
    """The rule loop on given start times: returns (writes, reads, uncached)."""
    writes = reads = uncached = 0
    entries = {}  # prefix id -> {"available_at", "expires_at"}
    for i, s in enumerate(starts):
        if cached_part < rule["min_tokens"]:
            uncached += 1  # "processed without caching, and no error is returned"
            continue
        prefix = f"ts-{i}" if timestamp_on_top else "stable"
        e = entries.get(prefix)
        if e and e["available_at"] <= s < e["expires_at"]:
            reads += 1
            if rule["refresh_on_read"]:
                e["expires_at"] = s + rule["ttl_s"]
            continue
        writes += 1
        if e is None or s >= e["expires_at"]:
            entries[prefix] = {"available_at": s + C5["response_starts_after_s"], "expires_at": s + rule["ttl_s"]}
        # an entry still pending (not yet readable) is kept as it is: this request writes as well
    return writes, reads, uncached


def simulate(rule_name, layout, traffic_name):
    rule = C5["rules"][rule_name]
    cached_part, volatile = prefix_tokens(layout)
    writes, reads, uncached = simulate_starts(
        rule, cached_part, start_times(C5["traffic"][traffic_name]), layout == "timestamp_on_top"
    )
    n = writes + reads + uncached
    prefix_mult = (writes * rule["write"] + reads * rule["read"] + uncached) / n
    total_mult = (prefix_mult * cached_part + volatile) / (cached_part + volatile)
    return {
        "rule": rule_name,
        "layout": layout,
        "traffic": traffic_name,
        "requests": n,
        "writes": writes,
        "reads": reads,
        "uncached": uncached,
        "cached_part_tokens": cached_part,
        "prefix_multiplier": round(prefix_mult, 5),
        "input_multiplier": round(total_mult, 5),
    }


def run():
    return [simulate(*case) for case in C5["cases"]]
