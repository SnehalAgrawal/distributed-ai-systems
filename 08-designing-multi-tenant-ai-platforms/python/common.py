"""Shared paths, fixtures, and the text rule retrieval uses (copied from 02's shared/text.py, not imported)."""

import copy
import json
import re
from pathlib import Path

DEMO = Path(__file__).resolve().parent.parent
DATA = DEMO / "data"


def load(name):
    return json.loads((DATA / name).read_text())


CONFIG = load("config.json")
WORLD = load("world.json")
TRAFFIC = load("traffic.json")
SENSITIVITY = load("sensitivity-addendum-1.json")  # post-freeze checks, PROTOCOL-ADDENDUM-1.md
SENSITIVITY_2 = load("sensitivity-addendum-2.json")  # more T3 variants, PROTOCOL-ADDENDUM-2.md
SENSITIVITY_3 = load("sensitivity-addendum-3.json")  # scoped charging and diagnostics, PROTOCOL-ADDENDUM-3.md

STOP = frozenset(
    """a an and are as at be by can do does for from how i if in is it my of on or our the this to was we
what when where which who will with you your much there any long""".split()
)


def terms(text):
    """Lowercase word terms without stop words; a trailing "s" is dropped from words longer than three letters."""
    out = []
    for word in re.findall(r"[a-z0-9$%]+", text.lower()):
        if word in STOP:
            continue
        if len(word) > 3 and word.endswith("s"):
            word = word[:-1]
        out.append(word)
    return out


def world(name):
    """W1, W2 (W1 with globex's data changed) or PC (W1 with acme's cancellation article changed).

    After the freeze (PROTOCOL-ADDENDUM-1.md), also W2_tags_only and W2_unrelated_doc, which change only globex's data.
    """
    if name in SENSITIVITY["worlds"]:
        return sensitivity_world(name)
    w = copy.deepcopy(WORLD["W1"])
    overlay = {"W1": {}, "W2": WORLD["W2_overlay"], "PC": WORLD["positive_control_overlay"]}[name]
    for section, by_tenant in overlay.items():
        if section.startswith("_"):
            continue
        for tenant, value in by_tenant.items():
            w[section][tenant] = copy.deepcopy(value)
    w["canary_tag"] = "G2" if name == "W2" else "G1"
    return w


def sensitivity_world(name):
    spec = SENSITIVITY["worlds"][name]
    w = world("W1")
    if "canary_from" in spec:  # only globex's records are rewritten
        for section in ("help_center", "memory", "invoices", "tickets"):
            text = json.dumps(w[section]["globex"]).replace(spec["canary_from"], spec["canary_to"])
            w[section]["globex"] = json.loads(text)
        w["canary_tag"] = spec["canary_to"].rsplit("-", 1)[1]
    for doc in spec.get("add_help_center_globex", []):
        w["help_center"]["globex"].append(copy.deepcopy(doc))
    return w
