"""The application service: the only service a client talks to. It coordinates the others and owns two kinds of
state: what happened to each request, and each support case's decision and refund status (app.db).

POST /ask {"question"}                 optional headers: X-Request-Id, Idempotency-Key
GET  /requests/{request_id}            a request's stored state and response
POST /cases/{case_id}/refund {"policy"}   policy: safe (default) | lookup_only | naive | key_per_attempt | redecide
POST /cases/{case_id}/reconcile        resolve outcome_unknown by looking the refund up in payments
GET  /cases/{case_id}                  the case, its recorded decisions and every refund attempt

What the app believes about a refund (cases.state) is a belief. Payments holds the authoritative answer; the
reconcile endpoint is how the two are brought back together.
"""

import hashlib
import json
import time
import uuid
from pathlib import Path
from urllib.parse import quote

from shared.calls import Deadline, call, call_with_retries
from shared.config import load_data
from shared.db import connect, transaction
from shared.service import HttpError, Service, main

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (request_id TEXT PRIMARY KEY, kind TEXT, state TEXT, question_chars INTEGER,
    response TEXT, idempotency_key TEXT, created_t REAL, finished_t REAL);
CREATE TABLE IF NOT EXISTS idempotency_keys (key TEXT PRIMARY KEY, body_sha256 TEXT, state TEXT, request_id TEXT,
    status INTEGER, response TEXT, created_t REAL);
CREATE TABLE IF NOT EXISTS cases (case_id TEXT PRIMARY KEY, customer TEXT, invoice TEXT, amount_cents INTEGER,
    charges TEXT, approved_by TEXT, state TEXT, decision_charge TEXT, decision_amount INTEGER, refund_key TEXT,
    refund_id TEXT, updated_t REAL);
CREATE TABLE IF NOT EXISTS decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, request_id TEXT,
    charge_id TEXT, amount_cents INTEGER, t REAL);
CREATE TABLE IF NOT EXISTS refund_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, request_id TEXT,
    attempt INTEGER, idempotency_key TEXT, charge_id TEXT, outcome TEXT, error_category TEXT, status INTEGER,
    replayed INTEGER, refund_id TEXT, t REAL);
"""

POLICIES = ("safe", "lookup_only", "naive", "key_per_attempt", "redecide")
STABLE_KEY_POLICIES = ("safe", "lookup_only")

ASK_MESSAGES = {
    "degraded": "I can't write an answer right now. These help-center articles match your question:",
    "retrieval_unavailable": "I can't search the help center right now, so I've passed your question to a person.",
    "no_sources": "I couldn't find this in the help center, so I've passed your question to a person.",
}
REFUND_MESSAGES = {
    "refunded": "Your refund of ${amount:.2f} for {charge} has been issued.",
    "rejected": "The payment system declined the refund, so I've passed your case to a person.",
    "not_sent": "The refund hasn't been sent: the payment system can't be reached. A person will follow up.",
    "outcome_unknown": "I'm confirming the refund with the payment system and will update you as soon as I know. "
    "Please don't request it again.",
}


def body_sha256(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def classify_refund(result):
    """ok | rejected (payments said no) | not_reached (nothing was listening) | unknown (it may have happened)."""
    if result.ok:
        return "ok"
    if result.category == "http_4xx":
        return "rejected"
    if result.category == "connection_refused":
        return "not_reached"
    return "unknown"


class AppService(Service):
    name = "app"

    def __init__(self, config, data_dir, log_path=None, echo=False, urls=None):
        super().__init__(config, data_dir, log_path, echo, urls)
        self.cfg = config["app"]
        self.db_path = str(Path(self.data_dir) / "app.db")
        with connect(self.db_path) as db:
            db.executescript(SCHEMA)
        with transaction(self.db_path) as db:
            for c in load_data("billing.json")["cases"]:
                db.execute(
                    "INSERT OR IGNORE INTO cases (case_id, customer, invoice, amount_cents, charges, approved_by,"
                    " state, updated_t) VALUES (?, ?, ?, ?, ?, ?, 'approved', ?)",
                    (
                        c["case_id"],
                        c["customer"],
                        c["invoice"],
                        c["amount_cents"],
                        json.dumps(c["charges"]),
                        c["approved_by"],
                        time.time(),
                    ),
                )

    def routes(self):
        return [
            ("POST", "/ask", "ask", self.ask),
            ("GET", "/requests/(?P<request_id>[A-Za-z0-9_.:-]+)", "get_request", self.get_request),
            ("POST", "/cases/(?P<case_id>[A-Z0-9-]+)/refund", "refund", self.refund),
            ("POST", "/cases/(?P<case_id>[A-Z0-9-]+)/reconcile", "reconcile", self.reconcile),
            ("GET", "/cases/(?P<case_id>[A-Z0-9-]+)", "get_case", self.get_case),
        ]

    def stats(self):
        with connect(self.db_path) as db:
            states = dict(db.execute("SELECT state, COUNT(*) FROM requests GROUP BY state").fetchall())
            return {
                "requests": sum(states.values()),
                "request_states": states,
                "decisions": db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0],
                "refund_attempts": db.execute("SELECT COUNT(*) FROM refund_attempts").fetchone()[0],
            }

    # --- helpers ----------------------------------------------------------------------------------------------
    def _new_request_id(self, req):
        return req.request_id if req.request_id != "-" else "req-" + uuid.uuid4().hex[:12]

    def _retrying(self, dependency, op, request_id, deadline, method, path, body=None):
        policy = self.cfg["dependencies"][dependency]
        url = self.urls[dependency]
        results, stopped = call_with_retries(
            lambda n, timeout: call(url, method, path, body, timeout=timeout, request_id=request_id, attempt=n),
            policy,
            deadline,
            log=self.log,
            dependency=dependency,
            op=op,
            request_id=request_id,
            min_attempt_s=self.cfg["min_attempt_s"],
        )
        summary = {
            "dependency": dependency,
            "op": op,
            "attempts": len(results),
            "categories": [r.category or "ok" for r in results],
            "outcome": "ok" if results and results[-1].ok else "failed",
            "stopped_by_deadline": stopped,
        }
        return (results[-1] if results else None), summary

    # --- /ask -------------------------------------------------------------------------------------------------
    def ask(self, req):
        question = req.body.get("question")
        if not isinstance(question, str) or not question.strip() or len(question) > 2000:
            raise HttpError(400, "question_required")
        request_id = self._new_request_id(req)
        key = req.headers.get("Idempotency-Key")
        refused = self._admit(key, body_sha256(req.body), request_id, len(question))
        if refused is not None:
            req.log_extra.update(idempotency_key=key, outcome=refused[1].get("error", "replayed"))
            return refused
        try:
            t0 = time.monotonic()
            self.log(
                "request.received", request_id=request_id, kind="ask", question_chars=len(question), idempotency_key=key
            )
            response = self._answer(request_id, question, Deadline(self.cfg["ask_deadline_s"]))
            response["duration_ms"] = round((time.monotonic() - t0) * 1000, 1)
            with transaction(self.db_path) as db:
                db.execute(
                    "UPDATE requests SET state = ?, response = ?, finished_t = ? WHERE request_id = ?",
                    (response["state"], json.dumps(response), time.time(), request_id),
                )
                if key:
                    db.execute(
                        "UPDATE idempotency_keys SET state = 'done', status = 200, response = ? WHERE key = ?",
                        (json.dumps(response), key),
                    )
        except BaseException:
            with transaction(self.db_path) as db:
                # the request ends failed, not received forever (ADDENDUM-2, B2), and a later repeat may run
                db.execute(
                    "UPDATE requests SET state = 'failed', finished_t = ? WHERE request_id = ?",
                    (time.time(), request_id),
                )
                if key:
                    db.execute("DELETE FROM idempotency_keys WHERE key = ? AND state = 'in_progress'", (key,))
            raise
        self.log(
            "request.completed",
            request_id=request_id,
            kind="ask",
            state=response["state"],
            duration_ms=response["duration_ms"],
            answer_chars=len(response.get("answer", "")),
        )
        req.log_extra.update(state=response["state"], idempotency_key=key)
        return 200, response, {"X-Request-Id": request_id}

    def _admit(self, key, digest, request_id, question_chars):
        """Admit a new request, or say why not: in one transaction, so nothing is half claimed (ADDENDUM-1, A2).

        1. A repeat of a known key is answered as a repeat, whatever its request id.
        2. A request id already used is refused (409 request_id_in_use), and nothing is claimed.
        3. Otherwise the key (if any) and the request row are written together.
        """
        with transaction(self.db_path) as db:
            row = db.execute("SELECT * FROM idempotency_keys WHERE key = ?", (key,)).fetchone() if key else None
            taken = row is None and db.execute("SELECT 1 FROM requests WHERE request_id = ?", (request_id,)).fetchone()
            if row is None and not taken:
                if key:
                    db.execute(
                        "INSERT INTO idempotency_keys VALUES (?, ?, 'in_progress', ?, NULL, NULL, ?)",
                        (key, digest, request_id, time.time()),
                    )
                db.execute(
                    "INSERT INTO requests VALUES (?, 'ask', 'received', ?, NULL, ?, ?, NULL)",
                    (request_id, question_chars, key, time.time()),
                )
                return None
        if taken:
            self.log("request.refused", request_id=request_id, outcome="request_id_in_use")
            return 409, {"error": "request_id_in_use", "request_id": request_id}, {}
        if row["body_sha256"] != digest:
            self.log("idempotency.repeat", request_id=row["request_id"], idempotency_key=key, outcome="key_reused")
            raise HttpError(422, "idempotency_key_reused", request_id=row["request_id"])
        if row["state"] == "in_progress":
            self.log("idempotency.repeat", request_id=row["request_id"], idempotency_key=key, outcome="in_progress")
            return (
                409,
                {"error": "in_progress", "request_id": row["request_id"]},
                {"Retry-After": self.cfg["idempotency_retry_after_s"], "X-Request-Id": row["request_id"]},
            )
        self.log("idempotency.repeat", request_id=row["request_id"], idempotency_key=key, outcome="replayed")
        return (
            row["status"],
            json.loads(row["response"]),
            {"Idempotent-Replayed": "true", "X-Request-Id": row["request_id"]},
        )

    def _answer(self, request_id, question, deadline):
        deps = []
        found, summary = self._retrying(
            "retrieval",
            "search",
            request_id,
            deadline,
            "POST",
            "/search",
            {"query": question, "k": self.cfg["search_k"]},
        )
        deps.append(summary)
        if found is None or not found.ok:
            return {
                "request_id": request_id,
                "state": "handed_over",
                "reason": "retrieval_unavailable",
                "message": ASK_MESSAGES["retrieval_unavailable"],
                "sources": [],
                "dependencies": deps,
            }
        hits, index_version = found.body.get("results", []), found.body.get("index_version")
        sources = [{"article_id": h["article_id"], "version": h["version"], "title": h["title"]} for h in hits]
        if not hits:
            return {
                "request_id": request_id,
                "state": "handed_over",
                "reason": "no_sources",
                "message": ASK_MESSAGES["no_sources"],
                "sources": [],
                "index_version": index_version,
                "dependencies": deps,
            }
        drafted, summary = self._retrying(
            "model", "generate", request_id, deadline, "POST", "/generate", {"question": question, "sources": hits}
        )
        deps.append(summary)
        if drafted is None or not drafted.ok:
            return {
                "request_id": request_id,
                "state": "degraded",
                "reason": "model_unavailable",
                "message": ASK_MESSAGES["degraded"],
                "sources": sources,
                "index_version": index_version,
                "dependencies": deps,
            }
        return {
            "request_id": request_id,
            "state": "answered",
            "answer": drafted.body["text"],
            "cited": drafted.body["source"],
            "sources": sources,
            "index_version": index_version,
            "dependencies": deps,
        }

    def get_request(self, req, request_id):
        with connect(self.db_path) as db:
            row = db.execute("SELECT * FROM requests WHERE request_id = ?", (request_id,)).fetchone()
        if row is None:
            raise HttpError(404, "unknown_request")
        out = dict(row)
        out["response"] = json.loads(out["response"]) if out["response"] else None
        return 200, out

    # --- refunds ----------------------------------------------------------------------------------------------
    def _case(self, case_id):
        with connect(self.db_path) as db:
            row = db.execute("SELECT * FROM cases WHERE case_id = ?", (case_id,)).fetchone()
        if row is None:
            raise HttpError(404, "unknown_case")
        case = dict(row)
        case["charges"] = json.loads(case["charges"])
        return case

    def _set_case(self, case_id, **fields):
        fields["updated_t"] = time.time()
        sets = ", ".join(f"{k} = ?" for k in fields)
        with transaction(self.db_path) as db:
            db.execute(f"UPDATE cases SET {sets} WHERE case_id = ?", (*fields.values(), case_id))

    def _decide(self, request_id, case, deadline, claim=True):
        """Ask the model which charge to refund, check the answer against the case, and record it.

        With claim=True, recording is a claim (ADDENDUM-1, A1): the write succeeds only if no decision is recorded
        yet. A request that loses the race uses the recorded decision and discards its own. Only the anti-pattern
        policy redecide records unconditionally, to show what re-deciding does.
        """
        result, _ = self._retrying(
            "model",
            "decide",
            request_id,
            deadline,
            "POST",
            "/decide",
            {"case_id": case["case_id"], "charges": case["charges"], "amount_cents": case["amount_cents"]},
        )
        if result is None or not result.ok:
            return None
        charge, amount = result.body.get("charge_id"), result.body.get("amount_cents")
        if charge not in case["charges"] or amount != case["amount_cents"]:
            self.log("decision.rejected", request_id=request_id, case_id=case["case_id"], charge_id=charge)
            return None
        with transaction(self.db_path) as db:
            won = db.execute(
                "UPDATE cases SET decision_charge = ?, decision_amount = ?, state = 'decided', updated_t = ? "
                "WHERE case_id = ?" + (" AND decision_charge IS NULL" if claim else ""),
                (charge, amount, time.time(), case["case_id"]),
            ).rowcount
            if won:
                db.execute(
                    "INSERT INTO decisions (case_id, request_id, charge_id, amount_cents, t) VALUES (?, ?, ?, ?, ?)",
                    (case["case_id"], request_id, charge, amount, time.time()),
                )
            else:
                held = db.execute(
                    "SELECT decision_charge, decision_amount FROM cases WHERE case_id = ?", (case["case_id"],)
                ).fetchone()
        if not won:
            self.log(
                "decision.discarded",
                request_id=request_id,
                case_id=case["case_id"],
                charge_id=charge,
                recorded_charge_id=held["decision_charge"],
            )
            return {"charge_id": held["decision_charge"], "amount_cents": held["decision_amount"]}
        self.log("decision.recorded", request_id=request_id, case_id=case["case_id"], charge_id=charge)
        return {"charge_id": charge, "amount_cents": amount}

    def _lookup(self, request_id, key, deadline):
        """Ask payments whether it holds a refund under this key. None if payments couldn't be asked."""
        result, _ = self._retrying(
            "payments", "refund_lookup", request_id, deadline, "GET", f"/refunds?idempotency_key={quote(key, safe='')}"
        )
        if result is None or not result.ok:
            return None
        refunds = result.body.get("refunds", [])
        self.log("refund.lookup", request_id=request_id, idempotency_key=key, found=len(refunds))
        return refunds

    def refund(self, req, case_id):
        policy = req.body.get("policy", "safe")
        if policy not in POLICIES:
            raise HttpError(400, "unknown_policy", policies=list(POLICIES))
        request_id = self._new_request_id(req)
        case = self._case(case_id)
        if case["state"] == "refunded":
            return 200, {
                "request_id": request_id,
                "case_id": case_id,
                "state": "refunded",
                "refund_id": case["refund_id"],
                "already": True,
            }
        deadline = Deadline(self.cfg["refund_deadline_s"])
        t0 = time.monotonic()
        self.log("request.received", request_id=request_id, kind="refund", case_id=case_id, policy=policy)

        # 1. Decide, once. A recorded decision is reused: a lost reply is not a reason to ask the model again.
        decision = None
        if policy != "redecide" and case["decision_charge"]:
            decision = {"charge_id": case["decision_charge"], "amount_cents": case["decision_amount"]}
            self.log("decision.reused", request_id=request_id, case_id=case_id, charge_id=decision["charge_id"])
        if decision is None:
            decision = self._decide(request_id, case, deadline, claim=policy != "redecide")
        if decision is None:
            return 503, {
                "request_id": request_id,
                "case_id": case_id,
                "state": self._case(case_id)["state"],
                "error": "decision_unavailable",
            }

        # 2. Act, with the policy's keys and retries.
        stable_key = f"{case_id}:refund"
        policy_cfg = self.cfg["dependencies"]["payments"]
        attempts, key = [], None
        for n in range(1, policy_cfg["attempts"] + 1):
            remaining = deadline.remaining()
            if remaining < self.cfg["min_attempt_s"]:
                self.log(
                    "dependency.skipped",
                    request_id=request_id,
                    dependency="payments",
                    op="refund",
                    attempt=n,
                    error_category="deadline_exceeded",
                )
                break
            if policy == "redecide" and n > 1:
                decision = self._decide(request_id, case, deadline, claim=False) or decision
            key = {
                "safe": stable_key,
                "lookup_only": stable_key,
                "naive": None,
                "key_per_attempt": f"{case_id}:{uuid.uuid4().hex[:8]}",
                "redecide": f"{case_id}:{decision['charge_id']}",
            }[policy]
            result = call(
                self.urls["payments"],
                "POST",
                "/refunds",
                {"charge_id": decision["charge_id"], "amount_cents": decision["amount_cents"]},
                timeout=min(policy_cfg["timeout_s"], deadline.remaining()),
                request_id=request_id,
                attempt=n,
                headers={"Idempotency-Key": key} if key else None,
            )
            outcome = classify_refund(result)
            body = result.body or {}
            attempt = {
                "attempt": n,
                "idempotency_key": key,
                "charge_id": decision["charge_id"],
                "outcome": outcome,
                "error_category": result.category,
                "status": result.status,
                "replayed": body.get("replayed"),
                "refund_id": body.get("refund_id"),
                "error": body.get("error"),
            }
            attempts.append(attempt)
            with transaction(self.db_path) as db:
                db.execute(
                    "INSERT INTO refund_attempts (case_id, request_id, attempt, idempotency_key, charge_id,"
                    " outcome, error_category, status, replayed, refund_id, t) VALUES"
                    " (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        case_id,
                        request_id,
                        n,
                        key,
                        decision["charge_id"],
                        outcome,
                        result.category,
                        result.status,
                        attempt["replayed"],
                        attempt["refund_id"],
                        time.time(),
                    ),
                )
            self.log(
                "dependency.call",
                request_id=request_id,
                dependency="payments",
                op="refund",
                attempt=n,
                duration_ms=round(result.duration_s * 1000, 1),
                outcome=outcome,
                error_category=result.category,
                status=result.status,
                reached=result.reached,
                idempotency_key=key,
                replayed=attempt["replayed"],
            )
            if outcome in ("ok", "rejected") or policy == "lookup_only" or n == policy_cfg["attempts"]:
                break
            backoff = policy_cfg["backoff_s"][min(n - 1, len(policy_cfg["backoff_s"]) - 1)]
            self.log(
                "retry.backoff",
                request_id=request_id,
                dependency="payments",
                op="refund",
                attempt=n,
                backoff_ms=round(backoff * 1000, 1),
            )
            time.sleep(max(0.0, min(backoff, deadline.remaining())))

        # 3. Conclude only what the attempts show.
        last = attempts[-1] if attempts else None
        refund_id, resolved_by = None, None
        if last and last["outcome"] == "ok":
            state, refund_id, resolved_by = "refunded", last["refund_id"], "reply"
        elif last and last["outcome"] == "rejected":
            state = "rejected"
        elif attempts and all(a["outcome"] == "not_reached" for a in attempts):
            state = "not_sent"
        else:
            state = "outcome_unknown"
            if policy in STABLE_KEY_POLICIES:
                held = self._lookup(request_id, stable_key, deadline)
                if held:
                    state, refund_id, resolved_by = "refunded", held[0]["refund_id"], "lookup"
        refund_key = stable_key if policy in STABLE_KEY_POLICIES else key
        self._set_case(case_id, state=state, refund_key=refund_key, refund_id=refund_id)
        self.log(
            "request.completed",
            request_id=request_id,
            kind="refund",
            case_id=case_id,
            state=state,
            policy=policy,
            attempts=len(attempts),
            resolved_by=resolved_by,
            duration_ms=round((time.monotonic() - t0) * 1000, 1),
        )
        req.log_extra.update(state=state, case_id=case_id)
        message = REFUND_MESSAGES[state].format(amount=decision["amount_cents"] / 100, charge=decision["charge_id"])
        return 200, {
            "request_id": request_id,
            "case_id": case_id,
            "state": state,
            "message": message,
            "policy": policy,
            "decision": decision,
            "refund_id": refund_id,
            "resolved_by": resolved_by,
            "attempts": attempts,
            "duration_ms": round((time.monotonic() - t0) * 1000, 1),
        }

    def reconcile(self, req, case_id):
        request_id = self._new_request_id(req)
        case = self._case(case_id)
        if case["state"] != "outcome_unknown":
            return 200, {"request_id": request_id, "case_id": case_id, "state": case["state"], "changed": False}
        if not case["refund_key"]:
            raise HttpError(409, "no_key_to_look_up", detail="the refund was sent without an idempotency key")
        held = self._lookup(request_id, case["refund_key"], Deadline(self.cfg["refund_deadline_s"]))
        if held:
            self._set_case(case_id, state="refunded", refund_id=held[0]["refund_id"])
            self.log(
                "refund.reconciled",
                request_id=request_id,
                case_id=case_id,
                state="refunded",
                refund_id=held[0]["refund_id"],
            )
            return 200, {
                "request_id": request_id,
                "case_id": case_id,
                "state": "refunded",
                "refund_id": held[0]["refund_id"],
                "changed": True,
            }
        self.log(
            "refund.reconciled",
            request_id=request_id,
            case_id=case_id,
            state="outcome_unknown",
            found=None if held is None else 0,
        )
        return 200, {
            "request_id": request_id,
            "case_id": case_id,
            "state": "outcome_unknown",
            "changed": False,
            "payments_reachable": held is not None,
        }

    def get_case(self, req, case_id):
        case = self._case(case_id)
        with connect(self.db_path) as db:
            case["decisions"] = [
                dict(r)
                for r in db.execute(
                    "SELECT request_id, charge_id, amount_cents, t FROM decisions WHERE case_id = ? ORDER BY id",
                    (case_id,),
                )
            ]
            case["attempts"] = [
                dict(r) for r in db.execute("SELECT * FROM refund_attempts WHERE case_id = ? ORDER BY id", (case_id,))
            ]
        return 200, case


if __name__ == "__main__":
    main(AppService)
