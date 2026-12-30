# SPDX-License-Identifier: Apache-2.0
"""Compare pure HoldFast retirement decisions with GitFanout's standalone journal reader."""

import argparse
import subprocess
import sys
from collections.abc import Callable, Iterator
from functools import cache
from importlib import import_module
from itertools import product
from pathlib import Path
from typing import Literal, NamedTuple, override

if __name__ == "__main__":
    checkout = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(checkout / "src"), str(checkout)]

from gitfanout import retire, worktree
from gitfanout._local import Local
from gitfanout.atomic import read_json
from gitfanout.manager import FanoutError
from scripts import native_journal

ROOT = Path(__file__).resolve().parents[1]
PHASES = {
    "initialized": "Initialized",
    "integrating": "Integrating",
    "integrated": "Integrated",
    "retiring": "Retiring",
    "complete": "Complete",
}
DISPOSITIONS = {"retired": "Retired", "retained-host-managed": "Retained"}
SAMPLE = ROOT / "out" / "fanout" / "sample" / "state.json"
THEOREMS = ("phase_codes", "batch_spec", "result_spec", "completed_workers")


def audit(gallina: str) -> None:
    """Replay the actual translation and independently specified postconditions in Rocq."""
    ledger = import_module("toolchain.solver_ledger")
    rocq = import_module("toolchain.rocq_cache")
    proof = (ROOT / "holdfast" / "JournalProofs.v").read_bytes()
    for unit in (gallina, proof.decode("utf-8")):
        ledger.check_kernel_profile(unit)
        if ledger.ledger(unit):
            raise ValueError("unexpected solver assumption in the journal proof")
    axioms, _, _ = rocq.verify_gallina_units(
        [("JournalSource.v", gallina.encode("utf-8")), ("JournalProofs.v", proof)],
        audit_imports=("JournalProofs",),
        theorem_refs=[f"JournalProof.{name}" for name in THEOREMS],
        module_name="JournalProof",
        prefix="gitfanout-journal-",
        use_cache=False,
    )
    if axioms:
        raise ValueError(f"unexpected assumptions in the journal proof: {axioms}")
    print(f"Rocq checked {len(THEOREMS)} journal theorems without additional axioms.")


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


def evaluator(
    root: Path,
    source: bytes,
    *,
    prove: bool = False,
    native: dict[bytes, bool] | None = None,
) -> Callable[[Decision], object]:
    if prove and sys.platform != "linux":
        raise ValueError("--prove requires Linux or WSL with the HoldFast Rocq switch")
    tools = root.resolve() / "tools"
    package = tools / "toolchain" / "__init__.py"
    if not package.is_file():
        raise ValueError(f"missing HoldFast toolchain at {package}")
    sys.path.insert(0, str(tools))
    pure = import_module("toolchain")
    if pure.__file__ != str(package):
        raise ValueError("a different HoldFast toolchain is loaded")

    if prove:
        audit(pure.translate(source).gallina)

    @cache
    def resolve(name: str) -> int:
        code = pure.evaluate(source, name, "Nat").value
        if type(code) is not int:
            raise ValueError(f"invalid HoldFast code for {name}")
        return code

    @cache
    def evaluate(call: Decision) -> object:
        result = pure.evaluate(source, str(call), "bool").value
        if native is not None and type(result) is bool:
            row = call.row(resolve)
            if native.setdefault(row, result) != result:
                raise ValueError(f"native projection conflates distinct decisions at {call}")
        return result

    return evaluate


def decisions(value: dict[str, object], path: Path) -> Iterator[Decision]:
    """Keep JSON, handoff identities and commit spelling in Python. Pass only facts to HoldFast."""
    if len(path.parents) < 4:
        raise ValueError("expected a journal in its original batch directory")
    root = path.parents[3]
    if path != root / "out" / "fanout" / path.parent.name / "state.json":
        raise ValueError("expected out/fanout/<batch>/state.json")
    # Check the surrounding schema with the retirement fields neutralized.
    base = Local([])._validated({**value, "status": "initialized", "retired": {}}, path, root)
    lanes = [retire.validate_record(raw) for raw in base["lanes"]]
    retired = value.get("retired")
    status = value.get("status")
    if not isinstance(retired, dict) or not isinstance(status, str):
        raise FanoutError("expected a retirement object and a batch status string")
    phase = PHASES.get(status, 0)
    same = "revision" in base and base["revision"] == base.get("validated_revision")
    known = sum(lane.path in retired for lane in lanes)
    yield Decision("AcceptBatch", (phase, same, len(lanes), len(retired), known))
    for lane in lanes:
        if lane.path not in retired:
            continue
        item = retired.get(lane.path)
        if not isinstance(item, dict) or not isinstance(outcome := item.get("status"), str):
            raise FanoutError("expected a retirement result with a status string")
        disposition = DISPOSITIONS.get(outcome, 0)
        matches = item.get("path") == lane.path
        branch = "branch" in item and item.get("branch") == lane.branch
        revision = worktree.is_commit_id(item.get("revision"))
        yield Decision("AcceptResult", (lane.owned, disposition, matches, branch, revision))


def compare(value: dict[str, object], path: Path, evaluate: Callable[[Decision], object]) -> bool:
    calls = list(decisions(value, path))
    results = [evaluate(call) for call in calls]
    if any(type(result) is not bool for result in results):
        raise ValueError("expected a Boolean HoldFast result")
    try:
        Local([])._validated(value, path, path.parents[3])
    except FanoutError:
        accepted = False
    else:
        accepted = True
    if all(results) != accepted:
        details = list(zip(calls, results, strict=True))
        raise ValueError(f"Python accepted={accepted}, HoldFast {details}")
    return accepted


def samples() -> Iterator[dict[str, object]]:
    head = "a" * 40
    lanes = [
        retire.LaneRecord(
            str(ROOT / name), head, name, owned, name, name, str(ROOT), str(ROOT / ".git")
        )
        for name, owned in (("worker", True), ("host", False))
    ]
    base: dict[str, object] = {
        "version": 1,
        "batch": "sample",
        "policy": "gitfanout",
        "check": [],
        "root": str(ROOT),
        "branch": "main",
        "base": head,
        "deferred": [],
    }
    results = {
        lane.path: {"status": outcome, "branch": lane.branch, "path": lane.path, "revision": head}
        for lane, outcome in zip(lanes, ("retired", "retained-host-managed"), strict=True)
    }
    unknown = {"unknown": {}}
    revisions: tuple[dict[str, str], ...] = (
        {},
        {"revision": head},
        {"validated_revision": head},
        {"revision": head, "validated_revision": "b" * 40},
        {"revision": head, "validated_revision": head},
    )
    records = [retire.record_dict(lane) for lane in lanes]
    first = {lanes[0].path: results[lanes[0].path]}
    for phase, revision in product((*PHASES, "unknown"), revisions):
        case = {**base, **revision, "status": phase}
        yield {**case, "lanes": [], "retired": {}}
        for subset in ({}, first, results, unknown, first | unknown):
            yield {**case, "lanes": records, "retired": subset}
    for lane, outcome, path, branch, valid in product(
        lanes, (*DISPOSITIONS, "unknown"), (False, True), (False, True), (False, True)
    ):
        result = {
            "status": outcome,
            "branch": lane.branch if branch else "different",
            "path": lane.path if path else "different",
            "revision": head if valid else "bad",
        }
        yield {
            **base,
            "status": "complete",
            "revision": head,
            "validated_revision": head,
            "lanes": [retire.record_dict(lane)],
            "retired": {lane.path: result},
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--holdfast-root", type=Path, required=True, help="trusted HoldFast checkout"
    )
    parser.add_argument(
        "--journal",
        type=Path,
        action="append",
        default=[],
        help="read a standalone state.json in place (repeatable)",
    )
    parser.add_argument(
        "--prove", action="store_true", help="kernel-check journal theorems on Linux or WSL"
    )
    parser.add_argument(
        "--native", action="store_true", help="replay decisions as native C11 on Linux or WSL"
    )
    args = parser.parse_args()
    try:
        source = (ROOT / "holdfast" / "Journal.hf").read_bytes()
        native: dict[bytes, bool] | None = {} if args.native else None
        evaluate = evaluator(args.holdfast_root, source, prove=args.prove, native=native)
        results = [compare(case, SAMPLE, evaluate) for case in samples()]
        print(f"HoldFast and GitFanout agree on {len(results)} journals ({sum(results)} accepted).")
        rejected = False
        for journal in args.journal:
            path = journal.absolute()
            accepted = compare(read_json(path), path, evaluate)
            print(f"{path} {'accepted' if accepted else 'rejected'} by both readers.")
            rejected |= not accepted
        if native is not None:
            native_journal.check(args.holdfast_root.resolve(), source, native)
    except (
        AssertionError,
        ImportError,
        OSError,
        RuntimeError,
        ValueError,
        subprocess.SubprocessError,
    ) as exc:
        parser.error(str(exc))
    return int(rejected)


if __name__ == "__main__":
    raise SystemExit(main())
