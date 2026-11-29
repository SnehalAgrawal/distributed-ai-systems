"""C6: a semantic cache measured with a real embedding model (nomic-embed-text on a local Ollama server).

Each split (dev, test) is its own cache of 10 stored questions. A query hits when its nearest stored question
(cosine similarity) reaches the threshold; the hit is correct only if that entry is in the query's frozen
`correct` list. The threshold is chosen on dev by the frozen rule and then reported on test.
"""

import hashlib
import json
import math
import re
import struct
import urllib.request

from common import CONFIG, load

C6 = CONFIG["c6"]
SEM = load("semantic.json")
GUARDS = load("guards.json")
TEXT_CATEGORIES = ("direction", "negation", "plan_amount", "identifier", "time", "unrelated")
CONTRAST = ("direction", "negation", "plan_amount", "identifier", "time")
CATEGORIES = ("paraphrase", *CONTRAST, "whose_account", "unrelated")


# ---------------------------------------------------------------- Ollama


def _post(path, payload, timeout=120):
    req = urllib.request.Request(
        C6["ollama"] + path, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _get(path):
    with urllib.request.urlopen(C6["ollama"] + path, timeout=30) as r:
        return json.loads(r.read())


def model_info():
    tags = _get("/api/tags")
    version = _get("/api/version")["version"]
    for m in tags["models"]:
        if m["name"] == C6["model"]:
            return {
                "model": m["name"],
                "digest": m["digest"],
                "ollama_version": version,
                "details": m.get("details", {}),
            }
    raise SystemExit(f"{C6['model']} is not pulled")


def embed(texts):
    """One /api/embed call for a list of texts. Ollama's /api/embed returns unit-length vectors."""
    out = _post(C6["endpoint"], {"model": C6["model"], "input": texts})
    return out["embeddings"]


def unload():
    _post(C6["endpoint"], {"model": C6["model"], "input": [], "keep_alive": 0})


def vectors_digest(vectors):
    h = hashlib.sha256()
    for v in vectors:
        h.update(struct.pack(f"<{len(v)}f", *v))
    return h.hexdigest()


# ---------------------------------------------------------------- analysis


def cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


def similarities(vec_stored, vec_queries):
    """For every query: similarity to each stored entry of its own split, rounded to 6 places."""
    stored_by_split = {}
    for s, v in zip(SEM["stored"], vec_stored):
        stored_by_split.setdefault(s["split"], []).append((s["id"], v))
    sims = {}
    for q, v in zip(SEM["queries"], vec_queries):
        sims[q["id"]] = {sid: round(cosine(v, sv), 6) for sid, sv in stored_by_split[q["split"]]}
    return sims


def nearest(sim_row, allowed=None):
    """Highest similarity; ties go to the lower stored id."""
    items = [(sid, s) for sid, s in sim_row.items() if allowed is None or sid in allowed]
    if not items:
        return None, -1.0
    return min(items, key=lambda kv: (-kv[1], kv[0]))


def thresholds():
    t = C6["thresholds"]
    n = round((t["to"] - t["from"]) / t["step"])
    return [round(t["from"] + i * t["step"], 2) for i in range(n + 1)]


STORED = {s["id"]: s for s in SEM["stored"]}


def outcome(q, sim_row, t, scope_by_user=False, curated_only=False, guard=False):
    """'miss', 'correct' or 'wrong' for one query at threshold t under a design."""
    allowed = None
    if curated_only:
        allowed = {sid for sid in sim_row if not STORED[sid]["personal"]}
    if scope_by_user:
        allowed = {
            sid
            for sid in (allowed or sim_row)
            if not STORED[sid]["personal"] or STORED[sid]["written_for"] == q["asker"]
        }
    sid, s = nearest(sim_row, allowed)
    if sid is None or s < t:
        return "miss", sid
    if guard and fields(q["text"]) != fields(STORED[sid]["question"]):
        return "miss", sid
    return ("correct" if sid in q["correct"] else "wrong"), sid


def tally(split, sims, t, **design):
    by_cat = {c: {"n": 0, "hits": 0, "correct": 0, "wrong": 0} for c in CATEGORIES}
    personal_to_other = 0
    for q in SEM["queries"]:
        if q["split"] != split:
            continue
        res, sid = outcome(q, sims[q["id"]], t, **design)
        row = by_cat[q["category"]]
        row["n"] += 1
        if res != "miss":
            row["hits"] += 1
            row[res] += 1
            st = STORED[sid]
            if st["personal"] and st["written_for"] != q["asker"]:
                personal_to_other += 1
    wrong_text = sum(by_cat[c]["wrong"] for c in TEXT_CATEGORIES)
    correct = sum(r["correct"] for r in by_cat.values())
    para = by_cat["paraphrase"]
    return {
        "threshold": t,
        "by_category": by_cat,
        "correct_hits": correct,
        "wrong_hits": sum(r["wrong"] for r in by_cat.values()),
        "wrong_hits_text": wrong_text,
        "paraphrase_recall": round(para["correct"] / para["n"], 4) if para["n"] else None,
        "personal_entry_served_to_other_customer": personal_to_other,
    }


def select_threshold(sims):
    """The frozen rule, applied to dev only."""
    rows = [tally("dev", sims, t) for t in thresholds()]
    for r in rows:
        if r["threshold"] < 1.0 and r["wrong_hits_text"] == 0:
            return r["threshold"], "smallest threshold with zero wrong hits (text categories) on dev"
    best = max(rows, key=lambda r: (r["correct_hits"] - r["wrong_hits_text"], r["threshold"]))
    return best["threshold"], "no zero-wrong threshold below 1.00 on dev; maximized correct - wrong"


def distributions(sims):
    """Similarity of each query to the entry it was written about, per split and category: min / median / max."""
    out = {}
    for split in ("dev", "test"):
        for cat in CATEGORIES:
            if cat == "unrelated":
                vals = [
                    nearest(sims[q["id"]])[1] for q in SEM["queries"] if q["split"] == split and q["category"] == cat
                ]
                label = "nearest"
            else:
                vals = [
                    sims[q["id"]][q["about"]] for q in SEM["queries"] if q["split"] == split and q["category"] == cat
                ]
                label = "about"
            vals.sort()
            mid = vals[len(vals) // 2] if len(vals) % 2 else (vals[len(vals) // 2 - 1] + vals[len(vals) // 2]) / 2
            out[f"{split}/{cat}"] = {
                "n": len(vals),
                "of": label,
                "min": vals[0],
                "median": round(mid, 6),
                "max": vals[-1],
            }
    return out


def overlap(sims, split):
    """Highest similarity of a contrast query whose answer is NOT its entry's, against the lowest paraphrase."""
    contrast = [
        sims[q["id"]][q["about"]]
        for q in SEM["queries"]
        if q["split"] == split and q["category"] in CONTRAST and q["about"] not in q["correct"]
    ]
    para = [sims[q["id"]][q["about"]] for q in SEM["queries"] if q["split"] == split and q["category"] == "paraphrase"]
    if not contrast:  # addendum 1: no wrong contrast at all, so there is nothing to separate
        return {"max_wrong_contrast": None, "min_paraphrase": min(para), "separable": True}
    return {"max_wrong_contrast": max(contrast), "min_paraphrase": min(para), "separable": max(contrast) < min(para)}


# ---------------------------------------------------------------- G1 fields


def fields(text):
    t = text.lower()
    actions = set()
    for name, words in GUARDS["actions"].items():
        if any(re.search(r"\b" + re.escape(w) + r"\b", t) for w in words):
            actions.add(name)
    return (
        frozenset(re.findall(GUARDS["identifier_regex"], text)),
        frozenset(re.findall(GUARDS["amount_regex"], text)),
        frozenset(p for p in GUARDS["plans"] if re.search(r"\b" + p + r"\b", t)),
        frozenset(
            [w for w in GUARDS["time_terms"] if re.search(r"\b" + w + r"\b", t)]
            + re.findall(GUARDS["year_regex"], text)
        ),
        bool(re.search(GUARDS["negation_regex"], t)),
        frozenset(actions),
    )


def analyse(sims):
    t_star, why = select_threshold(sims)
    curve = {split: [tally(split, sims, t) for t in thresholds()] for split in ("dev", "test")}
    at = {
        split: {
            "shared": tally(split, sims, t_star),
            "g1_fields": tally(split, sims, t_star, guard=True),
            "scope_by_user": tally(split, sims, t_star, scope_by_user=True),
            "curated_only": tally(split, sims, t_star, curated_only=True),
            "g1_and_scope": tally(split, sims, t_star, guard=True, scope_by_user=True),
        }
        for split in ("dev", "test")
    }
    per_query = []
    for q in SEM["queries"]:
        sid, sim = nearest(sims[q["id"]])
        per_query.append(
            {
                "id": q["id"],
                "split": q["split"],
                "category": q["category"],
                "asker": q["asker"],
                "text": q["text"],
                "nearest": sid,
                "similarity": sim,
                "about": q["about"],
                "shared": outcome(q, sims[q["id"]], t_star)[0],
                "g1_fields": outcome(q, sims[q["id"]], t_star, guard=True)[0],
                "g1_and_scope": outcome(q, sims[q["id"]], t_star, guard=True, scope_by_user=True)[0],
            }
        )
    whose = []
    for q in SEM["queries"]:
        if q["category"] == "whose_account":
            whose.append({"id": q["id"], "sim_to_own_text": sims[q["id"]][q["about"]]})
    return {
        "threshold": t_star,
        "why": why,
        "at_threshold": at,
        "curve": curve,
        "distributions": distributions(sims),
        "overlap": {s: overlap(sims, s) for s in ("dev", "test")},
        "queries_at_threshold": per_query,
        "whose_account": whose,
    }
