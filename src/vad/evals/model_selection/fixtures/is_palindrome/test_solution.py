import sys
from pathlib import Path

# The hardened runner (vad.verify.runner) uses --import-mode=importlib, which never
# prepends a test's own directory to sys.path -- do it explicitly so `solution` (a
# plain sibling module, not a package) is importable regardless of runner/cwd.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from solution import is_palindrome  # noqa: E402


def test_is_palindrome():
    assert is_palindrome("racecar") is True  # noqa: S101
    assert is_palindrome("hello") is False  # noqa: S101
