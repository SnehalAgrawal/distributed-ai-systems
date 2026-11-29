"""The model service: a scripted stand-in for a hosted model. It runs no inference.

What it keeps from a real provider, because the demo needs it:
- it is slow (a fixed generation time) and runs on someone else's capacity (`capacity` slots; extra requests wait);
- it doesn't stop working when the caller leaves: a generation runs to the end, and the service only finds out
  the caller is gone when it tries to reply (logged as client_gone);
- the same request doesn't always produce the same output: two wordings alternate with each generation it serves.
  That alternation is a script standing in for sampling, not a measurement of how often real outputs differ.

POST /generate {"question", "sources": [{"article_id", "version", "title", "body"}]}
    -> {"text", "source": {"article_id", "version"}, "sample"}
POST /decide   {"case_id", "charges": [...], "amount_cents"} -> {"charge_id", "amount_cents", "sample"}
"""

import threading
import time

from shared.service import HttpError, Service, main
from shared.text import sentences, terms

WORDINGS = ["According to “{title}”: {sentence}", "The help-center article “{title}” says: {sentence}"]


class ModelService(Service):
    name = "model"
    settings_types = {"decision_script": list}

    def __init__(self, config, data_dir, log_path=None, echo=False, urls=None):
        super().__init__(config, data_dir, log_path, echo, urls)
        cfg = config["model"]
        self.capacity = cfg["capacity"]
        self._slots = threading.Semaphore(self.capacity)
        self._lock = threading.Lock()
        self.in_use = 0
        self.waiting = 0
        self.samples = 0  # generations served so far (drives the alternating wording)
        self.decisions = 0  # decisions served so far (drives the decision script)
        self.served = {"generate": 0, "decide": 0}
        self.settings = {"decision_script": []}

    def routes(self):
        return [("POST", "/generate", "generate", self.generate), ("POST", "/decide", "decide", self.decide)]

    def stats(self):
        with self._lock:
            return {
                "capacity": self.capacity,
                "in_use": self.in_use,
                "waiting": self.waiting,
                "served": dict(self.served),
            }

    def on_settings_changed(self, changed):
        if "decision_script" in changed:
            with self._lock:
                self.decisions = 0  # a new script starts from its first entry

    def _hold_slot(self, req, seconds):
        """Wait for a capacity slot, hold it for `seconds`, and record the wait and the work in the log line."""
        t0 = time.monotonic()
        with self._lock:
            self.waiting += 1
        self._slots.acquire()
        t1 = time.monotonic()
        with self._lock:
            self.waiting -= 1
            self.in_use += 1
        try:
            time.sleep(seconds)
        finally:
            with self._lock:
                self.in_use -= 1
            self._slots.release()
        req.log_extra.update(queue_wait_ms=round((t1 - t0) * 1000, 1), work_ms=round((time.monotonic() - t1) * 1000, 1))

    def generate(self, req):
        question, sources = req.body.get("question"), req.body.get("sources")
        if not isinstance(question, str) or not question.strip() or not isinstance(sources, list) or not sources:
            raise HttpError(400, "question_and_sources_required")
        seconds = self.config["model"]["generate_s"]
        if req.fault and req.fault["mode"] == "slow":
            seconds = req.fault["seconds"]
        self._hold_slot(req, seconds)
        with self._lock:
            self.samples += 1
            sample = self.samples
            self.served["generate"] += 1
        top = sources[0]
        wanted = set(terms(question))
        best = max(sentences(top["body"]), key=lambda s: len(wanted & set(terms(s))))  # first wins a tie
        text = WORDINGS[(sample - 1) % len(WORDINGS)].format(title=top["title"], sentence=best)
        req.log_extra.update(
            sample=sample,
            prompt_chars=len(question) + sum(len(s.get("body", "")) for s in sources),
            output_chars=len(text),
        )
        return 200, {
            "text": text,
            "source": {"article_id": top["article_id"], "version": top["version"]},
            "sample": sample,
        }

    def decide(self, req):
        charges, amount = req.body.get("charges"), req.body.get("amount_cents")
        if not isinstance(charges, list) or not charges or not isinstance(amount, int):
            raise HttpError(400, "charges_and_amount_required")
        self._hold_slot(req, self.config["model"]["decide_s"])
        with self._lock:
            script = self.settings["decision_script"]
            index = self.decisions
            self.decisions += 1
            self.served["decide"] += 1
        charge = script[index] if index < len(script) else self.config["model"]["default_decision"]
        req.log_extra.update(sample=index + 1, decision=charge)
        return 200, {"charge_id": charge, "amount_cents": amount, "sample": index + 1}


if __name__ == "__main__":
    main(ModelService)
