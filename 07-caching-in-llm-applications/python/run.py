"""Run C1-C6 into runs/<UTC timestamp>/ and check the results.

python run.py                      every scenario, C6 under the shared Ollama lock (a reportable run once the code is frozen)
python run.py --no-lock            the same, without the lock (a machine where nothing else uses Ollama)
python run.py --skip-c6            development: C1-C5 only (not reportable)
python run.py --negative-control   both negative controls; the report must FAIL and the run exit 1
"""

import datetime
import hashlib
import json
import platform
import re
import sys

import freeze
import ollama_lock
import scenarios
import semantic
from common import CONFIG, DEMO
from report import report

EXPECTED_LOG = {"POST /api/embed": 5, "GET /api/tags": 1, "GET /api/version": 1}


def run_c6(use_lock, negative):
    sem = semantic.SEM
    iso = {"lock": use_lock}
    if use_lock:
        iso["waited_for_quiet_s"] = ollama_lock.wait_quiet(CONFIG["c6"]["lock"]["quiet_s"])
        iso["waited_for_lock_s"] = ollama_lock.acquire("C6 embeddings, 4 /api/embed calls + unload")
    try:
        iso["other_clients_at_start"] = len(ollama_lock.clients())
        offset = ollama_lock.log_size()
        info = semantic.model_info()
        configs, digests = {}, {}
        for name, prefix in CONFIG["c6"]["configs"].items():
            vs = semantic.embed([prefix + s["question"] for s in sem["stored"]])
            vq = semantic.embed([prefix + q["text"] for q in sem["queries"]])
            sims = semantic.similarities(vs, vq)
            if negative:  # negative control (b): labels ignored, every hit counted correct
                for q in sem["queries"]:
                    q["correct"] = list(sims[q["id"]])
            digests[name] = {
                "vectors_sha256": semantic.vectors_digest(vs + vq),
                "similarities_sha256": hashlib.sha256(json.dumps(sims, sort_keys=True).encode()).hexdigest(),
                "dimensions": len(vs[0]),
                "norms_min_max": [
                    round(min(sum(x * x for x in v) ** 0.5 for v in vs + vq), 6),
                    round(max(sum(x * x for x in v) ** 0.5 for v in vs + vq), 6),
                ],
            }
            configs[name] = {**semantic.analyse(sims), "similarities": sims}
        semantic.unload()
        lines = ollama_lock.log_lines_since(offset)
        counts = {}
        for line in lines:
            m = re.search(r'\|\s+(GET|POST|HEAD|DELETE)\s+"([^"]+)"', line)
            if m:
                k = f"{m.group(1)} {m.group(2)}"
                counts[k] = counts.get(k, 0) + 1
        iso["server_log_requests"] = counts
        iso["other_clients_at_end"] = len(ollama_lock.clients())
        iso["valid"] = counts == EXPECTED_LOG
        iso["summary"] = (
            f"server log during the run {counts}; expected {EXPECTED_LOG}; {'matches' if iso['valid'] else 'MISMATCH'}"
        )
    finally:
        if use_lock:
            ollama_lock.release()
    return {
        "model": info,
        "digests": digests,
        "configs": configs,
        "primary": CONFIG["c6"]["primary_config"],
        "isolation": iso,
    }


def main():
    args = set(sys.argv[1:])
    negative = "--negative-control" in args
    problems, code_frozen = freeze.check()
    if problems:
        sys.exit("refusing to run: " + "; ".join(problems))
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    rdir = DEMO / "runs" / stamp
    rdir.mkdir(parents=True)
    results = {}
    for name in ("c1", "c2", "c3", "c4", "c5"):
        print(f"{name} ...", flush=True)
        if name == "c3" and negative:  # negative control (c): the run-scope eviction turned off
            scenarios.EVICT_ON_OWN_WRITE = False
            results[name] = scenarios.c3()
            scenarios.EVICT_ON_OWN_WRITE = True
        elif name == "c2" and negative:  # negative control (a): 'full' served by the key without the user
            original = scenarios.c2_day
            scenarios.c2_day = lambda d, _o=original: _o("no_user" if d == "full" else d)
            results[name] = scenarios.c2()
            scenarios.c2_day = original
        else:
            results[name] = getattr(scenarios, name)()
    if "--skip-c6" not in args:
        print("c6 ... (waits for a quiet Ollama, then takes the shared lock)", flush=True)
        results["c6"] = run_c6("--no-lock" not in args, negative)
    results["environment"] = {
        "python": platform.python_version(),
        "macos": platform.mac_ver()[0],
        "started_utc": stamp,
        "finished_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
    }
    (rdir / "results.json").write_text(json.dumps(results, indent=1, sort_keys=True) + "\n")
    text, failed = report(results)
    valid = "c6" in results and results["c6"]["isolation"]["valid"]
    kind = (
        "NEGATIVE CONTROL"
        if negative
        else "reportable (code frozen, all scenarios, isolation matched)"
        if code_frozen and valid
        else "development run"
        if not code_frozen or "--skip-c6" in args
        else "INVALID (isolation mismatch)"
    )
    header = f"run {stamp}; {kind}\n\n"
    (rdir / ("negative-control.txt" if negative else "report.txt")).write_text(header + text)
    print(header + text)
    if failed:
        print(f"{len(failed)} check(s) failed: {', '.join(failed)}")
    sys.exit(1 if failed or (code_frozen and "--skip-c6" not in args and not valid and not negative) else 0)


if __name__ == "__main__":
    main()
