"""T3: one shared provider budget, two tenants' batches and acme's chat, on a fake clock (discrete events).

The stand-in provider and the platform limits use one rule (data/config.json, t3): continuously refilled buckets
holding 10 s of refill; a request is admitted only if every bucket it needs holds enough, and then takes from all
of them at once; otherwise it is rejected with retry-after = the longest time until its buckets refill enough.

Keyword options (PROTOCOL-ADDENDUM-1.md) default to the frozen behaviour; sensitivity.py uses them after the freeze:
charge_rejected, retry_ceil_s, ties ("push", "reverse" or a random seed), batch_jitter_seed, chat_tokens.
"""

import heapq
import math
import random
from collections import deque

from common import CONFIG

T3 = CONFIG["t3"]
TENANTS = ("acme", "globex")


class Bucket:
    def __init__(self, per_minute, seconds):
        self.rate = per_minute / 60.0
        self.capacity = self.rate * seconds
        self.level = self.capacity
        self.t = 0.0

    def refill(self, t):
        self.level = min(self.capacity, self.level + (t - self.t) * self.rate)
        self.t = t

    def deficit_time(self, amount, t):
        self.refill(t)
        return 0.0 if self.level >= amount else (amount - self.level) / self.rate


class Sim:
    def __init__(
        self,
        design,
        remove_lane_reservation=False,
        charge_rejected=False,
        retry_ceil_s=None,
        ties="push",
        batch_jitter_seed=None,
        chat_tokens=None,
    ):
        self.design = design
        self.charge_rejected = charge_rejected
        self.retry_ceil_s = retry_ceil_s
        self.ties = ties
        self.tie_rng = random.Random(ties) if ties not in ("push", "reverse") else None
        self.jitter_rng = random.Random(batch_jitter_seed) if batch_jitter_seed is not None else None
        ch = T3["chat"]
        self.chat_tokens = chat_tokens if chat_tokens is not None else ch["input"] + ch["max_output"]
        spec = T3["designs"][design]
        self.queue_policy = spec["queue"]
        p, s = T3["provider"], T3["provider"]["bucket_seconds"]
        self.provider = [("tokens", Bucket(p["tpm"], s)), ("requests", Bucket(p["rpm"], s))]
        tpm, rpm = p["tpm"], p["rpm"]
        self.platform = {}  # (kind, tenant) -> [(unit, bucket)]
        if design == "D2_request_share":
            per = {t: Bucket(0.5 * rpm, s) for t in TENANTS}
            for t in TENANTS:
                self.platform[("chat", t)] = self.platform[("batch", t)] = [("requests", per[t])]
        elif design == "D3_tenant_tokens":
            per = {t: Bucket(0.5 * tpm, s) for t in TENANTS}
            for t in TENANTS:
                self.platform[("chat", t)] = self.platform[("batch", t)] = [("tokens", per[t])]
        elif design in ("D4_lanes_fifo", "D5_lanes_fair"):
            if remove_lane_reservation:  # negative control (c): one lane for everything
                lane = Bucket(tpm, s)
                interactive = batch = lane
            else:
                interactive, batch = Bucket(0.2 * tpm, s), Bucket(0.8 * tpm, s)
            for t in TENANTS:
                self.platform[("chat", t)] = [("tokens", interactive)]
                self.platform[("batch", t)] = [("tokens", batch)]
        elif design == "D6_caps_fair":
            per = {t: Bucket(0.7 * tpm, s) for t in TENANTS}
            for t in TENANTS:
                self.platform[("chat", t)] = self.platform[("batch", t)] = [("tokens", per[t])]
        elif design != "D1_shared_fifo":
            raise ValueError(design)
        c = T3["call"]
        self.events, self.seq = [], 0
        self.fifo = deque()
        self.per_tenant = {t: deque() for t in TENANTS}
        self.rr = 0
        self.idle = list(range(T3["workers"]))
        self.chat = []
        self.batch_first_start, self.batch_last_end, self.batch_done = {}, {}, {}
        self.provider_429 = {"chat": 0, "batch": 0}
        self.platform_rejections = {"chat": 0, "batch": 0}
        self.duration = lambda out: c["base_s"] + out / c["output_tokens_per_s"]

    # ------------------------------------------------------------ events

    def push(self, t, kind, payload):
        self.seq += 1
        if self.ties == "push":  # the frozen rule: among simultaneous events, the first pushed goes first
            key = self.seq
        elif self.ties == "reverse":
            key = -self.seq
        else:
            key = (self.tie_rng.random(), self.seq)
        heapq.heappush(self.events, (t, key, kind, payload))

    def admit(self, kind, tenant, tokens, t):
        """Returns (admitted, retry_after, rejected_by)."""
        need = []
        for unit, b in self.platform.get((kind, tenant), []):
            need.append(("platform", b, tokens if unit == "tokens" else 1))
        for unit, b in self.provider:
            need.append(("provider", b, tokens if unit == "tokens" else 1))
        waits = [(b.deficit_time(amount, t), who) for who, b, amount in need]
        worst = max(waits, key=lambda w: w[0])
        if worst[0] > 0:
            by = "platform" if any(w > 0 and who == "platform" for w, who in waits) else "provider"
            if self.charge_rejected:  # a rejected attempt still uses a request where one is left
                # True: every request bucket on the path (addendum 1); "platform": the platform's own buckets only;
                # "provider": the provider's, only if the attempt passed the platform (addendum 3)
                platform_rejected = by == "platform"
                path = []
                if self.charge_rejected in (True, "platform"):
                    path += self.platform.get((kind, tenant), [])
                if self.charge_rejected is True or (self.charge_rejected == "provider" and not platform_rejected):
                    path += self.provider
                for unit, b in path:
                    if unit == "requests" and b.level >= 1:  # levels were refilled to t just above
                        b.level -= 1
            ra = max(worst[0], 1e-3)
            if self.retry_ceil_s:
                ra = math.ceil(ra / self.retry_ceil_s) * self.retry_ceil_s
            if self.jitter_rng is not None and kind == "batch":
                ra *= 1 + self.jitter_rng.random()
            return False, ra, by
        for _, b, amount in need:
            b.level -= amount
        return True, 0.0, None

    def next_item(self):
        if self.queue_policy == "fifo":
            return self.fifo.popleft() if self.fifo else None
        for i in range(len(TENANTS)):
            t = TENANTS[(self.rr + i) % len(TENANTS)]
            if self.per_tenant[t]:
                self.rr = (self.rr + i + 1) % len(TENANTS)
                return self.per_tenant[t].popleft()
        return None

    def run(self):
        ch = T3["chat"]
        t = ch["from_s"]
        i = 0
        while t < T3["duration_s"]:
            self.chat.append({"arrival": t, "rejections": 0, "start": None})
            self.push(t, "chat", i)
            i += 1
            t = round(t + ch["every_s"], 6)
        for b in T3["batches"]:
            self.push(b["at_s"], "enqueue", b)
        while self.events:
            t, _, kind, payload = heapq.heappop(self.events)
            if kind == "chat":
                self.on_chat(t, payload)
            elif kind == "enqueue":
                for n in range(payload["items"]):
                    item = {
                        "tenant": payload["tenant"],
                        "n": n,
                        "tokens": payload["input"] + payload["max_output"],
                        "out": payload["max_output"],
                    }
                    (self.fifo if self.queue_policy == "fifo" else self.per_tenant[payload["tenant"]]).append(item)
                while self.idle:
                    w = self.idle.pop(0)
                    self.push(t, "worker_free", w)
            elif kind == "worker_free":
                item = self.next_item()
                if item is None:
                    self.idle.append(payload)
                else:
                    self.try_item(t, payload, item)
            elif kind == "worker_retry":
                w, item = payload
                self.try_item(t, w, item)
        return self.metrics()

    def on_chat(self, t, i):
        ch, rec = T3["chat"], self.chat[i]
        ok, ra, by = self.admit("chat", ch["tenant"], self.chat_tokens, t)
        if ok:
            rec["start"] = t
            return
        rec["rejections"] += 1
        if by == "provider":
            self.provider_429["chat"] += 1
        else:
            self.platform_rejections["chat"] += 1
        deadline = rec["arrival"] + ch["deadline_s"]
        if t >= deadline - 1e-9:
            return  # failed: it never started within the deadline
        self.push(min(t + ra, deadline), "chat", i)

    def try_item(self, t, w, item):
        ok, ra, by = self.admit("batch", item["tenant"], item["tokens"], t)
        if not ok:
            if by == "provider":
                self.provider_429["batch"] += 1
            else:
                self.platform_rejections["batch"] += 1
            self.push(t + ra, "worker_retry", (w, item))
            return
        tenant = item["tenant"]
        self.batch_first_start.setdefault(tenant, t)
        end = t + self.duration(item["out"])
        self.batch_last_end[tenant] = max(self.batch_last_end.get(tenant, 0.0), end)
        self.batch_done[tenant] = self.batch_done.get(tenant, 0) + 1
        self.push(end, "worker_free", w)

    # ------------------------------------------------------------ metrics

    def metrics(self):
        def window(a, b):
            rows = [r for r in self.chat if a <= r["arrival"] < b]
            waits = sorted((r["start"] - r["arrival"]) for r in rows if r["start"] is not None)

            def pct(p):
                if not waits:
                    return None
                return round(waits[min(len(waits) - 1, int(p * len(waits)))], 3)

            return {
                "turns": len(rows),
                "turns_with_rejection": sum(1 for r in rows if r["rejections"] > 0),
                "failed": sum(1 for r in rows if r["start"] is None),
                "p50_wait_s": pct(0.50),
                "p95_wait_s": pct(0.95),
            }

        w = T3["windows"]
        at = {b["tenant"]: b["at_s"] for b in T3["batches"]}
        return {
            "chat": {
                "globex_only": window(*w["globex_only"]),
                "both": window(*w["both"]),
                "overall": window(0, T3["duration_s"]),
            },
            "provider_429": dict(self.provider_429),
            "platform_rejections": dict(self.platform_rejections),
            "batches": {
                t: {
                    "items_done": self.batch_done.get(t, 0),
                    "first_item_wait_s": round(self.batch_first_start[t] - at[t], 3)
                    if t in self.batch_first_start
                    else None,
                    "finished_at_s": round(self.batch_last_end[t], 3) if t in self.batch_last_end else None,
                }
                for t in TENANTS
            },
        }


def run_all(remove_lane_reservation=False, **options):
    return {d: Sim(d, remove_lane_reservation and d == "D4_lanes_fifo", **options).run() for d in T3["designs"]}
