"""W6e: configuration read once, when the worker imports this module (outside the sandbox's view).

The workflow module imports it with imports_passed_through(), so the value is whatever the file said
when this worker process started. A deploy that changes the file changes the value on replay.
"""

import os
from pathlib import Path

_path = os.environ.get("LRW_PROMPT_FILE")
PROMPT_VERSION = Path(_path).read_text().strip() if _path else "summary-v3"
