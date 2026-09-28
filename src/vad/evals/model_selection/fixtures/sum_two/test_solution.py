import sys
from pathlib import Path

# The hardened runner (vad.verify.runner) uses --import-mode=importlib, which never
# prepends a test's own directory to sys.path -- do it explicitly so `solution` (a
# plain sibling module, not a package) is importable regardless of runner/cwd.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solution import add  # noqa: E402


def test_add():
    assert add(2, 3) == 5  # noqa: S101
    assert add(-1, 1) == 0  # noqa: S101
