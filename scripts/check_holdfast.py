# SPDX-License-Identifier: Apache-2.0
"""Compare pure HoldFast retirement decisions with GitFanout's standalone journal reader."""

import argparse
import hashlib
import re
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

from gitfanout import manager, retire, worktree
from gitfanout._local import Local
from gitfanout.atomic import read_json, write_json
from gitfanout.manager import FanoutError
from scripts import generate_journal, journal_cases, native_journal
from scripts.journal_cases import Decision as Decision

ROOT = Path(__file__).resolve().parents[1]
PHASES = generate_journal.PHASES
DISPOSITIONS = generate_journal.DISPOSITIONS
SAMPLE = ROOT / "out" / "fanout" / "sample" / "state.json"
PROPERTIES = (
    "ResumeSpec",
    "EditSpec",
    "InspectSpec",
    "ReuseSpec",
    "PrefixSpec",
    "BranchSpec",
    "IgnoreSpec",
    "ReservedSpec",
    "IncomingSpec",
    "CheckoutSpec",
    "CheckoutPermission",
    "PhaseCodes",
    "BatchSpec",
    "ResultSpec",
    "CompletionCounts",
    "BatchCodeSpec",
    "DirectDiagnostic",
    "BatchShape",
    "RecoverySpec",
    "RemovePermission",
    "PrunePermission",
    "EventCodes",
    "DispatchSpec",
    "AdvanceSpec",
    "KeepEarly",
    "ReceiptStepSpec",
    "WidthSpec",
    "CharacterSpec",
    "HeaderSpec",
    "RelativeSpec",
    "ArchiveSpec",
    "AvailabilitySpec",
    "WorkerSpec",
    "OccupancySpec",
    "DedicatedSpec",
    "HandoffPathSpec",
    "CanFollowSpec",
    "ArgumentSpec",
    "ExplicitCheckSpec",
    "DeviceSpec",
    "DeviceEnds",
)
COLLECTIONS = ("CompletedWorkers", "PrefixScan", "ValidationRequired")
CASES = {
    "RecoverySpec": (5, 0, 0),
    "RemovePermission": (5, 0, 0),
    "PrunePermission": (5, 0, 0),
    "DispatchSpec": (7, 0),
    "AdvanceSpec": (7, 6, 0, 0),
    "KeepEarly": (7, 6, 0, 0),
    "ReceiptStepSpec": (5, 4),
}


def qualification_revision(root: Path) -> str:
    """Reject another compiler checkout before importing the toolchain and again at exit."""
    pin = ROOT / "scripts" / "holdfast-revision"
    if pin.is_symlink() or not pin.is_file():
        raise ValueError("missing or redirected HoldFast qualification pin")
    data = pin.read_bytes()
    if re.fullmatch(rb"[0-9a-f]{40}\n", data) is None:
        raise ValueError("invalid HoldFast qualification pin")
    expected = data[:-1].decode("ascii")
    head, (top,) = worktree._commit_and_paths(root, "HEAD", "--show-toplevel")
    if top != root or head != expected:
        raise ValueError(f"qualification requires a HoldFast checkout at {expected}")
    if worktree._git(
        root, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"
    ):
        raise ValueError("qualification requires a clean HoldFast checkout")
    return head


def audit(gallina: str, properties: str, proof: str) -> None:
    """Replay the actual translation and independently specified postconditions in Rocq."""
    ledger = import_module("toolchain.solver_ledger")
    rocq = import_module("toolchain.rocq_cache")
    for unit in (gallina, properties, proof):
        ledger.check_kernel_profile(unit)
        if ledger.ledger(unit):
            raise ValueError("unexpected solver assumption in the journal proof")
    axioms, _, _ = rocq.verify_gallina_units(
        [
            ("JournalSource.v", gallina.encode("utf-8")),
            ("JournalLaws.v", properties.encode("utf-8")),
            ("JournalProofs.v", proof.encode("utf-8")),
        ],
        audit_imports=("JournalProofs", "JournalLaws"),
        theorem_refs=[
            *(f"JournalProof.{name}" for name in COLLECTIONS),
            *(f"Laws.{name}" for name in PROPERTIES),
        ],
        module_name="JournalProof",
        prefix="gitfanout-journal-",
        use_cache=False,
    )
    if axioms:
        raise ValueError(f"unexpected assumptions in the journal proof: {axioms}")
    count = len(COLLECTIONS) + len(PROPERTIES)
    print(f"Rocq checked {count} journal theorems without additional axioms.")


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
        hosted = import_module("toolchain.hosted")
        predicates = (ROOT / "tests" / "proofs" / "JournalProperties.hf").read_bytes()
        checked = pure.check_source(source + b"\n" + predicates)
        properties = hosted.predicate_proofs(
            checked, PROPERTIES, source_unit="JournalSource", proof_module="Laws", cases=CASES
        )
        lists = import_module("toolchain.hosted_collections")
        coverage, summary, trace = COLLECTIONS
        proof = lists.collection_proofs(
            checked,
            (
                lists.FilterCoverage(coverage, "CompleteBatch", "CompletionCounts"),
                lists.AnySummary(summary, "Ancestor", "FinalNode", "ScanSummary"),
                lists.FoldInvariant(trace, "Advance", "Unvalidated", "Early", "KeepEarly"),
            ),
            source_unit="JournalSource",
            property_unit="JournalLaws",
            property_module="Laws",
            proof_module="JournalProof",
        )
        audit(checked.translation.gallina, properties, proof)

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


def check_headers(root: Path, path: Path) -> int:
    """Exercise field projection and the original first-error order, including omitted policy."""

    class Project(manager.Manager[manager.Batch]):
        policy = "project"

    _, _, sample = next(journal_cases.mixed_journals(root))
    total = 0
    location = "journal belongs to a different integration checkout or batch"
    for reader in (Local([]), Project()):
        errors = (
            ("version", True, "unsupported fanout journal"),
            ("root", "other", location),
            ("batch", "different", location),
            ("policy", None, "journal belongs to a different validation policy"),
            ("base", "invalid", "invalid local base"),
            ("branch", "topic", "invalid batch branch"),
        )
        for alternate, *bad in product((False, True), repeat=7):
            case = {**sample, "policy": reader.policy}
            expected = ""
            for changed, (key, value, message) in zip(bad, errors, strict=True):
                invalid = changed
                if alternate and key == "policy":
                    if invalid:
                        case[key] = "other"
                    else:
                        del case[key]
                        invalid = isinstance(reader, Local)
                elif invalid:
                    case[key] = value
                if invalid and not expected:
                    expected = message
            actual = ""
            try:
                reader._validated(case, path, root)
            except ValueError as exc:
                actual = str(exc)
            if actual != expected:
                raise ValueError(f"journal header diagnostic {actual!r}, expected {expected!r}")
            total += 1
    return total


def qualify_journals(evaluate: Callable[[Decision], object]) -> None:
    """Run known-answer JSON controls with the standalone reader and the same evaluator."""
    with tempfile.TemporaryDirectory(prefix="gitfanout-qualification-") as name:
        root = Path(name).resolve()
        path = root / "out" / "fanout" / "sample" / "state.json"
        print(f"Validated {check_headers(root, path)} journal header combinations.")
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
        (
            b"anchored || parent || admin",
            b"anchored || admin",
            "RelativeEntry(true, false, true, false, false)",
            b"22 1 0 1 0 0",
            False,
            True,
        ),
        (
            b"removing && samePath",
            b"samePath",
            "BranchFree(true, false, true)",
            b"26 1 0 1 0 0",
            False,
            True,
        ),
        (
            b"c >= 49 && c <= 57",
            b"c >= 48 && c <= 57",
            "DeviceStep(13, 48)",
            b"32 13 48 0 0 0",
            0,
            1,
        ),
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
        (
            b"event == Settled && agreed && full",
            b"event == Settled && agreed",
            "Advance(4, 5, true, false)",
            b"12 4 5 1 0 0",
            0,
            5,
        ),
        (
            b"event == EndRemoval && phase == Removing",
            b"event == EndRemoval && phase <= Removing",
            "AdvanceReceipt(1, 2)",
            b"13 1 2 0 0 0",
            0,
            3,
        ),
        (
            b"below && !negated",
            b"below",
            "AllowIgnore(true, true, false, true, true)",
            b"14 1 1 0 1 1",
            False,
            True,
        ),
        (
            b"if (atBase)",
            b"if (atBase || exact)",
            "CheckoutCode(true, true, true, false, true)",
            b"17 1 1 1 0 1",
            5,
            0,
        ),
        (
            b"code <= 102",
            b"code <= 103",
            "NameChar(true, false, 103)",
            b"19 1 0 103 0 0",
            False,
            True,
        ),
        (
            b"width <= MaxLane",
            b"width < MaxLane",
            "NameWidth(false, 80)",
            b"20 0 80 0 0 0",
            True,
            False,
        ),
        (
            b"!supplied && delegated",
            b"!supplied",
            "HeaderCode(true, true, true, false, false, false, true, true)",
            b"21 3 2 0 3 0",
            3,
            0,
        ),
    )
    for guard, replacement, call, row, original, modified in controls:
        kind = "bool" if type(original) is bool else "Nat"
        if source.count(guard) != 1 or pure.evaluate(source, call, kind).value != original:
            raise ValueError(f"invalid control for {call}")
        changed = source.replace(guard, replacement)
        if pure.evaluate(changed, call, kind).value != modified:
            raise ValueError(f"evaluator missed the changed policy for {call}")
        output = native_journal.lower_and_run(root, changed, row + b"\n")
        native_journal.verify_output(output, f"{int(modified)}\n".encode("ascii"))
    print(
        "Detected changed grammar, namespace, isolation, identity, recovery and transition rules."
    )


def audit_scanner(root: Path, module: str, operation: str) -> None:
    """Check a translated scanner and the five span restoration obligations."""
    lowering = import_module("toolchain.sync_lowering")
    ledger = import_module("toolchain.solver_ledger")
    rocq = import_module("toolchain.rocq_cache")
    source = (ROOT / f"src/holdfast/{module}.hf").read_bytes()
    parser = lowering.holdfast_parser
    with parser.cached_build(root) as compiled:
        parsed = parser.parse_source(compiled, source, surface=True)
    gallina = lowering.holdfast_elaborate.elaborate(source, parsed).gallina
    ledger.check_kernel_profile(gallina)
    if ledger.ledger(gallina):
        raise ValueError("unexpected solver assumptions in the scanner")
    names = re.findall(rf"^Definition (holdfast_d[0-9]+_{operation}) :", gallina, re.MULTILINE)
    if len(names) != 1:
        raise ValueError(f"expected one translated {operation} function")
    entry = f"HoldFast_{module}.{names[0]}"
    properties = ("Base", "Length", "Tag", "PermRead", "PermWrite")
    axioms, _, _ = rocq.verify_gallina_units(
        [("ScanSource.v", gallina.encode())],
        audit_imports=("ScanSource",),
        theorem_refs=[entry, *(f"{entry}_restores_0_{field}" for field in properties)],
        module_name=f"HoldFast_{module}",
        prefix="gitfanout-scanner-",
        use_cache=False,
    )
    if axioms:
        raise ValueError(f"unexpected {module} assumptions: {axioms}")
    print(
        f"Rocq checked {operation} and span restoration for {hashlib.sha256(source).hexdigest()}."
    )


def qualify_branches(root: Path) -> None:
    """Compare evolving branch sets, including failed proposals, with a pairwise oracle."""
    audit_scanner(root, "Branches", "Insert")
    insert = native_journal.compile_branches(root)
    pool = ("Work", "work/a", "WORK/A/b", "work/ab", "Straße/tip", "main", "x/\udcff")
    names = (
        *pool,
        "work/a/B",
        "work/A/neighbor",
        "work/abc",
        "WORK/ab/child",
        "STRASSE",
        "STRASSE/tip",
        "Straße/TIP/child",
        "Straße/other",
        "MAIN",
        "new/deep/ref",
        "NEW",
        "new/DEEP/REF",
        "New/Deep/neighbor",
        "x",
        "x/\udcff/tip",
        "x/ÿ",
        "x/\udcfe",
    )
    count = 0
    for mask in range(1 << len(pool)):
        packed = worktree._PackedBranches(insert)
        portable = worktree._BranchIndex()
        occupied: set[str] = set()
        for bit, name in enumerate(pool):
            if mask & (1 << bit):
                occupied.add(name.casefold())
                packed.insert(name, existing=True)
                portable.insert(name, existing=True)
        for name in names:
            key = name.casefold()
            expected = ""
            if key in occupied:
                expected = "branch already exists"
            elif any(key.startswith(x + "/") or x.startswith(key + "/") for x in occupied):
                expected = "branch namespace conflict"
            else:
                occupied.add(key)
            before = packed._data[: packed._used]
            for index in (portable, packed):
                try:
                    index.insert(name)
                except worktree.WorktreeError as exc:
                    if not expected or not str(exc).startswith(expected):
                        raise
                else:
                    if expected:
                        raise ValueError(f"expected {expected} for {name!r}")
            if expected and before != packed._data[: packed._used]:
                raise ValueError("declined proposal changed the branch index")
            count += 1

    # Every nonzero byte can be a sibling. Walk the entire chain in reverse order.
    frame = bytearray(2570)
    used = 10
    for label in range(1, 256):
        frame[-1] = label
        if insert(frame, 1, used, True) != used + 10:
            raise ValueError("failed to allocate a sibling")
        used += 10
    frame.resize(used + 11)
    for label in range(1, 256):
        frame[-1] = label
        if insert(frame, 1, used, False) != 1:
            raise ValueError("missed occupied sibling")
    # Invalid storage offsets, short output and a cyclic sibling link must all fail closed.
    for size, offset in ((19, 10), (20, 0), (30, 11)):
        if insert(bytearray(size) + b"x", 1, offset, False) != 3:
            raise ValueError("accepted invalid branch storage")
    cycle = bytearray(30)
    cycle[0] = cycle[14] = 10
    cycle[18] = ord("a")
    if insert(cycle + b"b", 1, 20, False) != 3:
        raise ValueError("accepted cyclic sibling chain")
    print(f"Native branch trie matched {count} proposals and all 255 siblings.")


def qualify_diff(root: Path) -> None:
    """Compare the compiled diff-tree scanner with complete-path decisions."""
    audit_scanner(root, "Changes", "Scan")
    scan = native_journal.compile_changes(root)
    prefixes = (".worktrees", "out", "out/fanout")
    folds = {
        i: chr(i).casefold()
        for i in range(128, 0x110000)
        if any(chr(i).casefold() in word for word in prefixes)
    }
    if folds != {0x17F: "s", 0x212A: "k"}:
        raise ValueError("unexpected non-ASCII case folds in protected names")
    tested = 0

    def replay(raw: bytes, tips: tuple[str, ...], expected: dict[str, str] | None) -> None:
        nonlocal tested
        frame = scan(raw, tips)
        for read in (
            lambda: manager._portable_changes(raw, set(tips)),
            lambda: manager._change_rows(raw, tips, frame),
        ):
            try:
                actual = read()
            except FanoutError:
                if expected is not None:
                    raise
            else:
                if expected is None or list(actual.items()) != list(expected.items()):
                    raise ValueError(f"unexpected diff-tree comparison for {raw[:100]!r}")
        tested += 1

    for width in (40, 64):
        tips = tuple(f"{i:0{width}x}" for i in range(257))
        headers = tuple(tip.encode("ascii") for tip in tips)
        stream = b"\0".join(reversed(headers))
        replay(stream, tips, {})
        replay(stream[width + 1 :], tips, None)
        replay(b"out\0" + stream, tips, None)
        replay(
            stream + b"\0out/\0" + headers[0] + b"\0out/fanout\0" + headers[0] + b"\0out",
            tips,
            {tips[0]: "out/fanout"},
        )
        marked = ".wor\u212atree\u017f/a\nfile"
        replay(
            stream
            + b"\0"
            + headers[-1]
            + b"\0"
            + marked.encode()
            + b"\0"
            + headers[1]
            + b"\0OUT/FANOUT/log\0",
            tips,
            {tips[-1]: marked, tips[1]: "OUT/FANOUT/log"},
        )
        paths = [b"out/fanout/" + b"x" * (width - 11), b".worktrees/\xff", b"out/fanout-old"]
        for word in prefixes:
            raw = word.encode()
            for index in range(len(raw)):
                paths.extend(raw[:index] + bytes([i]) + raw[index + 1 :] for i in range(1, 256))
        for path in paths:
            name = path.decode("utf-8", errors="surrogateescape")
            folded = name.casefold()
            protected = folded in prefixes or folded.startswith((".worktrees/", "out/fanout/"))
            replay(
                headers[0] + b"\0" + path + b"\0", tips[:1], {tips[0]: name} if protected else {}
            )
        for invalid in (tips[::-1], (tips[0], tips[0]), (tips[0], "f" * (104 - width))):
            if scan(stream, invalid):
                raise ValueError("accepted an unordered, duplicate or mixed-width tip table")
    print(f"Native diff-tree scan matched {tested} streams and all Unicode case folds.")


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
        source = (ROOT / "src" / "holdfast" / "Journal.hf").read_bytes()
        root = args.holdfast_root.resolve()
        revision = qualification_revision(root) if args.qualify else None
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
            qualify_branches(root)
            qualify_diff(root)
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
            if qualification_revision(root) != revision:
                raise ValueError("HoldFast qualification pin changed during replay")
            print(f"Qualified with HoldFast {revision}.")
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
