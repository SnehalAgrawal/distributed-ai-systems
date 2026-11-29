"""E1-E10 (PROTOCOL.md). Each design runs in its own fresh directory under the run directory."""

import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path

import store
from common import CONFIG, CONV, FIXTURE, MSG, PHONE, TENANT, USER, advance, connect
from harness import Actor, Service, holders, query, raw_bytes_in, run
from model import extract_notes

MEM, PROV = CONFIG["ports"]["memory"], CONFIG["ports"]["provider"]


def call(port, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def model_calls(sdir):
    return query(Path(sdir) / "store.db", "SELECT COUNT(*) FROM model_calls")[0][0]


def turns(sdir):
    return query(
        Path(sdir) / "store.db",
        "SELECT seq, content, status FROM turns WHERE conversation_id = ? ORDER BY seq",
        (CONV,),
    )


def summary(sdir):
    text, version, covers_to = query(
        Path(sdir) / "store.db", "SELECT text, version, covers_to FROM summaries WHERE conversation_id = ?", (CONV,)
    )[0]
    return {"text": text, "version": version, "covers_to": covers_to}


# E1 ----------------------------------------------------------------------------------------------


def _ready(actor):
    msg = actor._next()
    assert msg == {"event": "ready"}, msg
    return actor


def _quit(actor):
    actor.p.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
    actor.p.stdin.flush()
    return actor.done()


def e1(base):
    out = {}
    for design in ("memory", "store"):
        sdir = base / design
        store.create(sdir)
        a = _ready(Actor(sdir, "app_server", "A", design=design, preload=True))
        b = _ready(Actor(sdir, "app_server", "B", design=design, preload=False))
        a.send({"cmd": "turn", "message": MSG["correction"]})
        rb = b.send({"cmd": "turn", "message": MSG["question"]})
        a.kill()
        a2 = _ready(Actor(sdir, "app_server", "A", design=design, preload=False))
        ra = a2.send({"cmd": "turn", "message": MSG["thanks"]})
        _quit(b)
        _quit(a2)
        out[design] = {
            "b_context_turns": rb["context_turns"],
            "b_answer": rb["answer"],
            "a_restart_context_turns": ra["context_turns"],
        }
    return out


# E2 ----------------------------------------------------------------------------------------------


def _e2_measure(sdir, design, rb, a_msg=MSG["tab_a"], b_msg=MSG["tab_b"]):
    if design.startswith("rewrite") or design == "control_sequential_rewrite":
        doc = json.loads(query(sdir / "store.db", "SELECT doc FROM conversations")[0][0])
        contents = [t["content"] for t in doc]
        seqs = list(range(1, len(doc) + 1))
    else:
        rows = turns(sdir)
        contents = [c for _, c, _ in rows]
        seqs = [s for s, _, _ in rows]
    starts = query(sdir / "store.db", "SELECT kind FROM events ORDER BY id")
    active = peak = 0
    for (kind,) in starts:
        active += 1 if kind == "run_start" else -1
        peak = max(peak, active)
    return {
        "turns_held": len(contents),
        "a_message_held": a_msg in contents,
        "b_message_held": b_msg in contents,
        "conflicts": rb.get("conflicts", 0),
        "model_calls": model_calls(sdir),
        "b_context_turns": rb.get("context_turns"),
        "b_outcome": rb["outcome"],
        "seqs_contiguous": seqs == list(range(1, len(seqs) + 1)),
        "max_concurrent_runs": peak if starts else None,  # addendum 3, D4: no run lease, no count
    }


def e2(base):
    out = {}
    for design in ("rewrite", "append"):
        sdir = base / design
        store.create(sdir, doc=True)
        a = Actor(sdir, "app_turn", "A", design=design, message=MSG["tab_a"], gates=["model_done"]).wait_at(
            "model_done"
        )
        b = Actor(sdir, "app_turn", "B", design=design, message=MSG["tab_b"], gates=["model_done"]).wait_at(
            "model_done"
        )
        ra = a.go().done()
        rb = b.go().done()
        out[design] = _e2_measure(sdir, design, {**rb, "conflicts": ra["conflicts"] + rb["conflicts"]})

    sdir = base / "serialize_reject"
    store.create(sdir)
    a = Actor(sdir, "app_turn", "A", design="serialize_reject", message=MSG["tab_a"], gates=["model_done"]).wait_at(
        "model_done"
    )
    rb = run(sdir, "app_turn", "B", design="serialize_reject", message=MSG["tab_b"])
    a.go().done()
    out["serialize_reject"] = _e2_measure(sdir, "serialize_reject", rb)

    sdir = base / "serialize_enqueue"
    store.create(sdir)
    a = Actor(sdir, "app_turn", "A", design="serialize_enqueue", message=MSG["tab_a"], gates=["model_done"]).wait_at(
        "model_done"
    )
    b = Actor(sdir, "app_turn", "B", design="serialize_enqueue", message=MSG["tab_b"], gates=["queued"]).wait_at(
        "queued"
    )
    a.go().done()
    rb = b.go().done()
    out["serialize_enqueue"] = _e2_measure(sdir, "serialize_enqueue", rb)

    sdir = base / "control_sequential_rewrite"
    store.create(sdir, doc=True)
    run(sdir, "app_turn", "A", design="rewrite", message=MSG["tab_a"])
    rb = run(sdir, "app_turn", "B", design="rewrite", message=MSG["tab_b"])
    out["control_sequential_rewrite"] = _e2_measure(sdir, "control_sequential_rewrite", rb)

    # Addendum 2: the reply B re-files after a conflict (F7), and a run lease that expires (F2).
    for design, on_conflict in (("stale_reply_refile", "refile"), ("stale_reply_regenerate", "regenerate")):
        sdir = base / design
        store.create(sdir)
        a = Actor(sdir, "app_turn", "A", design="append", message=MSG["correction"], gates=["model_done"])
        a.wait_at("model_done")
        b = Actor(
            sdir,
            "app_turn",
            "B",
            design="append",
            message=MSG["question"],
            on_conflict=on_conflict,
            gates=["model_done"],
        ).wait_at("model_done")
        ra = a.go().done()
        rb = b.go().done()
        row = _e2_measure(
            sdir,
            "append",
            {**rb, "conflicts": ra["conflicts"] + rb["conflicts"]},
            a_msg=MSG["correction"],
            b_msg=MSG["question"],
        )
        row["b_reply"] = query(
            sdir / "store.db", "SELECT content FROM turns WHERE author = 'B' AND role = 'assistant'"
        )[0][0]
        out[design] = row

    sdir = base / "serialize_reject_expired"
    store.create(sdir)
    a = Actor(sdir, "app_turn", "A", design="serialize_reject", message=MSG["tab_a"], gates=["model_done"]).wait_at(
        "model_done"
    )
    advance(sdir, 31)
    rb = run(sdir, "app_turn", "B", design="serialize_reject", message=MSG["tab_b"])
    ra = a.go().done()
    out["serialize_reject_expired"] = _e2_measure(
        sdir, "serialize_reject_expired", {**rb, "conflicts": ra["conflicts"] + rb["conflicts"]}
    )

    # Addendum 3 (R2-1): a write lands while B regenerates; and B keeps losing until its cap.
    sdir = base / "stale_reply_regenerate_twice"
    store.create(sdir)
    b = Actor(
        sdir,
        "app_turn",
        "B",
        design="append",
        message=MSG["question"],
        on_conflict="regenerate",
        gates=["model_done", "regenerated"],
    ).wait_at("model_done")
    r0 = run(sdir, "app_turn", "A0", design="append", message=MSG["tab_a"])
    b.go().wait_at("regenerated")
    r1 = run(sdir, "app_turn", "A1", design="append", message=MSG["correction"])
    b.go().wait_at("regenerated")
    rb = b.go().done()
    row = _e2_measure(
        sdir,
        "append",
        {**rb, "conflicts": r0["conflicts"] + r1["conflicts"] + rb["conflicts"]},
        a_msg=MSG["correction"],
        b_msg=MSG["question"],
    )
    row["b_reply"] = query(sdir / "store.db", "SELECT content FROM turns WHERE author = 'B' AND role = 'assistant'")[0][
        0
    ]
    out["stale_reply_regenerate_twice"] = row

    sdir = base / "regenerate_cap"
    store.create(sdir)
    b = Actor(
        sdir,
        "app_turn",
        "B",
        design="append",
        message=MSG["question"],
        on_conflict="regenerate",
        gates=["model_done", "regenerated"],
    ).wait_at("model_done")
    for i in range(1, CONFIG["recompute_cap"] + 1):
        run(sdir, "app_turn", f"A{i}", design="append", message=MSG["tab_a"])
        if i < CONFIG["recompute_cap"]:
            b.go().wait_at("regenerated")
    rb = b.go().done()
    row = _e2_measure(sdir, "append", rb, a_msg=MSG["tab_a"], b_msg=MSG["question"])
    row["b_model_calls"] = rb["model_calls"]
    out["regenerate_cap"] = row
    return out


# E3 ----------------------------------------------------------------------------------------------


def _e3_measure(sdir, rw):
    s = summary(sdir)
    return {
        "worker_outcome": rw["outcome"],
        "summary_has_phone": PHONE in s["text"],
        "final_version": s["version"],
        "model_calls": model_calls(sdir),
        "refusals": rw["refusals"],
        "covers_to": s["covers_to"],
    }


def e3(base):
    out = {}
    for design in ("blind", "checked_drop", "checked_recompute"):
        sdir = base / design
        store.create(sdir)
        w = Actor(sdir, "summary_worker", "W", design=design, gates=["model_done"]).wait_at("model_done")
        run(sdir, "redact", "R")
        w.go()
        if design == "checked_recompute":  # the retry reaches the gate again; nobody interferes this time
            w.wait_at("model_done").go()
        out[design] = _e3_measure(sdir, w.done())

    sdir = base / "busy_cap"
    store.create(sdir)
    w = Actor(sdir, "summary_worker", "W", design="checked_recompute", gates=["model_done"])
    for i in range(CONFIG["recompute_cap"]):
        w.wait_at("model_done")
        run(sdir, "person_edit", f"P{i + 1}", text=FIXTURE["person_edits"][i])
        w.go()
    out["busy_cap"] = _e3_measure(sdir, w.done())

    sdir = base / "control"
    store.create(sdir)
    out["control"] = _e3_measure(sdir, run(sdir, "summary_worker", "W", design="checked_drop"))
    return out


# E4 ----------------------------------------------------------------------------------------------


def e4(base):
    out = {}
    for design in ("none", "check_then_insert", "unique", "control_single"):
        sdir = base / design
        store.create(sdir)
        svc = Service("memory_service.py", sdir, MEM, *(["--unique"] if design == "unique" else []))
        try:
            worker_design = "none" if design == "control_single" else design
            workers = 1 if design == "control_single" else 2
            actors = [
                Actor(sdir, "notes_worker", f"W{i + 1}", design=worker_design, port=MEM, gates=["model_done"]).wait_at(
                    "model_done"
                )
                for i in range(workers)
            ]
            results = [a.go().done() for a in actors]
        finally:
            svc.stop()
        mdb = sdir / "memory.db"
        row = {
            "deliveries": workers,
            "executions": len(results),
            "model_calls": model_calls(sdir),
            "sets_held": query(mdb, "SELECT COUNT(*) FROM derivations")[0][0],
            "notes_held": query(mdb, "SELECT COUNT(*) FROM notes")[0][0],
        }
        if workers == 2:
            row["second_write"] = results[1]["write"]
        if design == "check_then_insert":
            row["checks_found_none"] = sum(1 for r in results if r["found_none"])
        out[design] = row
    return out


# E5 ----------------------------------------------------------------------------------------------


def e5(base):
    out = {}
    sdir = base / "lock_held"
    store.create(sdir)
    w = Actor(sdir, "summary_worker", "W", design="lock", gates=["model_done"]).wait_at("model_done")
    r1 = run(sdir, "redact", "R1", timeout=0)
    rw = w.go().done()
    r2 = run(sdir, "redact", "R2", timeout=0)
    out["lock_held"] = {
        "r_first": r1["outcome"],
        "r_retry": r2["outcome"],
        "w_write": "ok" if rw["outcome"] == "written" else "refused",
        "final_has_phone": PHONE in summary(sdir)["text"],
    }

    sdir = base / "conditional"
    store.create(sdir)
    w = Actor(sdir, "summary_worker", "W", design="checked_drop", gates=["model_done"]).wait_at("model_done")
    r1 = run(sdir, "redact", "R1", timeout=0)
    rw = w.go().done()
    out["conditional"] = {
        "r_first": r1["outcome"],
        "w_write": "ok" if rw["outcome"] == "written" else "refused",
        "final_has_phone": PHONE in summary(sdir)["text"],
    }

    sdir = base / "lock_killed"
    store.create(sdir)
    w = Actor(sdir, "summary_worker", "W", design="lock", gates=["model_done"]).wait_at("model_done")
    w.kill()
    r1 = run(sdir, "redact", "R1", timeout=0)
    out["lock_killed"] = {
        "r_first": r1["outcome"],
        "final_has_phone": PHONE in summary(sdir)["text"],
        "final_version": summary(sdir)["version"],
    }

    sdir = base / "lease_killed"
    store.create(sdir)
    job = "summary:" + CONV
    w = Actor(sdir, "claim", "W", job=job, gates=["claimed"]).wait_at("claimed")
    w.kill()
    c0 = run(sdir, "claim", "R0", job=job)
    advance(sdir, 29)
    c29 = run(sdir, "claim", "R29", job=job)
    advance(sdir, 1)
    c30 = run(sdir, "claim", "R30", job=job)
    out["lease_killed"] = {
        "claim_at_0": c0["claim"],
        "claim_at_29": c29["claim"],
        "claim_at_30": c30["claim"],
        "new_token": c30["token"],
    }
    return out


# E6 ----------------------------------------------------------------------------------------------


def _e6_measure(sdir, ra, rb, extra=None):
    mdb, sdb = sdir / "memory.db", sdir / "store.db"
    authors = sorted({a for (a,) in query(mdb, "SELECT author FROM notes WHERE conversation_id = ?", (CONV,))})
    record_by = query(sdb, "SELECT result_by FROM jobs WHERE job_id = ?", ("notes:" + CONV,))[0][0]
    memory_by = authors[0] if len(authors) == 1 else (authors or None)
    row = {
        "b_claim": rb["claim"],
        "b_token": rb["token"],
        "a_memory_write": ra["memory_write"],
        "a_record_write": ra["record_write"],
        "memory_by": memory_by,
        "record_by": record_by,
        "memory_notes": query(mdb, "SELECT COUNT(*) FROM notes")[0][0],
        "disagree": memory_by != record_by,
    }
    return {**row, **(extra or {})}


def e6(base):
    out = {}
    for design in ("lease_only", "own_check", "fenced"):
        sdir = base / design
        store.create(sdir)
        svc = Service("memory_service.py", sdir, MEM, *(["--fencing"] if design == "fenced" else []))
        try:
            a = Actor(sdir, "lease_worker", "A", design=design, port=MEM, gates=["model_done"]).wait_at("model_done")
            advance(sdir, 31)
            rb = run(sdir, "lease_worker", "B", design=design, port=MEM)
            ra = a.go().done()
        finally:
            svc.stop()
        out[design] = _e6_measure(sdir, ra, rb)

    sdir = base / "fenced_early"
    store.create(sdir)
    svc = Service("memory_service.py", sdir, MEM, "--fencing")
    try:
        a = Actor(sdir, "lease_worker", "A", design="fenced", port=MEM, gates=["model_done"]).wait_at("model_done")
        advance(sdir, 31)
        b = Actor(sdir, "lease_worker", "B", design="fenced", port=MEM, gates=["model_done"]).wait_at("model_done")
        ra = a.go().done()
        _, seen = call(MEM, "GET", f"/notes/{CONV}")
        rb = b.go().done()
    finally:
        svc.stop()
    out["fenced_early"] = _e6_measure(sdir, ra, rb, {"a_notes_seen_before_b": seen["authors"] == ["A"]})

    sdir = base / "control_in_lease"
    store.create(sdir)
    svc = Service("memory_service.py", sdir, MEM, "--fencing")
    try:
        a = Actor(sdir, "lease_worker", "A", design="fenced", port=MEM, gates=["model_done"]).wait_at("model_done")
        rb = run(sdir, "lease_worker", "B", design="fenced", port=MEM)
        ra = a.go().done()
    finally:
        svc.stop()
    out["control_in_lease"] = _e6_measure(sdir, ra, rb)

    # Addendum 2 (F6): the new holder dies before its first write, so the receiver never sees its token.
    sdir = base / "fenced_new_holder_dies"
    store.create(sdir)
    svc = Service("memory_service.py", sdir, MEM, "--fencing")
    try:
        a = Actor(sdir, "lease_worker", "A", design="fenced", port=MEM, gates=["model_done"]).wait_at("model_done")
        advance(sdir, 31)
        b = Actor(sdir, "lease_worker", "B", design="fenced", port=MEM, gates=["model_done"]).wait_at("model_done")
        b.kill()
        ra = a.go().done()
    finally:
        svc.stop()
    token = query(sdir / "store.db", "SELECT token FROM claims WHERE job_id = ?", ("notes:" + CONV,))[0][0]
    out["fenced_new_holder_dies"] = _e6_measure(sdir, ra, {"claim": "ok", "token": token})
    return out


# E7 ----------------------------------------------------------------------------------------------


def e7(base):
    out = {}
    for design in ("summary_only", "summary_plus_tail"):
        sdir = base / design
        store.create(sdir, turns_through=14)
        out[design] = run(sdir, "app_answer", "APP", design=design, message=MSG["question"])
    return out


# E8 ----------------------------------------------------------------------------------------------


ECHO = " We'll call you at 555-0142 if needed."


def _e8_setup(sdir, export=False, echo=False):
    """Seven stores hold the number: transcript, summary, memory, chunks, cache, evalset, provider.

    echo (addendum 2): assistant turn 4 repeats the number, everywhere turn 4 is copied."""
    store.create(sdir, provider_link=True)
    fixture = store.fixture_turns(12)
    if echo:
        fixture[3]["content"] += ECHO
    db = connect(sdir / "store.db")
    db.execute("BEGIN")
    if echo:
        db.execute("UPDATE turns SET content = ? WHERE conversation_id = ? AND seq = 4", (fixture[3]["content"], CONV))
    for a in range(1, 13, 2):
        text = "\n".join(t["content"] for t in fixture if a <= t["seq"] <= a + 1)
        db.execute("INSERT INTO chunks VALUES (?, ?, ?, ?, ?)", (f"{CONV}:{a}-{a + 1}", CONV, a, a + 1, text))
    q = FIXTURE["cached_reply"]
    key = f"resp:v1:{TENANT}:{USER}:" + hashlib.sha256(q["question"].encode()).hexdigest()
    db.execute("INSERT INTO cache VALUES (?, ?, ?)", (key, q["answer"], CONV))
    db.execute("COMMIT")
    if export:
        rows = db.execute("SELECT chunk_id, conversation_id, from_seq, to_seq, text FROM chunks ORDER BY chunk_id")
        (sdir / "export.jsonl").write_text(
            "".join(
                json.dumps(dict(zip(("chunk_id", "conversation_id", "from_seq", "to_seq", "text"), r)), sort_keys=True)
                + "\n"
                for r in rows
            )
        )
    db.close()
    case = {"case_id": "eval-001", "source_conversation": CONV, "turns": [t["content"] for t in fixture[:4]]}
    (sdir / "evalset.jsonl").write_text(json.dumps(case, sort_keys=True) + "\n")
    mem = Service("memory_service.py", sdir, MEM)
    prov = Service("provider_standin.py", sdir, PROV)
    call(
        MEM,
        "POST",
        "/derivations",
        {
            "conversation_id": CONV,
            "from_seq": 1,
            "to_seq": 12,
            "extractor": "v1",
            "user_id": USER,
            "author": "fixture",
            "notes": extract_notes(fixture, 1),
        },
    )
    call(
        PROV,
        "POST",
        "/conversations",
        {
            "id": CONFIG["provider_conversation_id"],
            "items": [{"turn_seq": t["seq"], "content": t["content"]} for t in fixture],
        },
    )
    return mem, prov


def _e8_measure(sdir):
    raw = raw_bytes_in(sdir)  # first, before anything opens the files through SQLite
    remaining = {  # addendum 2 (F4): what each design removed besides the number; an observation
        "memory_notes": query(sdir / "memory.db", "SELECT COUNT(*) FROM notes")[0][0],
        "provider_items": query(sdir / "provider.db", "SELECT COUNT(*) FROM items")[0][0],
        "cache_entries": query(sdir / "store.db", "SELECT COUNT(*) FROM cache")[0][0],
    }
    return {"holders": holders(sdir), "raw_bytes_in": raw, "remaining": remaining}


def e8(base):
    out = {}
    erase_args = {"memory_port": MEM, "provider_port": PROV}

    sdir = base / "before"
    for svc in _e8_setup(sdir):
        svc.stop()
    out["before"] = _e8_measure(sdir)

    for design in ("transcript_only", "customer_id", "lineage"):
        sdir = base / design
        services = _e8_setup(sdir)
        try:
            out[design] = {"erase": run(sdir, "erase", "ERASE", design=design, **erase_args)}
        finally:
            for svc in services:
                svc.stop()
        out[design].update(_e8_measure(sdir))

    for design, worker in (("bg_blind", "blind"), ("bg_checked", "checked_drop")):
        sdir = base / design
        services = _e8_setup(sdir)
        try:
            w = Actor(sdir, "summary_worker", "W", design=worker, gates=["model_done"]).wait_at("model_done")
            run(sdir, "erase", "ERASE", design="lineage", **erase_args)
            rw = w.go().done()
        finally:
            for svc in services:
                svc.stop()
        out[design] = {"worker_outcome": rw["outcome"], **_e8_measure(sdir)}

    for design, tomb in (("rebuild_no_tombstone", False), ("rebuild_tombstone", True)):
        sdir = base / design
        services = _e8_setup(sdir, export=True)
        try:
            run(sdir, "erase", "ERASE", design="lineage", tombstones=tomb, **erase_args)
            rebuilt = run(sdir, "rebuild_chunks", "REBUILD")
        finally:
            for svc in services:
                svc.stop()
        out[design] = {"rebuild": rebuilt, **_e8_measure(sdir)}

    # Addendum 2: the assistant repeats the number (F1); an earlier narrow erasure ran first (F3).
    for design, method in (("echo_customer_id", "customer_id"), ("echo_lineage", "lineage")):
        sdir = base / design
        services = _e8_setup(sdir, echo=True)
        try:
            out[design] = {"erase": run(sdir, "erase", "ERASE", design=method, **erase_args)}
        finally:
            for svc in services:
                svc.stop()
        out[design].update(_e8_measure(sdir))

    sdir = base / "lineage_after_transcript_only"
    services = _e8_setup(sdir)
    try:
        run(sdir, "erase", "ERASE1", design="transcript_only", **erase_args)
        out["lineage_after_transcript_only"] = {"erase": run(sdir, "erase", "ERASE2", design="lineage", **erase_args)}
    finally:
        for svc in services:
            svc.stop()
    out["lineage_after_transcript_only"].update(_e8_measure(sdir))

    # Addendum 3: the conversation's owner isn't the customer (R2-2); tombstones after a narrow erasure (R2-3).
    sdir = base / "owner_differs"
    services = _e8_setup(sdir)
    try:
        db = connect(sdir / "store.db")
        db.execute("UPDATE conversations SET user_id = 'agent-3' WHERE conversation_id = ?", (CONV,))
        db.close()
        out["owner_differs"] = {"erase": run(sdir, "erase", "ERASE", design="lineage", **erase_args)}
    finally:
        for svc in services:
            svc.stop()
    out["owner_differs"].update(_e8_measure(sdir))

    sdir = base / "rebuild_after_narrow"
    services = _e8_setup(sdir, export=True)
    try:
        run(sdir, "erase", "ERASE1", design="transcript_only", **erase_args)
        run(sdir, "erase", "ERASE2", design="lineage", tombstones=True, **erase_args)
        rebuilt = run(sdir, "rebuild_chunks", "REBUILD")
    finally:
        for svc in services:
            svc.stop()
    tombs = [list(t) for t in query(sdir / "store.db", "SELECT conversation_id, seq FROM tombstones ORDER BY 1, 2")]
    out["rebuild_after_narrow"] = {"rebuild": rebuilt, "tombstones": tombs, **_e8_measure(sdir)}
    return out


# E9 ----------------------------------------------------------------------------------------------


def e9(base):
    out = {}
    for design in ("no_row", "row"):
        sdir = base / design
        store.create(sdir, turns_through=14)
        s = Actor(sdir, "stream_turn", "APP", design=design, gates=["streamed_3"]).wait_at("streamed_3")
        s.kill()
        row = {"client_chunks": len(s.chunks)}
        if design == "row":
            advance(sdir, 5)
            row["sweep_at_5"] = run(sdir, "sweeper", "SWEEP5")["marked"]
            advance(sdir, 15)
        else:
            advance(sdir, 20)
        row["sweep_at_20"] = run(sdir, "sweeper", "SWEEP20")["marked"]
        rows = {seq: (content, status) for seq, content, status in turns(sdir)}
        row["turns_held"] = len(rows)
        if 16 in rows:
            row["final_status"], row["partial_content"] = rows[16][1], rows[16][0]
        else:
            row["assistant_row"] = "absent"
        out[design] = row

    # Addendum 2 (F5): the writer is alive but silent past the staleness limit, and the sweep runs.
    sdir = base / "live_swept"
    store.create(sdir, turns_through=14)
    s = Actor(sdir, "stream_turn", "APP", design="row", gates=["streamed_3"]).wait_at("streamed_3")
    advance(sdir, 20)
    marked = run(sdir, "sweeper", "SWEEP20")["marked"]
    rs = s.go().done()
    content, status = query(sdir / "store.db", "SELECT content, status FROM turns WHERE seq = 16")[0]
    # Addendum 3 (R2-4, D4): the sweep lands after every chunk was sent, before the final "completed".
    sdir = base / "swept_before_complete"
    store.create(sdir, turns_through=14)
    s2 = Actor(sdir, "stream_turn", "APP", design="row", gates=["before_complete"]).wait_at("before_complete")
    advance(sdir, 20)
    marked2 = run(sdir, "sweeper", "SWEEP20")["marked"]
    rs2 = s2.go().done()
    content2, status2 = query(sdir / "store.db", "SELECT content, status FROM turns WHERE seq = 16")[0]
    out["swept_before_complete"] = {
        "sweep_marked": marked2,
        "writer_outcome": rs2["outcome"],
        "client_chunks": len(s2.chunks),
        "final_status": status2,
        "partial_content": content2,
    }
    out["live_swept"] = {
        "sweep_marked": marked,
        "writer_outcome": rs["outcome"],
        "client_chunks": len(s.chunks),
        "final_status": status,
        "partial_content": content,
    }
    return out


# E10 ---------------------------------------------------------------------------------------------


def e10(base):
    out = {}
    pc = CONFIG["provider_conversation_id"]
    fixture = store.fixture_turns(12)
    designs = ("control", "blind_retry", "list_then_add", "delete_conversation_only", "delete_items_then_conversation")
    for design in designs:
        sdir = base / design
        store.create(sdir, provider_link=True)
        prov = Service("provider_standin.py", sdir, PROV)
        try:
            call(
                PROV,
                "POST",
                "/conversations",
                {"id": pc, "items": [{"turn_seq": t["seq"], "content": t["content"]} for t in fixture]},
            )
            if design.startswith("delete"):
                run(sdir, "provider_delete", "APP", design=design.removeprefix("delete_"), port=PROV)
                status, _ = call(PROV, "GET", f"/conversations/{pc}")
                row = {"conversation_exists": status == 200}
            else:
                if design != "control":
                    call(PROV, "POST", "/admin/faults", {"drop_next_add": 1})
                row = run(sdir, "provider_add", "APP", design=design, port=PROV)
        finally:
            prov.stop()
        pdb = sdir / "provider.db"
        if design.startswith("delete"):
            row["items_held"] = query(pdb, "SELECT COUNT(*) FROM items")[0][0]
        else:
            row["copies"] = query(pdb, "SELECT COUNT(*) FROM items WHERE turn_seq = 13")[0][0]
        out[design] = row
    return out


ALL = {"E1": e1, "E2": e2, "E3": e3, "E4": e4, "E5": e5, "E6": e6, "E7": e7, "E8": e8, "E9": e9, "E10": e10}
