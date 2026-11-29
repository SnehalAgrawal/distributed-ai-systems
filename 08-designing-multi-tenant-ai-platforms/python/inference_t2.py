"""T2: what acme can learn about globex's documents without ever seeing one: result counts and scores."""

from bm25 import Index
from common import CONFIG, world

T2 = CONFIG["t2"]


def sweep():
    acme = [(d["id"], "acme", d["text"]) for d in world("W1")["help_center"]["acme"]]
    out = {}
    for design in T2["designs"]:
        rows = []
        for n in T2["counts"]:
            globex = [(f"g-doc-{i + 1}", "globex", text) for i, text in enumerate(T2["globex_docs"][:n])]
            k, q = T2["top_k"], T2["query"]
            if design == "namespace":
                hits = Index(acme).search(q, k)
            elif design == "filter_in_query":
                hits = Index(acme + globex).search(q, k, only_owner="acme")
            elif design == "filter_after":
                hits = [h for h in Index(acme + globex).search(q, k) if h[1] == "acme"]
            else:
                raise ValueError(design)
            rows.append({"globex_docs": n, "acme_sees": [[d, round(s, 4)] for d, _, s, _ in hits]})
        out[design] = rows
    return out
