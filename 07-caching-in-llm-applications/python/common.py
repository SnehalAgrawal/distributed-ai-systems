"""Shared paths and fixtures."""

import json
from pathlib import Path

DEMO = Path(__file__).resolve().parent.parent
DATA = DEMO / "data"


def load(name):
    return json.loads((DATA / name).read_text())


CONFIG = load("config.json")
WORLD = load("world.json")
