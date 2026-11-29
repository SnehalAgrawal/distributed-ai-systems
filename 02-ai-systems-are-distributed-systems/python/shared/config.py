"""Where the demo's files are, and how to read its configuration. Nothing here is global state: every service and
script loads the configuration once and passes what it needs explicitly."""

import json
from pathlib import Path

PYTHON_DIR = Path(__file__).resolve().parent.parent
DEMO = PYTHON_DIR.parent
DATA = DEMO / "data"
SERVICES = ["retrieval", "model", "payments", "app"]  # start order; the app starts last and stops first


def load_config(path=None):
    return json.loads(Path(path or DATA / "config.json").read_text())


def load_data(name):
    return json.loads((DATA / name).read_text())


def base_urls(config, profile):
    """The base URL of every service in a port profile ("live", "experiments" or "tests")."""
    return {name: f"http://127.0.0.1:{port}" for name, port in config["ports"][profile].items()}
