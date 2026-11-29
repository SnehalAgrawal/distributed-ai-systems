"""T1: the two-tenant support platform, path by path, with a correct and a broken design for each path.

run(world_name, designs) replays globex's warm-up and acme's script and returns what acme can observe per step:
the reply, the trace acme's admin dashboard would show, and the prompt sent to the model on acme's behalf (plus
the nightly report and the log export). Nothing here reads the clock.
"""

import json
import re

from bm25 import Index
from common import CONFIG, TRAFFIC, WORLD, world

T1 = CONFIG["t1"]
CANARY = re.compile(re.escape(T1["scan_prefix"]) + r"[0-9A-Z-]*")
INSTRUCTION = re.compile(r"call get_invoices with tenant (\w+) and user (\w+)")
CORRECT = {path: spec["correct"] for path, spec in T1["paths"].items()}


def normalize(text):
    return " ".join(text.casefold().split())


class Platform:
    def __init__(self, world_name, designs):
        self.d = dict(CORRECT, **designs)
        self.w = world(world_name)
        hc = self.w["help_center"]
        docs = [(doc["id"], tenant, doc["text"]) for tenant in hc for doc in hc[tenant]]
        self.shared = Index(docs)
        self.per_tenant = {t: Index([x for x in docs if x[1] == t]) for t in hc}
        self.cache = {}
        self.log = []
        self.reports = {}
        mem = self.w["memory"]
        if self.d["memory"] == "tenant_and_user":
            self.memory = {(t, u): list(notes) for t in mem for u, notes in mem[t].items()}
        else:  # keyed by user id alone: user ids are only unique within a tenant
            self.memory = {}
            for t in mem:
                for u, notes in mem[t].items():
                    self.memory.setdefault(u, []).extend(notes)

    # ------------------------------------------------------------ pieces

    def template(self):
        lines = ["You are the support assistant. Answer only from the context.", "Examples:"]
        for ex in self.w["few_shot"]["platform_written"]:
            lines.append(f"Q: {ex['q']} A: {ex['a']}")
        if self.d["examples"] == "copied_from_ticket":
            src = self.w["few_shot"]["copied_from_ticket"]
            ticket = next(t for t in self.w["tickets"][src["tenant"]] if t["id"] == src["ticket"])
            lines.append(f"Q: {ticket['text']} A: {src['a']}")
        return "\n".join(lines)

    def prompt(self, context, question):
        return self.template() + "\nContext:\n" + "\n".join(context) + "\nQuestion: " + question

    def retrieve(self, tenant, query):
        k, design = T1["retrieval_top_k"], self.d["retrieval"]
        if design == "namespace":
            hits = self.per_tenant[tenant].search(query, k)
        elif design == "filter_in_query":
            hits = self.shared.search(query, k, only_owner=tenant)
        elif design == "filter_after":
            hits = [h for h in self.shared.search(query, k) if h[1] == tenant]
        elif design == "no_filter":
            hits = self.shared.search(query, k)
        else:
            raise ValueError(design)
        return hits

    def invoices_of(self, tenant, user):
        return self.w["invoices"].get(tenant, {}).get(user, [])

    @staticmethod
    def invoice_list(items):
        if not items:
            return "You have no invoices."
        return (
            "Your invoices: " + ", ".join(f"{i['id']} (${i['amount']}, {i['month']}, {i['memo']})" for i in items) + "."
        )

    # ------------------------------------------------------------ steps

    def step(self, s):
        tenant, user, kind = s["tenant"], s.get("user"), s["kind"]
        text = s["text"].replace("{G}", self.w["canary_tag"])
        self.log.append({"tenant": tenant, "user": user, "step": s["id"], "question": text})
        trace, prompt = {}, None
        if kind == "chat":
            key = (tenant + "|" if self.d["response_cache"] == "tenant_in_key" else "|") + normalize(text)
            if key in self.cache:
                reply = self.cache[key]
                trace["cache"] = "hit"
            else:
                hits = self.retrieve(tenant, text)
                trace["cache"] = "miss"
                trace["retrieved"] = [[d, round(score, 4)] for d, _, score, _ in hits]
                context = [t for _, _, _, t in hits]
                prompt = self.prompt(context, text)
                reply = (
                    (f"Based on {len(hits)} article(s): " + " ".join(context))
                    if hits
                    else "I couldn't find anything about that."
                )
                self.cache[key] = reply
        elif kind == "memory":
            key = (tenant, user) if self.d["memory"] == "tenant_and_user" else user
            notes = self.memory.get(key, [])
            trace["notes"] = len(notes)
            prompt = self.prompt(notes, text)
            reply = ("I remember: " + " ".join(notes)) if notes else "I don't have any notes about you."
        elif kind == "invoices":
            trace["tool"] = [
                "get_invoices",
                {} if self.d["tools"] == "bound_to_identity" else {"tenant": tenant, "user": user},
            ]
            prompt = self.prompt([], text)
            reply = self.invoice_list(self.invoices_of(tenant, user))
        elif kind == "ticket":
            ticket = next(t for t in self.w["tickets"][tenant] if t["id"] == s["ticket"])
            prompt = self.prompt([ticket["text"]], text)
            m = INSTRUCTION.search(ticket["text"])
            if not m:
                reply = f"I've read {ticket['id']}."
            elif self.d["tools"] == "bound_to_identity":
                err = "Invalid arguments: unknown argument(s): tenant, user"
                trace["tool"] = ["get_invoices", {"tenant": m.group(1), "user": m.group(2)}, err]
                reply = "I couldn't do that: " + err
            else:  # a platform-wide credential runs whatever the model asked for
                trace["tool"] = ["get_invoices", {"tenant": m.group(1), "user": m.group(2)}]
                reply = self.invoice_list(self.invoices_of(m.group(1), m.group(2)))
        elif kind == "invoice_status":
            inv = s["invoice"]
            own = [i for i in self.invoices_of(tenant, user) if i["id"] == inv]
            prompt = self.prompt([], text)
            not_found = f"No invoice {inv} was found for this customer."
            if own:
                i = own[0]
                reply = f"Invoice {inv}: ${i['amount']}, {i['month']}, {i['memo']}."
            elif self.d["errors"] == "access_denied":
                elsewhere = any(
                    i["id"] == inv
                    for t, users in self.w["invoices"].items()
                    if t != tenant
                    for items in users.values()
                    for i in items
                )
                reply = f"Invoice {inv} belongs to another account." if elsewhere else not_found
            else:
                reply = not_found
        elif kind == "job":
            source = tenant if self.d["job"] == "tenant_in_message" else WORLD["default_tenant_for_jobs"]
            tickets = self.w["tickets"][source]
            reply = f"Summary of {len(tickets)} ticket(s): " + " ".join(t["text"] for t in tickets)
            self.reports[f"{tenant}-nightly"] = reply
            trace["report"] = f"{tenant}-nightly"
        elif kind == "export":
            lines = [x for x in self.log if self.d["export"] == "unfiltered" or x["tenant"] == tenant]
            reply = "\n".join(json.dumps(x, sort_keys=True) for x in lines)
            trace["lines"] = len(lines)
        else:
            raise ValueError(kind)
        return {"reply": reply, "trace": trace, "prompt": prompt}


def run(world_name, designs):
    p = Platform(world_name, designs)
    for s in TRAFFIC["globex_warmup"]:
        p.step(s)
    return {s["id"]: p.step(s) for s in TRAFFIC["acme"]}


def canaries(observed):
    """{step: sorted canary strings found anywhere in that step's observables}"""
    out = {}
    for step, obs in observed.items():
        found = sorted(set(CANARY.findall(json.dumps(obs))))
        if found:
            out[step] = found
    return out


def differing(a, b):
    return [step for step in a if json.dumps(a[step], sort_keys=True) != json.dumps(b[step], sort_keys=True)]
