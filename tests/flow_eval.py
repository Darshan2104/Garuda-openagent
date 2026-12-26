"""The flow-authoring eval's modules (``evals/flow-authoring``), for tests."""

import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parents[1] / "evals" / "flow-authoring"
if str(EVAL) not in sys.path:
    sys.path.insert(0, str(EVAL))

import cases  # noqa: E402, F401
import grade  # noqa: E402, F401
