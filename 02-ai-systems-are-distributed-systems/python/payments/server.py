"""The payments service: the system of record for money. Its own SQLite file; nobody else writes to it.

POST /refunds {"charge_id", "amount_cents"}, optional header Idempotency-Key
    In one BEGIN IMMEDIATE transaction:
    - a key already stored with the same body: 200 and the saved result, "replayed": true (no new refund);
    - a key already stored with a different body: 422 idempotency_key_reused;
    - enforce_refundable on and the charge's refunded total would pass its amount: 409 exceeds_refundable;
    - otherwise: insert the refund (and the key with the result), commit, 201.
    The key and the refund are written in the same transaction, so a refund can't exist without its key or the
    other way round. Fault modes commit_then_reset and commit_then_delay act after the commit: the refund exists,
    and the caller doesn't hear about it.
GET /refunds[?idempotency_key=...|?charge_id=...]   what payments holds (the authoritative answer)
GET /charges?customer=...
"""

import hashlib
import json
import time
from pathlib import Path

from shared.config import load_data
from shared.db import connect, transaction
from shared.service import RESET, HttpError, Service, main

SCHEMA = """
CREATE TABLE IF NOT EXISTS charges (payment_id TEXT PRIMARY KEY, customer TEXT, invoice TEXT, amount_cents INTEGER);
CREATE TABLE IF NOT EXISTS refunds (refund_id TEXT PRIMARY KEY, charge_id TEXT, amount_cents INTEGER,
    idempotency_key TEXT UNIQUE, request_id TEXT, created_t REAL);
CREATE TABLE IF NOT EXISTS idempotency_keys (key TEXT PRIMARY KEY, body_sha256 TEXT, response TEXT);
"""


def body_hash(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


class PaymentsService(Service):
    name = "payments"
    settings_types = {"enforce_refundable": bool}

    def __init__(self, config, data_dir, log_path=None, echo=False, urls=None):
        super().__init__(config, data_dir, log_path, echo, urls)
        self.db_path = str(Path(self.data_dir) / "payments.db")
        self.settings = {"enforce_refundable": config["payments"]["enforce_refundable"]}
        with connect(self.db_path) as db:
            db.executescript(SCHEMA)
            for c in load_data("billing.json")["charges"]:
                db.execute(
                    "INSERT OR IGNORE INTO charges VALUES (?, ?, ?, ?)",
                    (c["payment_id"], c["customer"], c["invoice"], c["amount_cents"]),
                )

    def routes(self):
        return [
            ("POST", "/refunds", "refund", self.refund),
            ("GET", "/refunds", "refund_lookup", self.list_refunds),
            ("GET", "/charges", "charges", self.charges),
        ]

    def stats(self):
        with connect(self.db_path) as db:
            return {"refunds": db.execute("SELECT COUNT(*) FROM refunds").fetchone()[0]}

    def refund(self, req):
        charge_id, amount = req.body.get("charge_id"), req.body.get("amount_cents")
        if not isinstance(charge_id, str) or not isinstance(amount, int) or amount <= 0:
            raise HttpError(400, "charge_id_and_positive_amount_required")
        key = req.headers.get("Idempotency-Key")
        digest = body_hash({"charge_id": charge_id, "amount_cents": amount})
        time.sleep(self.config["payments"]["process_s"])  # talking to the card network, say
        with transaction(self.db_path) as db:
            if key:
                row = db.execute("SELECT body_sha256, response FROM idempotency_keys WHERE key = ?", (key,)).fetchone()
                if row and row["body_sha256"] != digest:
                    req.log_extra.update(idempotency_key=key, outcome="key_reused")
                    raise HttpError(422, "idempotency_key_reused")
                if row:
                    saved = json.loads(row["response"])
                    req.log_extra.update(idempotency_key=key, refund_id=saved["refund_id"], replayed=True)
                    return 200, {**saved, "replayed": True}
            charge = db.execute("SELECT amount_cents FROM charges WHERE payment_id = ?", (charge_id,)).fetchone()
            if charge is None:
                raise HttpError(404, "unknown_charge")
            refunded = db.execute(
                "SELECT COALESCE(SUM(amount_cents), 0) FROM refunds WHERE charge_id = ?", (charge_id,)
            ).fetchone()[0]
            if self.settings["enforce_refundable"] and refunded + amount > charge["amount_cents"]:
                req.log_extra.update(charge_id=charge_id, outcome="exceeds_refundable")
                raise HttpError(409, "exceeds_refundable", refunded_cents=refunded)
            count = db.execute("SELECT COUNT(*) FROM refunds").fetchone()[0]
            refund_id = f"R-{count + 1}"
            result = {"refund_id": refund_id, "charge_id": charge_id, "amount_cents": amount, "idempotency_key": key}
            db.execute(
                "INSERT INTO refunds VALUES (?, ?, ?, ?, ?, ?)",
                (refund_id, charge_id, amount, key, req.request_id, time.time()),
            )
            if key:
                db.execute("INSERT INTO idempotency_keys VALUES (?, ?, ?)", (key, digest, json.dumps(result)))
        # committed: from here on the refund exists, whatever the caller hears
        req.log_extra.update(
            refund_id=refund_id, charge_id=charge_id, idempotency_key=key, replayed=False, committed=True
        )
        if req.fault and req.fault["mode"] == "commit_then_reset":
            return RESET
        if req.fault and req.fault["mode"] == "commit_then_delay":
            time.sleep(req.fault["seconds"])
        return 201, {**result, "replayed": False}

    def list_refunds(self, req):
        sql, args = "SELECT refund_id, charge_id, amount_cents, idempotency_key, created_t FROM refunds", ()
        if "idempotency_key" in req.query:
            sql, args = sql + " WHERE idempotency_key = ?", (req.query["idempotency_key"],)
        elif "charge_id" in req.query:
            sql, args = sql + " WHERE charge_id = ?", (req.query["charge_id"],)
        with connect(self.db_path) as db:
            rows = [dict(r) for r in db.execute(sql + " ORDER BY created_t", args)]
        req.log_extra.update(found=len(rows))
        return 200, {"refunds": rows}

    def charges(self, req):
        with connect(self.db_path) as db:
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM charges WHERE customer = ? ORDER BY payment_id", (req.query.get("customer", ""),)
                )
            ]
        return 200, {"charges": rows}


if __name__ == "__main__":
    main(PaymentsService)
