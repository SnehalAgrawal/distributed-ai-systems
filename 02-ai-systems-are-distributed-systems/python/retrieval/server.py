"""The retrieval service: help-center articles (the source) and a search index built from them (a copy).

The index changes only when someone rebuilds it or applies change events, never by itself, so how far it lags
the source is set by whoever drives it (here: the experiments).

POST /search {"query", "k"}            -> {"results": [{"article_id", "version", "title", "body", "score"}],
                                           "index_version"}
PUT /articles/{id} {"body"[, "title"]} the source changes: version + 1, an event in history
DELETE /articles/{id}                  the source deletes: version + 1, deleted, an event in history
GET /articles/{id}, GET /history?article_id=...
POST /reindex                          rebuild the index from the source (a full read: ordering can't bite)
POST /index/apply?mode=arrival|versioned {"article_id", "version", "op": "upsert"|"delete", "title", "body"}
    arrival:   apply whatever arrives, in the order it arrives
    versioned: ignore an event whose version isn't newer than the index holds; a delete leaves a tombstone
GET /index/status                      articles whose indexed version differs from the source
GET /index/entries/{id}                what the index holds for one article (a tombstone says it was deleted)
"""

import time
from pathlib import Path

from shared.config import load_data
from shared.db import connect, transaction
from shared.service import HttpError, Service, main
from shared.text import terms

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (id TEXT PRIMARY KEY, version INTEGER, title TEXT, body TEXT, deleted INTEGER);
CREATE TABLE IF NOT EXISTS history (seq INTEGER PRIMARY KEY AUTOINCREMENT, article_id TEXT, version INTEGER, op TEXT,
    title TEXT, body TEXT, t REAL);
CREATE TABLE IF NOT EXISTS idx (article_id TEXT PRIMARY KEY, version INTEGER, title TEXT, body TEXT,
    tombstone INTEGER);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v INTEGER);
"""


class RetrievalService(Service):
    name = "retrieval"

    def __init__(self, config, data_dir, log_path=None, echo=False, urls=None):
        super().__init__(config, data_dir, log_path, echo, urls)
        self.db_path = str(Path(self.data_dir) / "retrieval.db")
        with connect(self.db_path) as db:
            db.executescript(SCHEMA)
            fresh = db.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 0
        if fresh:
            with transaction(self.db_path) as db:
                for a in load_data("helpcenter.json")["articles"]:
                    db.execute("INSERT INTO articles VALUES (?, 1, ?, ?, 0)", (a["id"], a["title"], a["body"]))
                    db.execute(
                        "INSERT INTO history (article_id, version, op, title, body, t) VALUES (?, 1, 'upsert', ?, ?, ?)",
                        (a["id"], a["title"], a["body"], time.time()),
                    )
                db.execute("INSERT INTO meta VALUES ('index_version', 0)")
            self._rebuild()

    def routes(self):
        return [
            ("POST", "/search", "search", self.search),
            ("GET", "/articles/(?P<article_id>[a-z0-9-]+)", "article", self.get_article),
            ("PUT", "/articles/(?P<article_id>[a-z0-9-]+)", "edit", self.edit),
            ("DELETE", "/articles/(?P<article_id>[a-z0-9-]+)", "delete", self.delete),
            ("GET", "/history", "history", self.history),
            ("POST", "/reindex", "reindex", self.reindex),
            ("POST", "/index/apply", "index_apply", self.apply),
            ("GET", "/index/status", "index_status", self.status),
            ("GET", "/index/entries/(?P<article_id>[a-z0-9-]+)", "index_entry", self.entry),
        ]

    # --- the index (the copy) ---------------------------------------------------------------------------------
    def _bump(self, db):
        db.execute("UPDATE meta SET v = v + 1 WHERE k = 'index_version'")
        return db.execute("SELECT v FROM meta WHERE k = 'index_version'").fetchone()[0]

    def _rebuild(self):
        with transaction(self.db_path) as db:
            db.execute("DELETE FROM idx")
            db.execute("INSERT INTO idx SELECT id, version, title, body, 0 FROM articles WHERE deleted = 0")
            # keep a tombstone for every deleted article, so a late event still has a version to lose to (A4)
            db.execute("INSERT INTO idx SELECT id, version, '', '', 1 FROM articles WHERE deleted = 1")
            return self._bump(db), db.execute("SELECT COUNT(*) FROM idx").fetchone()[0]

    def search(self, req):
        query, k = req.body.get("query"), req.body.get("k", 2)
        if not isinstance(query, str) or not query.strip() or not isinstance(k, int) or k < 1:
            raise HttpError(400, "query_required")
        wanted = set(terms(query))
        with connect(self.db_path) as db:
            rows = db.execute("SELECT * FROM idx WHERE tombstone = 0 ORDER BY article_id").fetchall()
            index_version = db.execute("SELECT v FROM meta WHERE k = 'index_version'").fetchone()[0]
        scored = []
        for r in rows:
            score = len(wanted & set(terms(r["title"] + " " + r["body"])))
            if score >= self.config["retrieval"]["min_score"]:
                scored.append(
                    {
                        "article_id": r["article_id"],
                        "version": r["version"],
                        "title": r["title"],
                        "body": r["body"],
                        "score": score,
                    }
                )
        scored.sort(key=lambda x: (-x["score"], x["article_id"]))
        results = scored[:k]
        req.log_extra.update(
            query_chars=len(query),
            results=len(results),
            index_version=index_version,
            hits=[f"{x['article_id']}@{x['version']}" for x in results],
        )
        return 200, {"results": results, "index_version": index_version}

    def reindex(self, req):
        index_version, count = self._rebuild()
        req.log_extra.update(index_version=index_version, articles=count)
        return 200, {"index_version": index_version, "articles": count}

    def apply(self, req):
        mode = req.query.get("mode", "arrival")
        e = req.body
        if (
            mode not in ("arrival", "versioned")
            or e.get("op") not in ("upsert", "delete")
            or not isinstance(e.get("version"), int)
            or not e.get("article_id")
        ):
            raise HttpError(400, "invalid_event")
        with transaction(self.db_path) as db:
            held = db.execute("SELECT version FROM idx WHERE article_id = ?", (e["article_id"],)).fetchone()
            if mode == "versioned" and held is not None and held["version"] >= e["version"]:
                req.log_extra.update(
                    article_id=e["article_id"],
                    event_version=e["version"],
                    held_version=held["version"],
                    applied=False,
                    outcome="ignored_stale_event",
                )
                return 200, {"applied": False, "held_version": held["version"]}
            if e["op"] == "upsert":
                db.execute(
                    "INSERT OR REPLACE INTO idx VALUES (?, ?, ?, ?, 0)",
                    (e["article_id"], e["version"], e.get("title", ""), e.get("body", "")),
                )
            elif mode == "versioned":
                db.execute("INSERT OR REPLACE INTO idx VALUES (?, ?, '', '', 1)", (e["article_id"], e["version"]))
            else:
                db.execute("DELETE FROM idx WHERE article_id = ?", (e["article_id"],))
            index_version = self._bump(db)
        req.log_extra.update(
            article_id=e["article_id"],
            event_version=e["version"],
            event_op=e["op"],
            mode=mode,
            applied=True,
            index_version=index_version,
        )
        return 200, {"applied": True, "index_version": index_version}

    def status(self, req):
        with connect(self.db_path) as db:
            source = {r["id"]: r for r in db.execute("SELECT id, version, deleted FROM articles")}
            index = {r["article_id"]: r for r in db.execute("SELECT article_id, version, tombstone FROM idx")}
            index_version = db.execute("SELECT v FROM meta WHERE k = 'index_version'").fetchone()[0]
        stale = []
        for article_id in sorted(set(source) | set(index)):
            s, i = source.get(article_id), index.get(article_id)
            source_version = s["version"] if s else None
            indexed_version = i["version"] if i else None
            searchable = bool(i) and not i["tombstone"]
            source_live = bool(s) and not s["deleted"]
            if source_version != indexed_version and (searchable or source_live):
                stale.append(
                    {
                        "article_id": article_id,
                        "indexed_version": indexed_version,
                        "source_version": source_version,
                        "searchable": searchable,
                        "deleted_in_source": bool(s and s["deleted"]),
                    }
                )
        return 200, {"index_version": index_version, "stale": stale}

    def entry(self, req, article_id):
        with connect(self.db_path) as db:
            row = db.execute(
                "SELECT article_id, version, tombstone FROM idx WHERE article_id = ?", (article_id,)
            ).fetchone()
        return 200, {"article_id": article_id, "held": dict(row) if row else None}

    # --- the source -------------------------------------------------------------------------------------------
    def get_article(self, req, article_id):
        with connect(self.db_path) as db:
            row = db.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
        if row is None:
            raise HttpError(404, "unknown_article")
        return 200, dict(row)

    def _change(self, article_id, op, body=None, title=None):
        with transaction(self.db_path) as db:
            row = db.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
            if row is None or row["deleted"]:
                raise HttpError(404, "unknown_article")
            version = row["version"] + 1
            title = title or row["title"]
            body = body if body is not None else row["body"]
            db.execute(
                "UPDATE articles SET version = ?, title = ?, body = ?, deleted = ? WHERE id = ?",
                (version, title, body, int(op == "delete"), article_id),
            )
            db.execute(
                "INSERT INTO history (article_id, version, op, title, body, t) VALUES (?, ?, ?, ?, ?, ?)",
                (article_id, version, op, title, body if op == "upsert" else "", time.time()),
            )
        return version

    def edit(self, req, article_id):
        body = req.body.get("body")
        if not isinstance(body, str) or not body.strip():
            raise HttpError(400, "body_required")
        version = self._change(article_id, "upsert", body=body, title=req.body.get("title"))
        req.log_extra.update(article_id=article_id, version=version)
        return 200, {"article_id": article_id, "version": version}

    def delete(self, req, article_id):
        version = self._change(article_id, "delete")
        req.log_extra.update(article_id=article_id, version=version)
        return 200, {"article_id": article_id, "version": version, "deleted": True}

    def history(self, req):
        with connect(self.db_path) as db:
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT article_id, version, op, title, body FROM history WHERE article_id = ? ORDER BY seq",
                    (req.query.get("article_id", ""),),
                )
            ]
        return 200, {"events": rows}


if __name__ == "__main__":
    main(RetrievalService)
