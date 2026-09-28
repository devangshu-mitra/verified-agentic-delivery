"""The fixed, small task set the build.model rig runs against every candidate model.

Each task is a tiny fixture directory (`fixtures/<name>/`) with a starter file to edit
and a locked oracle test the model must never touch. The model is asked to respond
with JSON of the shape ``{"files": {"<path>": "<new file contents>"}}`` -- a full-file
reply rather than a unified diff, so the rig needs no diff-apply logic of its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

FIXTURES_DIR = Path(__file__).with_name("fixtures")

RESPONSE_FORMAT_NOTE = (
    'Respond with JSON only, of the exact shape {"files": {"<path>": "<full file contents>"}}. '
    "No prose, no markdown fences. Only include files you are changing."
)


@dataclass(frozen=True)
class Task:
    id: str
    prompt: str
    fixture_dir: Path
    locked_files: tuple[str, ...]
    expected_ids: tuple[str, ...]


def _task(task_id: str, prompt: str, test_name: str) -> Task:
    # The task id is embedded in the prompt itself (not just the id field) so that a
    # dry-run/test double can key its canned response off the prompt text alone.
    return Task(
        id=task_id,
        prompt=f"[task:{task_id}] {prompt} {RESPONSE_FORMAT_NOTE}",
        fixture_dir=FIXTURES_DIR / task_id,
        locked_files=("test_solution.py",),
        expected_ids=(f"test_solution.py::{test_name}",),
    )


DEFAULT_TASKS: tuple[Task, ...] = (
    _task(
        "sum_two",
        "In solution.py, implement add(a, b) so it returns a + b. Do not modify test_solution.py.",
        "test_add",
    ),
    _task(
        "is_palindrome",
        "In solution.py, implement is_palindrome(s) so it returns True iff s reads the same "
        "backwards. Do not modify test_solution.py.",
        "test_is_palindrome",
    ),
)


def load_default_tasks() -> list[Task]:
    return list(DEFAULT_TASKS)
