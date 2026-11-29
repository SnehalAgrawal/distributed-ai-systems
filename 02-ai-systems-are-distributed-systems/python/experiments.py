"""E1-E10 and the negative control N1, as PROTOCOL.md describes them.

Each experiment starts the four services fresh (Cluster), drives them over HTTP like a client, stops them with
SIGTERM, and then reads what the services themselves recorded: their logs, their databases, their replies. It
returns plain observations; report.py decides what passes.
"""

import os
import threading
import time
from pathlib import Path

from services import Cluster
from shared.config import load_config, load_data
from shared.log import read_logs

CONFIG = load_config()
Q = CONFIG["questions"]
EXP = CONFIG["experiments"]


# --- helpers ---------------------------------------------------------------------------------------------------
def logs_of(cluster):
    return read_logs(os.path.join(cluster.run_dir, "logs"))


def served(logs, service, op):
    return [r for r in logs if r["service"] == service and r["event"] == "served" and r.get("op") == op]


def services_with(logs, request_id):
    return sorted({r["service"] for r in logs if r.get("request_id") == request_id})


def app_calls(logs, request_id, dependency, op):
    return [
        r
        for r in logs
        if r["service"] == "app"
        and r["event"] == "dependency.call"
        and r.get("request_id") == request_id
        and r["dependency"] == dependency
        and r["op"] == op
    ]


def p0(cluster):
    """Every SIGTERM stop exited 0 (drained), and no log file holds the text of any configured question.
    Also counts tracebacks in the services' stderr: an exception a service survived (validity, not a prediction)."""
    texts = list(Q.values())
    leaked = []
    for path in Path(cluster.run_dir, "logs").glob("*"):
        content = path.read_text(encoding="utf-8", errors="replace")
        leaked += [f"{path.name}: {q[:30]}" for q in texts if q in content]
    tracebacks = sum(
        path.read_text(errors="replace").count("Traceback") for path in Path(cluster.run_dir, "logs").glob("*.stderr")
    )
    return {
        "exits": cluster.exits,
        "all_exit_0": all(code == 0 for _, code in cluster.exits),
        "question_text_in_logs": leaked,
        "stderr_tracebacks": tracebacks,
    }


def wait_until(predicate, timeout_s, interval=0.05):
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(interval)
    return False


def model_idle(c):
    s = c.stats("model")
    return s is not None and s["in_use"] == 0 and s["waiting"] == 0


def timed(fn):
    t0 = time.monotonic()
    result = fn()
    return result, round(time.monotonic() - t0, 4)


def ask(c, question, timeout=10.0, **kw):
    return timed(lambda: c.request("app", "POST", "/ask", {"question": question}, timeout=timeout, **kw))


def ask_summary(result, seconds):
    body = result.body or {}
    return {
        "status": result.status,
        "category": result.category,
        "client_s": seconds,
        "state": body.get("state"),
        "request_id": body.get("request_id"),
        "reason": body.get("reason"),
        "answer": body.get("answer"),
        "cited": body.get("cited"),
        "sources": [s["article_id"] for s in body.get("sources", [])],
        "source_titles": [s["title"] for s in body.get("sources", [])],
        "dependencies": body.get("dependencies"),
    }


def run_dir(base, name):
    return os.path.join(base, name)


# --- E1 --------------------------------------------------------------------------------------------------------
def e1(base):
    with Cluster(run_dir(base, "E1"), CONFIG) as c:
        a = ask_summary(*ask(c, Q["refund_time"]))
        r, seconds = timed(lambda: c.request("app", "POST", "/cases/CASE-311/refund", {"policy": "safe"}))
        refunds = c.request("payments", "GET", "/refunds").body["refunds"]
    logs = logs_of(c)
    rb = r.body or {}
    calls = [x for x in logs if x["event"] == "dependency.call"]
    return {
        "ask": {
            **a,
            "services": services_with(logs, a["request_id"]),
            "has_answer_text": "5 to 10 business days" in (a["answer"] or ""),
        },
        "refund": {
            "status": r.status,
            "client_s": seconds,
            "state": rb.get("state"),
            "charge": (rb.get("decision") or {}).get("charge_id"),
            "request_id": rb.get("request_id"),
            "services": services_with(logs, rb.get("request_id")),
            "payments_holds": len(refunds),
        },
        "model_client_gone": sum(1 for x in logs if x["service"] == "model" and x.get("client_gone")),
        "max_attempt": max(x["attempt"] for x in calls),
        "dependency_calls": len(calls),
        "trace_ask": [x for x in logs if x.get("request_id") == a["request_id"]],
        "p0": p0(c),
    }


# --- E2, E3 ----------------------------------------------------------------------------------------------------
def e2(base):
    with Cluster(run_dir(base, "E2"), CONFIG) as c:
        c.stop("model")
        a = ask_summary(*ask(c, Q["refund_time"]))
    logs = logs_of(c)
    return {
        "ask": a,
        "model_calls": [x.get("error_category") or "ok" for x in app_calls(logs, a["request_id"], "model", "generate")],
        "retrieval_calls": [
            x.get("error_category") or "ok" for x in app_calls(logs, a["request_id"], "retrieval", "search")
        ],
        "p0": p0(c),
    }


def e3(base):
    with Cluster(run_dir(base, "E3"), CONFIG) as c:
        c.stop("retrieval")
        a = ask_summary(*ask(c, Q["refund_time"]))
        r = c.request("app", "POST", "/cases/CASE-311/refund", {"policy": "safe"})
        refunds = c.request("payments", "GET", "/refunds").body["refunds"]
    logs = logs_of(c)
    return {
        "ask": a,
        "retrieval_calls": [
            x.get("error_category") or "ok" for x in app_calls(logs, a["request_id"], "retrieval", "search")
        ],
        "model_generate_served": len(served(logs, "model", "generate")),
        "refund_state": (r.body or {}).get("state"),
        "payments_holds": len(refunds),
        "p0": p0(c),
    }


# --- E4, E5, E6 ------------------------------------------------------------------------------------------------
def e4(base):
    cfg = EXP["E4"]
    with Cluster(run_dir(base, "E4"), CONFIG) as c:
        c.fault("model", cfg["model_fault"])
        a = ask_summary(*ask(c, Q["refund_time"]))
        drained = wait_until(lambda: model_idle(c), cfg["wait_for_model_s"])
    logs = logs_of(c)
    rid = a["request_id"]
    completed = [
        x for x in logs if x["service"] == "app" and x["event"] == "request.completed" and x.get("request_id") == rid
    ][0]
    gens = sorted(served(logs, "model", "generate"), key=lambda x: x["attempt"])
    calls = app_calls(logs, rid, "model", "generate")
    return {
        "ask": a,
        "model_calls": [x.get("error_category") or "ok" for x in calls],
        "model_timeouts_s": [x["timeout_s"] for x in calls],
        "skipped_by_deadline": [
            x["attempt"] for x in logs if x["event"] == "dependency.skipped" and x.get("request_id") == rid
        ],
        "model_drained": drained,
        "generations": [
            {
                "attempt": g["attempt"],
                "client_gone": g.get("client_gone"),
                "queue_wait_ms": g.get("queue_wait_ms"),
                "work_ms": g.get("work_ms"),
                "after_reply_s": round(g["t"] - completed["t"], 3),
            }
            for g in gens
        ],
        "p0": p0(c),
    }


def e5(base):
    with Cluster(run_dir(base, "E5"), CONFIG) as c:
        c.fault("model", EXP["E5"]["model_fault"])
        a = ask_summary(*ask(c, Q["refund_time"]))
    logs = logs_of(c)
    rid = a["request_id"]
    return {
        "ask": a,
        "model_calls": [x.get("error_category") or "ok" for x in app_calls(logs, rid, "model", "generate")],
        "backoffs_ms": [x["backoff_ms"] for x in logs if x["event"] == "retry.backoff" and x.get("request_id") == rid],
        "p0": p0(c),
    }


def e6(base):
    with Cluster(run_dir(base, "E6"), CONFIG) as c:
        c.fault("model", EXP["E6"]["model_fault"])
        a = ask_summary(*ask(c, Q["refund_time"]))
    logs = logs_of(c)
    rid = a["request_id"]
    return {
        "ask": a,
        "model_calls": [x.get("error_category") or "ok" for x in app_calls(logs, rid, "model", "generate")],
        "model_generate_served": len(served(logs, "model", "generate")),
        "model_statuses": [x["status"] for x in served(logs, "model", "generate")],
        "p0": p0(c),
    }


# --- E7 --------------------------------------------------------------------------------------------------------
def e7(base):
    cfg = EXP["E7"]
    q = Q["refund_time"]
    out = {}
    with Cluster(run_dir(base, "E7a"), CONFIG) as c:
        c.fault("model", cfg["model_fault"])
        first, s1 = ask(c, q, timeout=cfg["client_timeout_s"], request_id="e7a-send-1")
        second, s2 = ask(c, q, request_id="e7a-send-2")
        wait_until(
            lambda: (c.request("app", "GET", "/requests/e7a-send-1").body or {}).get("state") not in (None, "received"),
            5.0,
        )
        stored = [c.request("app", "GET", f"/requests/e7a-send-{i}").body for i in (1, 2)]
        stats = c.stats("app")
    logs = logs_of(c)
    out["E7a"] = {
        "sends": [
            {"category": first.category, "status": first.status, "client_s": s1},
            {"category": second.category, "status": second.status, "client_s": s2},
        ],
        "requests_held": stats["requests"],
        "states": [s["state"] for s in stored],
        "answers_differ": stored[0]["response"]["answer"] != stored[1]["response"]["answer"],
        "answers": [s["response"]["answer"] for s in stored],
        "model_generate_served": len(served(logs, "model", "generate")),
        "p0": p0(c),
    }

    with Cluster(run_dir(base, "E7b"), CONFIG) as c:
        c.fault("model", cfg["model_fault"])
        key = "client-7f3a:ask-1"
        sends = []
        r, s = ask(c, q, timeout=cfg["client_timeout_s"], request_id="e7b-send-1", headers={"Idempotency-Key": key})
        sends.append({"category": r.category, "status": r.status, "client_s": s})
        final = None
        for n in range(2, cfg["max_sends"] + 1):
            r, s = ask(c, q, request_id=f"e7b-send-{n}", headers={"Idempotency-Key": key})
            sends.append(
                {"category": r.category, "status": r.status, "client_s": s, "error": (r.body or {}).get("error")}
            )
            if r.status == 409:
                time.sleep(cfg["wait_on_409_s"])
                continue
            final = r
            break
        stats_b = c.stats("app")
        generated_b = c.stats("model")["served"]["generate"]
        other, _ = ask(c, Q["price"], request_id="e7c-send-1", headers={"Idempotency-Key": key})
        generated_c = c.stats("model")["served"]["generate"]
    out["E7b"] = {
        "sends": sends,
        "final_status": final.status if final else None,
        "final_replayed": (final.headers.get("idempotent-replayed") if final else None),
        "final_request_id": (final.body or {}).get("request_id") if final else None,
        "final_state": (final.body or {}).get("state") if final else None,
        "requests_held": stats_b["requests"],
        "model_generate_served": generated_b,
    }
    out["E7c"] = {
        "status": other.status,
        "error": (other.body or {}).get("error"),
        "model_generate_served_after": generated_c,
        "new_model_calls": generated_c - generated_b,
        "p0": p0(c),
    }
    return out


# --- E8 and N1 -------------------------------------------------------------------------------------------------
def e8_row(base, row):
    with Cluster(run_dir(base, row["id"]), CONFIG) as c:
        c.settings("payments", {"enforce_refundable": row["enforce_refundable"]})
        if "decision_script" in row:
            c.settings("model", {"decision_script": row["decision_script"]})
        if "fault" in row:
            c.fault("payments", row["fault"])
        if row.get("payments_stopped"):
            c.stop("payments")
        r, seconds = timed(lambda: c.request("app", "POST", "/cases/CASE-311/refund", {"policy": row["policy"]}))
        body = r.body or {}
        reconcile = None
        if row.get("reconcile"):
            time.sleep(EXP["E8"]["reconcile_after_s"])
            rc = c.request("app", "POST", "/cases/CASE-311/reconcile")
            reconcile = {"status": rc.status, "state": (rc.body or {}).get("state")}
        if row.get("payments_stopped"):
            c.start("payments")
        wait_until(lambda: (c.stats("payments") or {}).get("in_flight", 99) <= 1, 6.0)  # 1 = this stats request
        refunds = c.request("payments", "GET", "/refunds").body["refunds"]
        case = c.request("app", "GET", "/cases/CASE-311").body
    logs = logs_of(c)
    pay = served(logs, "payments", "refund")
    return {
        "policy": row["policy"],
        "client_s": seconds,
        "status": r.status,
        "state": body.get("state"),
        "message": body.get("message"),
        "resolved_by": body.get("resolved_by"),
        "attempts": [
            {
                "outcome": a["outcome"],
                "category": a["error_category"],
                "status": a["status"],
                "key": a["idempotency_key"],
                "replayed": a["replayed"],
                "error": a["error"],
                "charge": a["charge_id"],
            }
            for a in body.get("attempts", [])
        ],
        "lookups": [x.get("found") for x in logs if x["event"] == "refund.lookup"],
        "reconcile": reconcile,
        "case_state_end": case["state"],
        "decisions": len(case["decisions"]),
        "payments_holds": len(refunds),
        "refund_charges": [x["charge_id"] for x in refunds],
        "payments_served": [
            {
                "status": x["status"],
                "replayed": x.get("replayed"),
                "client_gone": x.get("client_gone"),
                "committed": x.get("committed"),
            }
            for x in pay
        ],
        "p0": p0(c),
    }


def e8(base):
    return {row["id"]: e8_row(base, row) for row in EXP["E8"]["rows"]}


# --- E9 --------------------------------------------------------------------------------------------------------
def e9(base):
    out = {}
    for n in EXP["E9"]["concurrency"]:
        with Cluster(run_dir(base, f"E9-n{n}"), CONFIG) as c:
            results = [None] * n
            barrier = threading.Barrier(n)

            def client(i, c=c, results=results, barrier=barrier):
                barrier.wait()
                results[i] = ask(c, Q["refund_time"])

            threads = [threading.Thread(target=client, args=(i,)) for i in range(n)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            drained = wait_until(lambda c=c: model_idle(c), EXP["E9"]["settle_s"])
        logs = logs_of(c)
        gens = served(logs, "model", "generate")
        searches = served(logs, "retrieval", "search")
        states = [(r.body or {}).get("state") for r, _ in results]
        out[f"n{n}"] = {
            "n": n,
            "states": states,
            "answered": states.count("answered"),
            "degraded": states.count("degraded"),
            "client_s": sorted(s for _, s in results),
            "model_generate_served": len(gens),
            "max_queue_wait_ms": max(g.get("queue_wait_ms", 0) for g in gens),
            "client_gone": sum(1 for g in gens if g.get("client_gone")),
            "max_search_ms": max(x["duration_ms"] for x in searches),
            # A6: the call as the app saw it, not retrieval's own handling time
            "max_search_call_ms": max(
                x["duration_ms"]
                for x in logs
                if x["service"] == "app" and x["event"] == "dependency.call" and x.get("dependency") == "retrieval"
            ),
            "model_drained": drained,
            "p0": p0(c),
        }
    return out


# --- E10 -------------------------------------------------------------------------------------------------------
def e10(base):
    edits = load_data("helpcenter.json")["edits"]
    out = {}
    with Cluster(run_dir(base, "E10a"), CONFIG) as c:
        e = edits["E10a"]
        c.request("retrieval", "PUT", f"/articles/{e['id']}", {"body": e["body"]})
        before = ask_summary(*ask(c, Q["price"]))
        status_before = c.request("retrieval", "GET", "/index/status").body
        c.request("retrieval", "POST", "/reindex")
        after = ask_summary(*ask(c, Q["price"]))
        status_after = c.request("retrieval", "GET", "/index/status").body
    out["E10a"] = {
        "before": {"answer": before["answer"], "cited": before["cited"], "stale": status_before["stale"]},
        "after": {"answer": after["answer"], "cited": after["cited"], "stale": status_after["stale"]},
        "p0": p0(c),
    }
    for mode in ("arrival", "versioned"):
        with Cluster(run_dir(base, f"E10b-{mode}"), CONFIG) as c:
            e = edits["E10b"]
            c.request("retrieval", "PUT", f"/articles/{e['id']}", {"body": e["body"]})
            c.request("retrieval", "DELETE", f"/articles/{e['id']}")
            events = c.request("retrieval", "GET", f"/history?article_id={e['id']}").body["events"]
            applied = []
            for event in sorted(events[1:], key=lambda x: -x["version"]):  # v3 (delete) arrives before v2 (edit)
                r = c.request("retrieval", "POST", f"/index/apply?mode={mode}", event)
                applied.append({"version": event["version"], "op": event["op"], "applied": r.body["applied"]})
            a = ask_summary(*ask(c, Q["discount"]))
            status = c.request("retrieval", "GET", "/index/status").body
            held = c.request("retrieval", "GET", f"/index/entries/{e['id']}").body["held"]
        logs = logs_of(c)
        out[f"E10b-{mode}"] = {
            "applied": applied,
            "index_holds": held,
            "state": a["state"],
            "answer": a["answer"],
            "sources": a["sources"],
            "cited": a["cited"],
            "stale": status["stale"],
            "ignored_logged": sum(
                1 for x in served(logs, "retrieval", "index_apply") if x.get("outcome") == "ignored_stale_event"
            ),
            "p0": p0(c),
        }
    return out


# --- PROTOCOL-ADDENDUM-1: E11-E14 ----------------------------------------------------------------------------
def e11(base):
    """A3: a reply that arrives one byte every 0.04 s. The attempt's watchdog, not the socket timeout, ends it."""
    with Cluster(run_dir(base, "E11"), CONFIG) as c:
        c.fault("model", {"op": "generate", "mode": "drip", "seconds": 0.04, "times": None})
        a = ask_summary(*ask(c, Q["refund_time"]))
        wait_until(lambda: model_idle(c), 3.0)
    logs = logs_of(c)
    calls = app_calls(logs, a["request_id"], "model", "generate")
    return {
        "ask": a,
        "model_calls": [x.get("error_category") or "ok" for x in calls],
        "attempts": [{"timeout_s": x["timeout_s"], "duration_ms": x["duration_ms"]} for x in calls],
        "p0": p0(c),
    }


def e12(base):
    """A1: two safe refunds for one case at the same moment; the model is scripted PAY-5006 then PAY-5007."""
    trials = []
    for trial in range(3):
        with Cluster(run_dir(base, f"E12-t{trial + 1}"), CONFIG) as c:
            c.settings("model", {"decision_script": ["PAY-5006", "PAY-5007"]})
            replies = [None, None]
            barrier = threading.Barrier(2)

            def send(i, c=c, replies=replies, barrier=barrier, trial=trial):
                barrier.wait()
                replies[i] = c.request(
                    "app", "POST", "/cases/CASE-311/refund", {"policy": "safe"}, request_id=f"e12-{trial + 1}-{i + 1}"
                )

            threads = [threading.Thread(target=send, args=(i,)) for i in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            wait_until(lambda c=c: (c.stats("payments") or {}).get("in_flight", 99) <= 1, 6.0)
            case = c.request("app", "GET", "/cases/CASE-311").body
            refunds = c.request("payments", "GET", "/refunds").body["refunds"]
            decide_calls = c.stats("model")["served"]["decide"]
        logs = logs_of(c)
        trials.append(
            {
                "states": [(r.body or {}).get("state") for r in replies],
                "decisions_sent": [((r.body or {}).get("decision") or {}).get("charge_id") for r in replies],
                "recorded": [d["charge_id"] for d in case["decisions"]],
                "case_charge": case["decision_charge"],
                "case_state": case["state"],
                "refund_charges": [x["charge_id"] for x in refunds],
                "model_decide_served": decide_calls,
                "discarded_logged": sum(1 for x in logs if x["event"] == "decision.discarded"),
                "p0": p0(c),
            }
        )
    return {"trials": trials}


def e13(base):
    """A2: a request id used twice, with and without a key."""
    sends = [("r1", None), ("r1", None), ("r1", "K2"), ("r2", "K2"), ("r2", "K2")]
    out = []
    with Cluster(run_dir(base, "E13"), CONFIG) as c:
        for rid, key in sends:
            r, _ = ask(c, Q["refund_time"], request_id=rid, headers={"Idempotency-Key": key} if key else None)
            out.append(
                {
                    "request_id": rid,
                    "key": key,
                    "status": r.status,
                    "error": (r.body or {}).get("error"),
                    "state": (r.body or {}).get("state"),
                    "replayed": r.headers.get("idempotent-replayed"),
                    "reply_request_id": (r.body or {}).get("request_id"),
                }
            )
    logs = logs_of(c)
    return {
        "sends": out,
        "app_errors": sum(1 for x in logs if x["service"] == "app" and x["event"] == "error"),
        "p0": p0(c),
    }


def e14(base):
    """A4: a versioned delete, then a full rebuild, then the late edit."""
    a_id = "hc-holiday-discount"
    with Cluster(run_dir(base, "E14"), CONFIG) as c:
        c.request(
            "retrieval", "PUT", f"/articles/{a_id}", {"body": load_data("helpcenter.json")["edits"]["E10b"]["body"]}
        )
        c.request("retrieval", "DELETE", f"/articles/{a_id}")
        events = c.request("retrieval", "GET", f"/history?article_id={a_id}").body["events"]
        c.request("retrieval", "POST", "/index/apply?mode=versioned", events[2])
        c.request("retrieval", "POST", "/reindex")
        after_rebuild = c.request("retrieval", "GET", f"/index/entries/{a_id}").body["held"]
        late = c.request("retrieval", "POST", "/index/apply?mode=versioned", events[1]).body
        held = c.request("retrieval", "GET", f"/index/entries/{a_id}").body["held"]
        a = ask_summary(*ask(c, Q["discount"]))
    return {
        "after_rebuild": after_rebuild,
        "late_edit_applied": late["applied"],
        "index_holds": held,
        "sources": a["sources"],
        "state": a["state"],
        "p0": p0(c),
    }


# --- PROTOCOL-ADDENDUM-2: E15 ---------------------------------------------------------------------------------
def e15(base):
    """B1: the whole reply, status line and headers included, arrives one byte every 0.04 s."""
    with Cluster(run_dir(base, "E15"), CONFIG) as c:
        c.fault("model", {"op": "generate", "mode": "drip_all", "seconds": 0.04, "times": None})
        result, seconds = ask(c, Q["refund_time"])
        a = ask_summary(result, seconds)
        wait_until(lambda: model_idle(c), 3.0)
    logs = logs_of(c)
    calls = app_calls(logs, a["request_id"], "model", "generate")
    return {
        "status": result.status,
        "ask": a,
        "model_calls": [x.get("error_category") or "ok" for x in calls],
        "attempts": [{"timeout_s": x["timeout_s"], "duration_ms": x["duration_ms"]} for x in calls],
        "app_errors": sum(1 for x in logs if x["service"] == "app" and x["event"] == "error"),
        "p0": p0(c),
    }


ALL = {
    "E1": e1,
    "E2": e2,
    "E3": e3,
    "E4": e4,
    "E5": e5,
    "E6": e6,
    "E7": e7,
    "E8": e8,
    "E9": e9,
    "E10": e10,
    "E11": e11,
    "E12": e12,
    "E13": e13,
    "E14": e14,
    "E15": e15,
}
