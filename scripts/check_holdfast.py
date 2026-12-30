# SPDX-License-Identifier: Apache-2.0
"""Compare pure HoldFast retirement decisions with GitFanout's standalone journal reader."""

import argparse
import hashlib
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from functools import cache
from importlib import import_module
from itertools import product
from pathlib import Path

if __name__ == "__main__":
    checkout = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(checkout / "src"), str(checkout)]

from gitfanout import retire, worktree
from gitfanout._local import Local
from gitfanout.atomic import read_json, write_json
from gitfanout.manager import FanoutError
from scripts import generate_journal, journal_cases, native_journal
from scripts.journal_cases import Decision as Decision

ROOT = Path(__file__).resolve().parents[1]
PHASES = generate_journal.PHASES
DISPOSITIONS = generate_journal.DISPOSITIONS
SAMPLE = ROOT / "out" / "fanout" / "sample" / "state.json"
THEOREMS = (
    "phase_codes",
    "batch_spec",
    "result_spec",
    "completed_workers",
    "batch_code_spec",
    "batch_shape",
    "resume_spec",
    "edit_spec",
    "inspect_spec",
    "reuse_spec",
    "prefix_spec",
    "prefix_scan",
    "branch_spec",
    "recovery_spec",
    "remove_permission",
    "prune_permission",
)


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


def qualify_journals(evaluate: Callable[[Decision], object]) -> None:
    """Run known-answer JSON controls with the standalone reader and the same evaluator."""
    with tempfile.TemporaryDirectory(prefix="gitfanout-qualification-") as name:
        root = Path(name).resolve()
        path = root / "out" / "fanout" / "sample" / "state.json"
        outcomes: dict[str, bool] = {}
        for label, expected, case in journal_cases.mixed_journals(root):
            write_json(path, case)
            before = path.read_bytes()
            actual = compare(read_json(path), path, evaluate)
            if actual != expected or before != path.read_bytes():
                raise ValueError(f"unexpected journal outcome or write for {label}")
            outcomes[label] = actual
        if set(outcomes.values()) != {False, True}:
            raise ValueError("missing journal acceptance or rejection witnesses")
        print(f"Mixed ownership matched {len(outcomes)} journal controls.")


def qualify_changes(root: Path, source: bytes, evaluate: Callable[[Decision], object]) -> None:
    """Compile changed rules and require an observable false acceptance from each."""
    changes = (
        (b" && revisionsAgree", Decision("AcceptBatch", (5, False, 1, 1, 1))),
        (b" && validRevision", Decision("AcceptResult", (True, 1, True, True, False))),
    )
    for guard, witness in changes:
        if source.count(guard) != 1 or evaluate(witness) is not False:
            raise ValueError(f"invalid control for {witness}")
        changed = source.replace(guard, b"")
        modified = evaluator(root, changed)
        if modified(witness) is not True:
            raise ValueError(f"evaluator missed the changed rule for {witness}")
        output = native_journal.lower_and_run(root, changed, witness.row(int))
        if output != b"1\n":
            raise ValueError(f"native control failed to expose the changed rule for {witness}")
    oversized = Decision("AcceptBatch", (5, True, 2**32, 0, 0))
    try:
        evaluate(oversized)
    except ValueError as exc:
        if str(exc) != "journal input exceeds u32":
            raise
    else:
        raise ValueError("native argument outside u32 passed projection")
    print("Detected both missing revision guards after native compilation. Overflow refused.")


def qualify_recovery(root: Path, source: bytes) -> None:
    """Require policy changes to affect the same decisions in pure and represented code."""
    pure = import_module("toolchain")
    controls = (
        (b" || (last && below)", b"", "PrefixCode(false, false, true, true)", b"8 0 0 1 1 0", 2, 0),
        (
            b"if (!sameTip)",
            b"if (!sameTip && removing)",
            "BranchCode(false, true, false, false)",
            b"9 0 1 0 0 0",
            4,
            2,
        ),
        (
            b"phase >= Removed",
            b"phase > Removed",
            "RecoveryCode(3, true, true)",
            b"10 3 1 1 0 0",
            5,
            3,
        ),
    )
    for guard, replacement, call, row, original, modified in controls:
        if source.count(guard) != 1 or pure.evaluate(source, call, "Nat").value != original:
            raise ValueError(f"invalid control for {call}")
        changed = source.replace(guard, replacement)
        if pure.evaluate(changed, call, "Nat").value != modified:
            raise ValueError(f"evaluator missed the changed policy for {call}")
        output = native_journal.lower_and_run(root, changed, row + b"\n")
        native_journal.verify_output(output, f"{modified}\n".encode("ascii"))
    print("Detected namespace, branch identity and removal policy changes in native execution.")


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
    parser.add_argument(
        "--qualify",
        action="store_true",
        help="require proofs, independent decision tables, controls and C11 replay",
    )
    args = parser.parse_args()
    try:
        source = (ROOT / "holdfast" / "Journal.hf").read_bytes()
        root = args.holdfast_root.resolve()
        native: dict[bytes, bool] | None = {} if args.native or args.qualify else None
        evaluate = evaluator(root, source, prove=args.prove or args.qualify, native=native)
        if args.qualify and native is not None:
            print(f"Journal.hf SHA256 {hashlib.sha256(source).hexdigest()}")
            generate_journal.verify(source)
            native_journal.check_installed(root, source)
            print("Installed journal data matches all HoldFast decisions.")
            journal_cases.check_matrix(evaluate, native)
            qualify_journals(evaluate)
            qualify_changes(root, source, evaluate)
            qualify_recovery(root, source)
        results = [compare(case, SAMPLE, evaluate) for case in samples()]
        print(f"HoldFast and GitFanout agree on {len(results)} journals ({sum(results)} accepted).")
        rejected = False
        for journal in args.journal:
            path = journal.absolute()
            accepted = compare(read_json(path), path, evaluate)
            print(f"{path} {'accepted' if accepted else 'rejected'} by both readers.")
            rejected |= not accepted
        if native is not None:
            native_journal.check(root, source, native, qualify=args.qualify)
        if args.qualify and not rejected:
            print("HoldFast journal qualification passed.")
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
