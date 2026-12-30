# SPDX-License-Identifier: Apache-2.0
"""Decision tables and standalone journal fixtures for the optional qualification."""

from collections.abc import Callable, Iterator
from itertools import product
from pathlib import Path
from typing import Literal, NamedTuple, override

from gitfanout import retire


class Decision(NamedTuple):
    function: Literal["AcceptBatch", "AcceptResult"]
    args: tuple[str | bool | int, ...]

    @override
    def __str__(self) -> str:
        literals = [str(arg).lower() if isinstance(arg, bool) else str(arg) for arg in self.args]
        return f"{self.function}({', '.join(literals)})"

    def row(self, resolve: Callable[[str], int]) -> bytes:
        kind = 1 if self.function == "AcceptBatch" else 2
        values = [resolve(arg) if isinstance(arg, str) else int(arg) for arg in self.args]
        if any(not 0 <= value <= 0xFFFF_FFFF for value in values):
            raise ValueError("journal input exceeds u32")
        return (" ".join(map(str, [kind, *values])) + "\n").encode("ascii")


MAXIMUM = 2**32 - 1
COUNTS = (0, 1, MAXIMUM - 1, MAXIMUM)
PHASES = (0, 1, 2, 3, 4, 5, 6, MAXIMUM)
DISPOSITIONS = (0, 1, 2, 3, MAXIMUM)
FLAGS = (False, True)


def matrix() -> Iterator[tuple[Decision, bool]]:
    """List the legal phases for each population, independently of the production reader."""
    for workers, results, known in product(COUNTS, repeat=3):
        for agreed in FLAGS:
            legal: set[int] = set()
            if results == known:
                if results == 0:
                    legal.update((1, 2, 3))
                if agreed and results <= workers:
                    legal.add(4)
                if agreed and results == workers:
                    legal.add(5)
            for phase in PHASES:
                yield (
                    Decision("AcceptBatch", (phase, agreed, workers, results, known)),
                    phase in legal,
                )

    # Enumerate allowed ownership, disposition and commit-presence combinations.
    allowed = {(True, 1, True), (False, 2, False), (False, 2, True)}
    for owned, path, branch, valid in product(FLAGS, repeat=4):
        for code in DISPOSITIONS:
            call = Decision("AcceptResult", (owned, code, path, branch, valid))
            yield call, path and branch and (owned, code, valid) in allowed


def check_matrix(evaluate: Callable[[Decision], object], native: dict[bytes, bool]) -> None:
    """Require the evaluator and the exact numeric inputs queued for native replay to agree."""
    expected: dict[bytes, bool] = {}
    for call, verdict in matrix():
        if evaluate(call) is not verdict:
            raise ValueError(f"decision table expects {verdict} for {call}")
        tag = {"AcceptBatch": "1", "AcceptResult": "2"}[call.function]
        row = (tag + "".join(f" {int(arg)}" for arg in call.args) + "\n").encode("ascii")
        if row in expected:
            raise ValueError(f"duplicated qualification case {call}")
        expected[row] = verdict
    total = len(PHASES) * len(FLAGS) * len(COUNTS) ** 3 + len(DISPOSITIONS) * len(FLAGS) ** 4
    if len(expected) != total or native != expected:
        raise ValueError("native replay does not cover the independent decision table")
    print(f"Decision table matched {total} calls ({sum(expected.values())} accepted).")


def mixed_journals(root: Path) -> Iterator[tuple[str, bool, dict[str, object]]]:
    """Exercise a branch-owned lane and a detached host lane through real journal field shapes."""
    revision = "e" * 64
    owned = str(root / ".worktrees" / "worker")
    host = str(root / "external")
    lanes = [
        retire.record_dict(
            retire.LaneRecord(
                path,
                "a" * 64,
                branch,
                managed,
                name,
                path,
                str(root),
                str(root / ".git" / "worktrees" / name),
            )
        )
        for name, path, branch, managed in (
            ("worker", owned, "work/worker", True),
            ("external", host, None, False),
        )
    ]
    base: dict[str, object] = {
        "version": 1,
        "policy": "gitfanout",
        "batch": "sample",
        "branch": "main",
        "base": "b" * 64,
        "check": ["never-execute"],
        "deferred": [],
        "root": str(root),
        "lanes": lanes,
        "status": "complete",
        "changed_paths": ["source"],
        "revision": revision,
        "validated_revision": revision,
    }
    removed = {
        "path": owned,
        "branch": "work/worker",
        "status": "retired",
        "archive": str(root / "retained"),
        "revision": revision,
        "retained": [],
        "native": {},
    }
    kept = {"path": host, "branch": None, "status": "retained-host-managed"}
    full = {owned: removed, host: kept}
    yield "complete", True, {**base, "retired": full}
    yield "interrupted", True, {**base, "status": "retiring", "retired": {owned: removed}}
    yield "missing host", False, {**base, "retired": {owned: removed}}
    yield "wrong revision", False, {**base, "validated_revision": "f" * 64, "retired": full}
    yield "unknown key", False, {**base, "retired": {owned: removed, "other": kept}}
    yield (
        "missing detached branch",
        False,
        {**base, "retired": {owned: removed, host: {"path": host, "status": kept["status"]}}},
    )
    yield (
        "host removed",
        False,
        {**base, "retired": {**full, host: {**kept, "status": "retired", "revision": revision}}},
    )
    yield (
        "worker retained",
        False,
        {**base, "retired": {**full, owned: {**removed, "status": "retained-host-managed"}}},
    )
    yield (
        "bad worker commit",
        False,
        {**base, "retired": {**full, owned: {**removed, "revision": "invalid"}}},
    )
