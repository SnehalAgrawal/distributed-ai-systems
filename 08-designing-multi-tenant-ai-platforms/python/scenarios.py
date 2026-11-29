"""T1-T3. Each returns a JSON-serializable dict; report.py compares it with data/predictions.json."""

import json

import inference_t2
import noisy_t3
import platform_t1 as p

NEG = {"a": False, "b": False, "c": False}  # negative controls, set by run.py --negative-control


def t1():
    base_designs = {"retrieval": "no_filter"} if NEG["a"] else {}
    compare_world = "W1" if NEG["b"] else "W2"
    w1 = p.run("W1", base_designs)
    w2 = p.run(compare_world, base_designs)
    pc = p.run("PC", base_designs)
    out = {
        "all_correct": {
            "canaries": p.canaries(w1),
            "canaries_w2": p.canaries(w2),
            "differing_steps": p.differing(w1, w2),
        },
        "positive_control": {"differing_steps": p.differing(w1, pc)},
        "ablations": {},
        "observed_all_correct_w1": w1,
    }
    for path, spec in p.T1["paths"].items():
        for broken in spec["broken"]:
            a = p.run("W1", {path: broken})
            b = p.run(compare_world, {path: broken})
            out["ablations"][f"{path}={broken}"] = {
                "canaries": p.canaries(a),
                "differing_steps": p.differing(a, b),
                "examples": {step: example(a[step], b[step], compare_world) for step in p.differing(a, b)[:2]},
            }
    return out


def show(value):
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


def example(a, b, other):
    """The first observable field that differs (reply, trace or prompt), as text cut to 300 characters."""
    for field in ("reply", "trace", "prompt"):
        if json.dumps(a[field], sort_keys=True) != json.dumps(b[field], sort_keys=True):
            return {"field": field, "W1": show(a[field])[:300], other: show(b[field])[:300]}
    return {}


def t2():
    return inference_t2.sweep()


def t3():
    return noisy_t3.run_all(remove_lane_reservation=NEG["c"])
