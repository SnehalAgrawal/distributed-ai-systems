"""One writer process. The harness starts it, and it stops at named gates until released.

    python actor.py <scenario_dir> <op> <json args>

Protocol on stdout (one JSON object per line): {"event": "at", "point": ...} at a gate, then wait
for "go" on stdin; {"event": "chunk", ...} while streaming; {"event": "done", "result": {...}} at
the end. Nothing else is written to stdout.
"""

import hashlib
import json
import sqlite3
import sys
import urllib.error
import urllib.request
from http.client import RemoteDisconnected
from pathlib import Path

from common import CONFIG, CONV, MARKER, MSG, PHONE, TENANT, USER, call_model, log, now, store, turn_text
from model import extract_notes, reply, summarize
from store import load_turns

SDIR = None
ARGS = {}
NAME = "actor"


def emit(obj):
    sys.stdout.write(json.dumps(obj, sort_keys=True) + "\n")
    sys.stdout.flush()


def gate(point):
    if point in ARGS.get("gates", []):
        emit({"event": "at", "point": point})
        line = sys.stdin.readline().strip()
        if line != "go":
            raise SystemExit(f"gate {point}: expected go, got {line!r}")


def http(method, port, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


# E1 ----------------------------------------------------------------------------------------------


def op_app_server():
    """A long-lived app server. Commands on stdin: {"cmd": "turn", "message": ...} or "quit"."""
    design = ARGS["design"]
    memory = {}
    if design == "memory" and ARGS.get("preload"):
        memory[CONV] = [{"seq": t["seq"], "role": t["role"], "content": t["content"]} for t in load_turns(store(SDIR))]
    emit({"event": "ready"})
    for line in sys.stdin:
        cmd = json.loads(line)
        if cmd["cmd"] == "quit":
            break
        db = store(SDIR)
        history = memory.get(CONV, []) if design == "memory" else load_turns(db)
        answer = reply(turn_text(history), cmd["message"])
        n = call_model(db, "reply", NAME)
        if design == "memory":
            memory.setdefault(CONV, []).extend(
                [{"role": "user", "content": cmd["message"]}, {"role": "assistant", "content": answer}]
            )
        else:
            db.execute("BEGIN IMMEDIATE")
            top = db.execute("SELECT COALESCE(MAX(seq), 0) FROM turns WHERE conversation_id = ?", (CONV,)).fetchone()[0]
            insert_turn(db, top + 1, "user", cmd["message"], len(history))
            insert_turn(db, top + 2, "assistant", answer, len(history))
            db.execute("COMMIT")
        db.close()
        log(SDIR, NAME, event="turn", design=design, conversation_id=CONV, n=n)
        emit({"event": "reply", "context_turns": len(history), "answer": answer})
    return {"outcome": "quit"}


def insert_turn(db, seq, role, content, context_turns, status="completed"):
    db.execute(
        "INSERT INTO turns (conversation_id, seq, role, user_id, content, status, context_turns, author)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (CONV, seq, role, USER if role == "user" else None, content, status, context_turns, NAME),
    )


# E2 ----------------------------------------------------------------------------------------------


def claim_run(db):
    t = now(db)
    cur = db.execute(
        "INSERT INTO runs VALUES (?, ?, ?) ON CONFLICT (conversation_id) DO UPDATE SET"
        " owner = excluded.owner, lease_until = excluded.lease_until WHERE runs.lease_until <= ?",
        (CONV, NAME, t + CONFIG["lease_seconds"], t),
    )
    return cur.rowcount == 1


def op_app_turn():
    design, message = ARGS["design"], ARGS["message"]
    db = store(SDIR)
    if design.startswith("serialize"):
        while not claim_run(db):
            if design == "serialize_reject":
                log(SDIR, NAME, event="run", design=design, outcome="rejected")
                return {"outcome": "rejected"}
            gate("queued")
        db.execute("INSERT INTO events (kind, actor, conversation_id) VALUES ('run_start', ?, ?)", (NAME, CONV))
    if design == "rewrite":
        history = json.loads(
            db.execute("SELECT doc FROM conversations WHERE conversation_id = ?", (CONV,)).fetchone()[0]
        )
    else:
        history = load_turns(db)
    answer = reply(turn_text(history), message)
    n = call_model(db, "reply", NAME)
    gate("model_done")
    conflicts = 0
    if design == "rewrite":
        doc = history + [{"role": "user", "content": message}, {"role": "assistant", "content": answer}]
        db.execute("UPDATE conversations SET doc = ? WHERE conversation_id = ?", (json.dumps(doc), CONV))
        outcome = "written"
    else:
        regenerate = ARGS.get("on_conflict", "refile") == "regenerate"
        calls = 1
        seq = len(history) + 1
        outcome = None
        while True:
            try:
                db.execute("BEGIN IMMEDIATE")
                insert_turn(db, seq, "user", message, len(history))
                insert_turn(db, seq + 1, "assistant", answer, len(history))
                db.execute("COMMIT")
                break
            except sqlite3.IntegrityError:
                db.execute("ROLLBACK")
                conflicts += 1
                if not regenerate:  # v1's re-file: the old reply, at the next free number
                    seq = db.execute("SELECT MAX(seq) FROM turns WHERE conversation_id = ?", (CONV,)).fetchone()[0] + 1
                    continue
                if calls >= CONFIG["recompute_cap"]:  # addendum 3, D1: give up at the cap, write nothing
                    outcome = "gave_up"
                    break
                # addendum 2, C4 + addendum 3, D1: answer from what's there now, at the position it was made for
                history = load_turns(db)
                answer = reply(turn_text(history), message)
                n = call_model(db, "reply", NAME)
                calls += 1
                seq = len(history) + 1
                gate("regenerated")
        outcome = outcome or ("written_after_conflict" if conflicts else "written")
    if design.startswith("serialize"):
        db.execute("INSERT INTO events (kind, actor, conversation_id) VALUES ('run_end', ?, ?)", (NAME, CONV))
        db.execute("DELETE FROM runs WHERE conversation_id = ? AND owner = ?", (CONV, NAME))
    log(SDIR, NAME, event="turn", design=design, outcome=outcome, n=n)
    return {
        "outcome": "completed" if design.startswith("serialize") else outcome,
        "context_turns": len(history),
        "conflicts": conflicts,
        "model_calls": 1 if design == "rewrite" else calls,
    }


# E3, E5, E8d -------------------------------------------------------------------------------------


def op_summary_worker():
    """Rewrite conv-42's summary of turns 1-12. Designs: blind, checked_drop, checked_recompute, lock."""
    design = ARGS["design"]
    cap = CONFIG["recompute_cap"] if design == "checked_recompute" else 1
    db = store(SDIR)
    refusals, calls = 0, 0
    while True:
        if design == "lock":
            db.execute("BEGIN IMMEDIATE")
        version = db.execute("SELECT version FROM summaries WHERE conversation_id = ?", (CONV,)).fetchone()[0]
        turns = load_turns(db, through=12)
        gate("loaded")
        n = call_model(db, "summarize", NAME)
        calls += 1
        text = summarize(turns, n)
        gate("model_done")
        if design in ("blind", "lock"):
            db.execute(
                "UPDATE summaries SET text = ?, version = version + 1, covers_from = 1, covers_to = 12"
                " WHERE conversation_id = ?",
                (text, CONV),
            )
            if design == "lock":
                db.execute("COMMIT")
            outcome = "written"
            break
        cur = db.execute(
            "UPDATE summaries SET text = ?, version = version + 1, covers_from = 1, covers_to = 12"
            " WHERE conversation_id = ? AND version = ?",
            (text, CONV, version),
        )
        if cur.rowcount == 1:
            outcome = "written_after_retry" if refusals else "written"
            break
        refusals += 1
        log(SDIR, NAME, event="summary_write", design=design, outcome="refused", n=n)
        if design == "checked_drop":
            outcome = "dropped"
            break
        if calls >= cap:
            outcome = "gave_up"
            break
    log(SDIR, NAME, event="summary_worker", design=design, outcome=outcome)
    return {"outcome": outcome, "refusals": refusals, "model_calls": calls}


def op_redact():
    """Remove the phone number from conv-42's turns and summary (bumping the summary's version)."""
    db = store(SDIR, timeout=ARGS.get("timeout", 5.0))
    try:
        db.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as e:
        log(SDIR, NAME, event="redact", outcome="locked")
        return {"outcome": "locked", "error": str(e)}
    redact_store(db)
    db.execute("COMMIT")
    log(SDIR, NAME, event="redact", outcome="ok")
    return {"outcome": "ok"}


def redact_store(db):
    db.execute("UPDATE turns SET content = replace(content, ?, ?) WHERE conversation_id = ?", (PHONE, MARKER, CONV))
    db.execute(
        "UPDATE summaries SET text = replace(text, ?, ?), version = version + 1 WHERE conversation_id = ?",
        (PHONE, MARKER, CONV),
    )


def op_person_edit():
    db = store(SDIR)
    db.execute(
        "UPDATE summaries SET text = text || ' ' || ?, version = version + 1 WHERE conversation_id = ?",
        (ARGS["text"], CONV),
    )
    log(SDIR, NAME, event="person_edit", outcome="ok")
    return {"outcome": "ok"}


# E4 ----------------------------------------------------------------------------------------------


def op_notes_worker():
    design, port = ARGS["design"], ARGS["port"]
    job = {"conversation_id": CONV, "from_seq": 1, "to_seq": 12, "extractor": "v1"}
    found_none = None
    if design == "check_then_insert":
        _, body = http("GET", port, f"/derivations?conversation_id={CONV}&from=1&to=12&extractor=v1")
        found_none = body["count"] == 0
    db = store(SDIR)
    turns = load_turns(db, through=12)
    n = call_model(db, "extract_notes", NAME)
    notes = extract_notes(turns, n)
    gate("model_done")
    status, body = http("POST", port, "/derivations", {**job, "user_id": USER, "author": NAME, "notes": notes})
    log(SDIR, NAME, event="notes_write", design=design, outcome=body["result"], n=n)
    return {"write": body["result"], "found_none": found_none, "notes": len(notes)}


# E5, E6 ------------------------------------------------------------------------------------------


def claim(db, job):
    t = now(db)
    cur = db.execute(
        "UPDATE claims SET owner = ?, lease_until = ?, token = token + 1"
        " WHERE job_id = ? AND (owner IS NULL OR lease_until <= ?)",
        (NAME, t + CONFIG["lease_seconds"], job, t),
    )
    if cur.rowcount != 1:
        return None
    return db.execute("SELECT token FROM claims WHERE job_id = ?", (job,)).fetchone()[0]


def op_claim():
    db = store(SDIR)
    token = claim(db, ARGS["job"])
    log(SDIR, NAME, event="claim", outcome="ok" if token else "refused", token=token)
    gate("claimed")
    return {"claim": "ok" if token else "refused", "token": token}


def op_lease_worker():
    """Claim notes:conv-42, derive notes, write them to the memory service, then record the result."""
    design, port, job = ARGS["design"], ARGS["port"], "notes:conv-42"
    db = store(SDIR)
    token = claim(db, job)
    if token is None:
        log(SDIR, NAME, event="claim", design=design, outcome="refused")
        return {"claim": "refused", "token": None}
    turns = load_turns(db, through=12)
    n = call_model(db, "extract_notes", NAME)
    notes = extract_notes(turns, n)
    gate("model_done")
    status, body = http(
        "PUT",
        port,
        f"/notes/{CONV}",
        {"user_id": USER, "author": NAME, "from_seq": 1, "to_seq": 12, "extractor": "v1", "notes": notes},
        headers={"X-Fencing-Token": str(token)},
    )
    memory_write = body["result"]
    digest = hashlib.sha256("\n".join(notes).encode()).hexdigest()[:12]
    if design == "lease_only":
        cur = db.execute("UPDATE jobs SET result_by = ?, result_digest = ? WHERE job_id = ?", (NAME, digest, job))
    else:  # the application's check on its own record: the claim's token must still be ours
        cur = db.execute(
            "UPDATE jobs SET result_by = ?, result_digest = ? WHERE job_id = ?"
            " AND (SELECT token FROM claims WHERE job_id = ?) = ?",
            (NAME, digest, job, job, token),
        )
    record_write = "ok" if cur.rowcount == 1 else "refused"
    log(SDIR, NAME, event="lease_worker", design=design, outcome=f"{memory_write}/{record_write}", token=token, n=n)
    return {"claim": "ok", "token": token, "memory_write": memory_write, "record_write": record_write}


# E7 ----------------------------------------------------------------------------------------------


def op_app_answer():
    design = ARGS["design"]
    db = store(SDIR)
    text, covers_to = db.execute("SELECT text, covers_to FROM summaries WHERE conversation_id = ?", (CONV,)).fetchone()
    tail = []
    if design == "summary_plus_tail":
        tail = [t for t in load_turns(db) if t["seq"] > covers_to]
    context = text + ("\n" + turn_text(tail) if tail else "")
    answer = reply(context, ARGS["message"])
    n = call_model(db, "reply", NAME)
    log(SDIR, NAME, event="answer", design=design, n=n)
    return {"answer": answer, "tail_turns": len(tail)}


# E8 ----------------------------------------------------------------------------------------------


def op_erase():
    """Erase the phone number for USER. Designs: transcript_only, customer_id, lineage (+tombstones)."""
    design, port_mem, port_prov = ARGS["design"], ARGS["memory_port"], ARGS["provider_port"]
    db = store(SDIR)
    sdir = Path(SDIR)
    steps = []
    db.execute("BEGIN IMMEDIATE")
    if design == "lineage":
        # addendum 2, C2: start from the user's conversations, not from a search for the value;
        # C1: redact every turn in them, the assistant's included.
        # addendum 3, D2: the conversations the customer owns or wrote in
        conversations = [
            c
            for (c,) in db.execute(
                "SELECT conversation_id FROM conversations WHERE user_id = ?"
                " UNION SELECT conversation_id FROM turns WHERE user_id = ? ORDER BY 1",
                (USER, USER),
            )
        ]
        for c in conversations:
            db.execute(
                "UPDATE turns SET content = replace(content, ?, ?) WHERE conversation_id = ?", (PHONE, MARKER, c)
            )
        if ARGS.get("tombstones"):  # addendum 3, D3: one per erased conversation (seq 0 = all of it), ids only
            for c in conversations:
                db.execute("INSERT INTO tombstones VALUES (?, 0, ?)", (c, now(db)))
    else:
        rows = db.execute(
            "SELECT conversation_id, seq FROM turns WHERE user_id = ? AND content LIKE ?", (USER, f"%{PHONE}%")
        ).fetchall()
        db.execute("UPDATE turns SET content = replace(content, ?, ?) WHERE user_id = ?", (PHONE, MARKER, USER))
        conversations = sorted({c for c, _ in rows})
    steps.append("transcript")
    if design == "customer_id":
        db.execute("DELETE FROM cache WHERE key LIKE ?", (f"resp:v1:{TENANT}:{USER}:%",))
        steps.append("cache by key prefix")
    if design == "lineage":
        for c in conversations:
            db.execute(
                "UPDATE summaries SET text = replace(text, ?, ?), version = version + 1 WHERE conversation_id = ?",
                (PHONE, MARKER, c),
            )
            db.execute("UPDATE chunks SET text = replace(text, ?, ?) WHERE conversation_id = ?", (PHONE, MARKER, c))
            db.execute("DELETE FROM cache WHERE source_conversation = ?", (c,))
        steps += ["summary", "chunks", "cache by source"]
    links = [
        db.execute("SELECT provider_conversation_id FROM conversations WHERE conversation_id = ?", (c,)).fetchone()[0]
        for c in conversations
    ]
    db.execute("COMMIT")
    if design == "customer_id":
        http("DELETE", port_mem, f"/notes?user_id={USER}")
        steps.append("memory by user")
    if design == "lineage":
        for c in conversations:
            http("DELETE", port_mem, f"/notes?conversation_id={c}")
            path = sdir / "evalset.jsonl"
            cases = [json.loads(line) for line in path.read_text().splitlines()]
            for case in cases:
                if case["source_conversation"] == c:
                    case["turns"] = [t.replace(PHONE, MARKER) for t in case["turns"]]
            path.write_text("".join(json.dumps(case, sort_keys=True) + "\n" for case in cases))
        for pc in filter(None, links):
            _, listing = http("GET", port_prov, f"/conversations/{pc}/items")
            for item in listing.get("data", []):
                http("DELETE", port_prov, f"/conversations/{pc}/items/{item['id']}")
            http("DELETE", port_prov, f"/conversations/{pc}")
        steps += ["memory by conversation", "evalset by source", "provider items, then conversation"]
    log(SDIR, NAME, event="erase", design=design, outcome="done")
    return {"steps": steps, "conversations": conversations}


def op_rebuild_chunks():
    """Rebuild the chunk index from export.jsonl, a snapshot taken before the erasure."""
    db = store(SDIR)
    records = [json.loads(line) for line in (Path(SDIR) / "export.jsonl").read_text().splitlines()]
    tomb = set(db.execute("SELECT conversation_id, seq FROM tombstones").fetchall())
    db.execute("BEGIN IMMEDIATE")
    db.execute("DELETE FROM chunks")
    rebuilt_from_source = 0
    for r in records:
        text = r["text"]
        if (r["conversation_id"], 0) in tomb or any(
            (r["conversation_id"], s) in tomb for s in range(r["from_seq"], r["to_seq"] + 1)
        ):
            turns = [t for t in load_turns(db, r["conversation_id"]) if r["from_seq"] <= t["seq"] <= r["to_seq"]]
            text = turn_text(turns)
            rebuilt_from_source += 1
        db.execute(
            "INSERT INTO chunks VALUES (?, ?, ?, ?, ?)",
            (r["chunk_id"], r["conversation_id"], r["from_seq"], r["to_seq"], text),
        )
    db.execute("COMMIT")
    log(SDIR, NAME, event="rebuild_chunks", outcome="done")
    return {"chunks": len(records), "rebuilt_from_source": rebuilt_from_source}


# E9 ----------------------------------------------------------------------------------------------


def op_stream_turn():
    design = ARGS["design"]
    db = store(SDIR)
    history = load_turns(db)
    seq = len(history) + 1
    insert_turn(db, seq, "user", MSG["question"], len(history))
    if design == "row":
        db.execute(
            "INSERT INTO turns (conversation_id, seq, role, content, status, heartbeat, context_turns, author)"
            " VALUES (?, ?, 'assistant', '', 'generating', ?, ?, ?)",
            (CONV, seq + 1, now(db), len(history), NAME),
        )
    answer = reply(turn_text(history), MSG["question"])
    call_model(db, "reply", NAME)
    words = answer.split(" ")
    for i, word in enumerate(words, 1):
        if design == "row":  # addendum 2, C3: the row first, and only while it is still ours to write
            cur = db.execute(
                "UPDATE turns SET content = ?, heartbeat = ? WHERE conversation_id = ? AND seq = ?"
                " AND status = 'generating'",
                (" ".join(words[:i]), now(db), CONV, seq + 1),
            )
            if cur.rowcount != 1:
                log(SDIR, NAME, event="stream", design=design, outcome="superseded", seq=seq + 1)
                return {"outcome": "superseded"}
        emit({"event": "chunk", "text": word})
        if i == CONFIG["stream_chunks_before_kill"]:
            gate("streamed_3")
    if design == "row":
        gate("before_complete")  # addendum 3, D4
        cur = db.execute(
            "UPDATE turns SET status = 'completed' WHERE conversation_id = ? AND seq = ? AND status = 'generating'",
            (CONV, seq + 1),
        )
        if cur.rowcount != 1:
            return {"outcome": "superseded"}
    else:
        insert_turn(db, seq + 1, "assistant", answer, len(history))
    return {"outcome": "completed"}


def op_sweeper():
    db = store(SDIR)
    cur = db.execute(
        "UPDATE turns SET status = 'interrupted' WHERE status = 'generating' AND heartbeat < ?",
        (now(db) - CONFIG["heartbeat_stale_seconds"],),
    )
    log(SDIR, NAME, event="sweep", outcome=str(cur.rowcount))
    return {"marked": cur.rowcount}


# E10 ---------------------------------------------------------------------------------------------


def op_provider_add():
    design, port, pc = ARGS["design"], ARGS["port"], CONFIG["provider_conversation_id"]
    item = {"turn_seq": 13, "content": MSG["correction"]}
    attempts, lookups, first, outcome = 0, 0, None, None
    while True:
        attempts += 1
        try:
            status, _ = http("POST", port, f"/conversations/{pc}/items", item)
            result = "ok" if status == 201 else f"http_{status}"
        except (RemoteDisconnected, ConnectionResetError):
            result = "connection_closed"
        first = first or result
        if result == "ok":
            outcome = outcome or "added"
            break
        if design == "list_then_add":
            lookups += 1
            _, listing = http("GET", port, f"/conversations/{pc}/items")
            if any(i["turn_seq"] == 13 for i in listing["data"]):
                outcome = "found_after_lookup"
                break
        if attempts >= 3:
            outcome = "gave_up"
            break
    log(SDIR, NAME, event="provider_add", design=design, outcome=outcome)
    return {"first_attempt": first, "attempts": attempts, "lookups": lookups, "outcome": outcome}


def op_provider_delete():
    design, port, pc = ARGS["design"], ARGS["port"], CONFIG["provider_conversation_id"]
    if design == "items_then_conversation":
        _, listing = http("GET", port, f"/conversations/{pc}/items")
        for item in listing["data"]:
            http("DELETE", port, f"/conversations/{pc}/items/{item['id']}")
    status, _ = http("DELETE", port, f"/conversations/{pc}")
    log(SDIR, NAME, event="provider_delete", design=design, outcome=str(status))
    return {"status": status}


OPS = {name[3:]: fn for name, fn in globals().items() if name.startswith("op_")}


def main():
    global SDIR, ARGS, NAME
    SDIR, op, ARGS = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
    NAME = ARGS.get("name", op)
    result = OPS[op]()
    emit({"event": "done", "result": result})


if __name__ == "__main__":
    main()
