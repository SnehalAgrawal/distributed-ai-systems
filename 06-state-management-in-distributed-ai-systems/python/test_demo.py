"""Unit tests: python -m unittest test_demo (from python/). Uses the test ports 8676-8677."""

import json
import sqlite3
import tempfile
import unittest
import urllib.request
from http.client import RemoteDisconnected
from pathlib import Path

import store
from common import CONFIG, CONV, PHONE, advance
from harness import Actor, Service, holders, port_free, query, run
from model import extract_notes, reply, summarize
from scenarios import call

TMEM, TPROV = CONFIG["ports"]["test_memory"], CONFIG["ports"]["test_provider"]


class Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name) / "s"

    def tearDown(self):
        self._tmp.cleanup()


class ModelRules(unittest.TestCase):
    def test_reply(self):
        self.assertEqual(
            reply("", "Please send the confirmation to a@b.example instead."),
            "Done: the confirmation will go to a@b.example.",
        )
        self.assertEqual(
            reply("to x@y.example. then z@y.example.", "Where will the confirmation go?"),
            "The confirmation will go to z@y.example.",
        )
        self.assertEqual(
            reply("nothing here", "Where will the confirmation go?"),
            "I don't have an address for the confirmation yet.",
        )
        self.assertEqual(reply("", "Anything else"), "I've added that to case-1203.")

    def test_summarize_varies_by_call_and_finds_phone(self):
        turns = store.fixture_turns(12)
        odd, even = summarize(turns, 1), summarize(turns, 2)
        self.assertNotEqual(odd, even)
        self.assertIn(f"Phone: {PHONE}.", odd)
        self.assertTrue(odd.endswith("Confirmation to billing@birch.example. Covers turns 1-12."))
        redacted = [{**t, "content": t["content"].replace(PHONE, "[removed]")} for t in turns]
        self.assertNotIn(PHONE, summarize(redacted, 1))

    def test_notes(self):
        turns = store.fixture_turns(12)
        self.assertEqual(len(extract_notes(turns, 1)), 2)
        self.assertEqual(len(extract_notes(turns, 2)), 3)
        redacted = [{**t, "content": t["content"].replace(PHONE, "x")} for t in turns]
        self.assertEqual(len(extract_notes(redacted, 1)), 1)


class Gates(Tmp):
    def test_actor_stops_at_gate_and_resumes(self):
        store.create(self.dir)
        w = Actor(self.dir, "summary_worker", "W", design="checked_drop", gates=["model_done"]).wait_at("model_done")
        self.assertEqual(query(self.dir / "store.db", "SELECT version FROM summaries")[0][0], 1)
        self.assertEqual(w.go().done()["outcome"], "written")

    def test_kill_is_sigkill(self):
        store.create(self.dir)
        w = Actor(self.dir, "claim", "W", job="summary:" + CONV, gates=["claimed"]).wait_at("claimed")
        self.assertEqual(w.kill(), -9)

    def test_lease_boundary(self):
        store.create(self.dir)
        job = "summary:" + CONV
        self.assertEqual(run(self.dir, "claim", "A", job=job)["token"], 1)
        advance(self.dir, CONFIG["lease_seconds"] - 1)
        self.assertEqual(run(self.dir, "claim", "B", job=job)["claim"], "refused")
        advance(self.dir, 1)
        self.assertEqual(run(self.dir, "claim", "C", job=job), {"claim": "ok", "token": 2})


class MemoryService(Tmp):
    def put(self, token):
        req = urllib.request.Request(
            f"http://127.0.0.1:{TMEM}/notes/{CONV}",
            method="PUT",
            data=json.dumps(
                {"user_id": "u", "author": "t", "from_seq": 1, "to_seq": 12, "extractor": "v1", "notes": ["n"]}
            ).encode(),
            headers={"Content-Type": "application/json", **({"X-Fencing-Token": str(token)} if token else {})},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())["result"]
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())["result"]

    def test_fencing(self):
        self.dir.mkdir(parents=True)
        svc = Service("memory_service.py", self.dir, TMEM, "--fencing")
        try:
            self.assertEqual(self.put(2), (200, "ok"))
            self.assertEqual(self.put(1), (409, "stale_token"))
            self.assertEqual(self.put(2), (200, "ok"))
            self.assertEqual(self.put(None), (409, "stale_token"))
        finally:
            svc.stop()

    def test_no_fencing_accepts_lower_token(self):
        self.dir.mkdir(parents=True)
        svc = Service("memory_service.py", self.dir, TMEM)
        try:
            self.assertEqual(self.put(2), (200, "ok"))
            self.assertEqual(self.put(1), (200, "ok"))
        finally:
            svc.stop()

    def test_unique_derivation(self):
        self.dir.mkdir(parents=True)
        svc = Service("memory_service.py", self.dir, TMEM, "--unique")
        body = {
            "conversation_id": CONV,
            "from_seq": 1,
            "to_seq": 12,
            "extractor": "v1",
            "user_id": "u",
            "author": "t",
            "notes": ["a", "b"],
        }
        try:
            self.assertEqual(call(TMEM, "POST", "/derivations", body), (201, {"result": "ok"}))
            self.assertEqual(call(TMEM, "POST", "/derivations", body), (409, {"result": "already_derived"}))
        finally:
            svc.stop()
        self.assertEqual(query(self.dir / "memory.db", "SELECT COUNT(*) FROM notes")[0][0], 2)


class ProviderStandin(Tmp):
    def test_delete_conversation_leaves_items_and_dropped_reply_commits(self):
        self.dir.mkdir(parents=True)
        svc = Service("provider_standin.py", self.dir, TPROV)
        try:
            call(TPROV, "POST", "/conversations", {"id": "p", "items": [{"turn_seq": 1, "content": "x"}]})
            call(TPROV, "POST", "/admin/faults", {"drop_next_add": 1})
            with self.assertRaises((RemoteDisconnected, ConnectionResetError)):
                call(TPROV, "POST", "/conversations/p/items", {"turn_seq": 2, "content": "y"})
            self.assertEqual(len(call(TPROV, "GET", "/conversations/p/items")[1]["data"]), 2)
            self.assertEqual(call(TPROV, "DELETE", "/conversations/p")[0], 200)
            self.assertEqual(call(TPROV, "GET", "/conversations/p/items")[0], 404)
        finally:
            svc.stop()
        self.assertEqual(query(self.dir / "provider.db", "SELECT COUNT(*) FROM items")[0][0], 2)


class AddendumTwo(Tmp):
    def test_stream_writer_stops_when_its_row_was_swept(self):
        store.create(self.dir, turns_through=14)
        s = Actor(self.dir, "stream_turn", "S", design="row", gates=["streamed_3"]).wait_at("streamed_3")
        db = sqlite3.connect(self.dir / "store.db")
        db.execute("UPDATE turns SET status = 'interrupted' WHERE seq = 16")
        db.commit()
        db.close()
        self.assertEqual(s.go().done(), {"outcome": "superseded"})
        self.assertEqual(len(s.chunks), 3)

    def test_lineage_erasure_redacts_assistant_turns(self):
        store.create(self.dir, provider_link=True)
        db = sqlite3.connect(self.dir / "store.db")
        db.execute("UPDATE turns SET content = content || ? WHERE seq = 4", (f" Call {PHONE}.",))
        db.commit()
        db.close()
        (self.dir / "evalset.jsonl").write_text(json.dumps({"source_conversation": CONV, "turns": []}) + "\n")
        services = [Service("memory_service.py", self.dir, TMEM), Service("provider_standin.py", self.dir, TPROV)]
        try:
            run(self.dir, "erase", "E", design="lineage", memory_port=TMEM, provider_port=TPROV)
        finally:
            for svc in services:
                svc.stop()
        self.assertEqual(
            query(self.dir / "store.db", "SELECT COUNT(*) FROM turns WHERE content LIKE ?", (f"%{PHONE}%",)), [(0,)]
        )


class AddendumThree(Tmp):
    def test_lineage_finds_a_conversation_owned_by_someone_else(self):
        store.create(self.dir, provider_link=True)
        db = sqlite3.connect(self.dir / "store.db")
        db.execute("UPDATE conversations SET user_id = 'agent-3'")
        db.commit()
        db.close()
        (self.dir / "evalset.jsonl").write_text(json.dumps({"source_conversation": CONV, "turns": []}) + "\n")
        services = [Service("memory_service.py", self.dir, TMEM), Service("provider_standin.py", self.dir, TPROV)]
        try:
            result = run(self.dir, "erase", "E", design="lineage", memory_port=TMEM, provider_port=TPROV)
        finally:
            for svc in services:
                svc.stop()
        self.assertEqual(result["conversations"], [CONV])
        self.assertNotIn(PHONE, query(self.dir / "store.db", "SELECT text FROM summaries")[0][0])

    def test_final_completed_is_conditional(self):
        store.create(self.dir, turns_through=14)
        s = Actor(self.dir, "stream_turn", "S", design="row", gates=["before_complete"]).wait_at("before_complete")
        db = sqlite3.connect(self.dir / "store.db")
        db.execute("UPDATE turns SET status = 'interrupted' WHERE seq = 16")
        db.commit()
        db.close()
        self.assertEqual(s.go().done(), {"outcome": "superseded"})
        self.assertEqual(query(self.dir / "store.db", "SELECT status FROM turns WHERE seq = 16"), [("interrupted",)])

    def test_regenerated_reply_conflicts_with_a_newer_write(self):
        store.create(self.dir)
        b = Actor(
            self.dir,
            "app_turn",
            "B",
            design="append",
            message="Where will the confirmation go?",
            on_conflict="regenerate",
            gates=["model_done", "regenerated"],
        ).wait_at("model_done")
        run(self.dir, "app_turn", "A0", design="append", message="Please also check the November invoice.")
        b.go().wait_at("regenerated")
        run(
            self.dir,
            "app_turn",
            "A1",
            design="append",
            message="Please send the confirmation to finance@birch.example instead.",
        )
        b.go().wait_at("regenerated")
        self.assertEqual(b.go().done()["conflicts"], 2)
        reply_b = query(self.dir / "store.db", "SELECT content FROM turns WHERE author = 'B' AND role = 'assistant'")
        self.assertEqual(reply_b, [("The confirmation will go to finance@birch.example.",)])


class HolderSearch(Tmp):
    def test_finds_tables_files_and_logs(self):
        store.create(self.dir)
        self.assertEqual(holders(self.dir), ["summary", "transcript"])
        (self.dir / "evalset.jsonl").write_text(json.dumps({"t": PHONE}) + "\n")
        (self.dir / "logs" / "x.jsonl").write_text(PHONE + "\n")
        self.assertEqual(holders(self.dir), ["evalset", "logs", "summary", "transcript"])

    def test_port_check(self):
        self.assertTrue(port_free(TMEM))


if __name__ == "__main__":
    unittest.main()
