# SPDX-License-Identifier: Apache-2.0
# Adapted from the FreeHold and HoldFast fan-out commands.
"""Merge frozen worker commits and retire their checkouts after local validation."""

import argparse
import hashlib
import json
import os
import stat
import subprocess
import sys
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from typing import Literal, NotRequired, TypedDict, cast

from . import _journal, retire, worktree
from .atomic import read_json, write_json

_STATUSES = frozenset(_journal.PHASES)
_JOURNAL_ERRORS = {
    "1": "missing or inconsistent validated revision",
    "2": "invalid retirement journal",
    "3": "retirement journal refers to an unknown worker",
    "4": "completed batch has unfinished workers",
}
_MISSING = sentinel("_MISSING")


class FanoutError(ValueError):
    """A batch cannot continue safely."""


class _MergeError(FanoutError):
    """A worker merge stopped before the batch could advance."""


class BatchArgs(argparse.Namespace):
    """Command arguments. Worker and edit options belong to the relevant subcommands."""

    command: Literal["init", "integrate", "complete", "finish", "status"]
    batch: str
    worktree: list[Path]
    host_worktree: list[Path]
    defer: list[str]
    path: list[str]
    message: str | None
    json: bool


class Batch(TypedDict):
    version: int
    batch: str
    root: str
    base: str
    branch: str
    policy: NotRequired[str]
    deferred: list[str]
    lanes: list[dict[str, object]]
    retired: dict[str, object]
    status: str
    revision: NotRequired[str]
    validated_revision: NotRequired[str]
    changed_paths: NotRequired[list[str]]


def _git(root: Path, *args: str) -> str:
    return worktree._git(root, *args).decode("utf-8").removesuffix("\n")


def _dirty_git_op(root: Path) -> str | None:
    admin = Path(_git(root, "rev-parse", "--absolute-git-dir"))
    return worktree._operation_in_progress(admin)


def _check_operation(admin: Path) -> None:
    if (name := worktree._operation_in_progress(admin)) is not None:
        raise ValueError(f"finish or abort the existing Git operation first: {name}")


def _no_git_op(root: Path) -> str:
    """Check for pending operations and read the current commit in one Git process."""
    head, (admin,) = worktree._commit_and_paths(root, "HEAD", "--absolute-git-dir")
    _check_operation(admin)
    return head


def _status(root: Path) -> str:
    return _git(root, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none")


def _is_clean(root: Path) -> bool:
    return not _status(root) and _dirty_git_op(root) is None


def _require_clean_status(root: Path) -> None:
    if status := _status(root):
        raise ValueError(f"checkout has uncommitted inputs: {root}\n{status}")


def _clean(root: Path) -> str:
    _require_clean_status(root)
    return _no_git_op(root)


def _clean_snapshot(
    root: Path, worker: Path, *, owned: bool, records: list[worktree.Worktree] | None = None
) -> retire.LaneRecord:
    """Check operation markers in the administrative directory verified by snapshot."""
    _require_clean_status(worker)
    lane = retire.snapshot(root, worker, owned=owned, records=records)
    _check_operation(Path(lane.admin))
    return lane


def _location(root: Path, name: str) -> Path:
    if not worktree.portable_name(name):
        raise ValueError("batch must be a portable lowercase lane-style name")
    target = root / "out" / "fanout" / name
    for part in (root / "out", root / "out" / "fanout", target):
        if part.is_symlink() or part.is_junction() or part.resolve() != part:
            raise ValueError(f"batch directory must not redirect: {part}")
    if not worktree._checkout_ignored(root, "out/fanout"):
        raise ValueError("out/fanout must be ignored by this checkout's .gitignore")
    if worktree._git(root, "--literal-pathspecs", "ls-files", "-z", "--", "out/fanout/"):
        raise ValueError("batch storage contains tracked files")
    return target


@contextmanager
def _exclusive(root: Path, batch: str = "lock") -> Generator[Path]:
    """Lock one integration checkout and yield its checked batch directory."""
    target = _location(root, batch)
    directory = target.parent
    directory.mkdir(parents=True, exist_ok=True)
    lock = directory / ".lock"
    try:
        entry = lock.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1 or lock.resolve() != lock:
            raise FanoutError(f"integration lock must be a plain, unshared file: {lock}")
    with lock.open("a+b") as stream, ExitStack() as release:
        fd = stream.fileno()
        opened = os.fstat(fd)
        if opened.st_nlink != 1 or not os.path.samestat(opened, lock.lstat()):
            raise FanoutError("integration lock changed while opening")
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                release.callback(msvcrt.locking, fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                release.callback(fcntl.flock, fd, fcntl.LOCK_UN)
        except OSError as err:
            raise FanoutError("another fanout command owns this integration checkout") from err
        if not os.path.samestat(opened, lock.lstat()):
            raise FanoutError("integration lock changed while acquiring it")
        yield target


def _save(path: Path, state: Batch) -> None:
    # A merge, repair or project check can change the storage path or its ignore rules.
    if path != _location(Path(state["root"]), state["batch"]) / "state.json":
        raise FanoutError("unexpected batch path")
    write_json(path, state)


def _checkout(root: Path, state: Batch) -> str:
    if state["branch"] != "main":
        raise ValueError("completion requires main; initialize a new batch on main")
    head, (top, admin) = worktree._commit_and_paths(
        root, "HEAD", "--show-toplevel", "--absolute-git-dir"
    )
    if top != root:
        raise ValueError("integration root is no longer a checkout")
    if _git(root, "symbolic-ref", "HEAD") != "refs/heads/main":
        raise ValueError("integration branch changed since batch initialization")
    if head != state["base"]:
        _git(root, "merge-base", "--is-ancestor", state["base"], head)
    _check_operation(admin)
    return head


def _merge_message(root: Path, lane: retire.LaneRecord) -> str:
    name = lane.branch or lane.lane
    latest = _git(root, "log", "-1", "--no-merges", "--format=%s", f"HEAD..{lane.head}")
    return f"Merge {name}: {latest}" if latest else f"Merge {name}"


def _reserved_changes(root: Path, base: str, tips: set[str]) -> dict[str, str]:
    """Find one changed GitFanout path per affected tip in a single Git process."""
    # With commit pairs, diff-tree treats the second as the parent of the first.
    # --always emits a header even for empty diffs. Missing objects can be skipped.
    ordered = tuple(sorted(tips))
    raw = worktree._git(
        root,
        "diff-tree",
        "--stdin",
        "--always",
        "-r",
        "-z",
        "--no-abbrev",
        "--name-only",
        "--no-renames",
        "--diff-filter=d",
        "--ignore-submodules=none",
        "--",
        f":(icase){worktree.DIRECTORY}",
        ":(icase)out",
        stdin="".join(f"{tip} {base}\n" for tip in ordered).encode("ascii"),
    )
    scan = worktree._hooks.scan_changes
    if scan is not None and ordered and len(raw) <= 0xFFFF_FFFF:
        return _change_rows(raw, ordered, scan(raw, ordered))
    return _portable_changes(raw, tips)


def _change_rows(raw: bytes, tips: tuple[str, ...], frame: bytes) -> dict[str, str]:
    """Decode only reported paths, preserving Git's order across repeated headers."""
    import struct

    count = len(tips)
    if len(frame) != 9 * count:
        raise FanoutError("Git could not compare all worker commits with main")
    rows: list[tuple[int, str, str]] = []
    for index, tip in enumerate(tips):
        if frame[index] == 1:
            continue
        start, stop = struct.unpack_from("<II", frame, count + 8 * index)
        if (
            frame[index] != 2
            or not 0 < start < stop <= len(raw)
            or raw[start - 1] != 0
            or (stop < len(raw) and raw[stop] != 0)
            or raw.find(b"\0", start, stop) >= 0
        ):
            raise FanoutError("invalid HoldFast change record")
        rows.append((start, tip, os.fsdecode(raw[start:stop])))
    return {tip: name for _, tip, name in sorted(rows)}


def _portable_changes(raw: bytes, tips: set[str]) -> dict[str, str]:
    seen: set[str] = set()
    changed: dict[str, str] = {}
    tip = ""
    for entry in raw.split(b"\0"):
        name = os.fsdecode(entry)
        if name in tips:
            tip = name
            seen.add(tip)
            continue
        parts = name.casefold().split("/", 2)
        if _decision(
            _journal.RESERVED,
            parts[0] == worktree.DIRECTORY,
            parts[0] == "out",
            len(parts) == 1,
            len(parts) >= 2 and parts[1] == "fanout",
        ):
            changed.setdefault(tip, name)
    if seen != tips or "" in changed:
        raise FanoutError("Git could not compare all worker commits with main")
    return changed


def _check_merge_paths(root: Path, base: str, lanes: list[retire.LaneRecord]) -> None:
    """Reject incoming tracked paths that could overwrite ignored GitFanout storage."""
    tips = {lane.head: lane for lane in lanes if lane.head != base}
    if not tips:
        return
    changed = _reserved_changes(root, base, set(tips))
    for tip in changed:
        # Main may have removed a previously tracked file since the worker forked.
        # Only pay for the ancestry check when a reserved path actually differs.
        ancestor = _git(root, "merge-base", "--all", tip, base)
        action = worktree._code(
            _journal.INCOMING, ancestor == tip, ancestor == base, worktree.is_commit_id(ancestor)
        )
        if action == "0":
            continue
        incoming = _reserved_changes(root, ancestor, {tip}) if action == "2" else changed
        if tip in incoming:
            raise FanoutError(
                f"worker {tips[tip].path} tracks a reserved GitFanout path: {incoming[tip]!r}"
            )


def _changed_paths(root: Path, base: str, revision: str) -> list[str]:
    if base == revision:
        return []
    raw = worktree._git(root, "diff", "--name-only", "-z", "--no-renames", base, revision, "--")
    return sorted({os.fsdecode(name) for name in raw.split(b"\0") if name})


def _settled(root: Path, state: Batch, revision: str) -> None:
    _require_clean_status(root)
    if _checkout(root, state) != revision:
        raise ValueError("integration revision changed during local validation or retirement")


def _digest(target: Path) -> str:
    with target.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _decision(row: str, *facts: bool) -> bool:
    return worktree._code(row, *facts) == "1"


def _check_edits(paths: list[str], message: str | None) -> None:
    if not _decision(
        _journal.EDIT, bool(paths), message is not None, bool((message or "").strip())
    ):
        raise FanoutError("--path and --message must be supplied together")


def _selected_file(root: Path, name: str) -> str:
    """Allow a regular file or an explicit deletion within the checkout."""
    relative = Path(name)
    target = root / relative
    if (
        not relative.parts
        or relative.anchor
        or ".." in relative.parts
        or any(part.casefold() == ".git" for part in relative.parts)
        or (sys.platform == "win32" and os.path.isreserved(name))
        or target.resolve() != target
    ):
        raise FanoutError(f"--path must name an individual file inside this checkout: {name}")
    try:
        entry = target.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(entry.st_mode):
            raise FanoutError(f"--path must name a regular file: {name}")
    return relative.as_posix()


def _tracked_file(root: Path, name: str) -> bool:
    # Even a literal Git pathspec can select every file in a deleted directory.
    entries = worktree._git(root, "--literal-pathspecs", "ls-files", "-z", "--", name)
    if entries and entries != os.fsencode(name) + b"\0":
        raise FanoutError(f"--path must select exactly one file with the given name: {name}")
    return bool(entries)


def _preview(root: Path, name: str) -> None:
    tracked = _tracked_file(root, name)
    if tracked:
        print(_git(root, "--literal-pathspecs", "diff", "HEAD", "--", name), flush=True)
        return
    target = root / name
    try:
        preview = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        print(
            f"new binary file: {name} ({target.stat().st_size} bytes; SHA-256 {_digest(target)})",
            flush=True,
        )
    else:
        print(f"new file: {name}\n{preview}", flush=True)


def _commit_edits(root: Path, names: list[str], message: str) -> None:
    refresh: list[str] = []
    for name in names:
        _selected_file(root, name)
        # A staged deletion is absent from both the index and the working tree.
        if _tracked_file(root, name) or (root / name).exists():
            refresh.append(name)
        print(_git(root, "--literal-pathspecs", "diff", "--", name), flush=True)
    if refresh:
        _git(root, "--literal-pathspecs", "add", "--", *refresh)
    raw = worktree._git(root, "diff", "--cached", "--name-only", "-z", "--no-renames")
    staged = {os.fsdecode(entry) for entry in raw.split(b"\0") if entry}
    if not staged.issubset(names):
        raise FanoutError("unexpected staged changes during repair")
    if staged:
        _git(root, "--literal-pathspecs", "commit", "-m", message, "--", *names)


def _batch_error(column: int, workers: int, results: int, known: int) -> None:
    """Project arbitrary-size counts directly into the HoldFast diagnostic table."""
    shape = (
        8 * (results == 0)
        + 4 * (results == known)
        + 2 * (results <= workers)
        + (results == workers)
    )
    code = _journal.BATCH[shape][column]
    if code != "0":
        raise FanoutError(_JOURNAL_ERRORS.get(code, "invalid journal diagnostic"))


def _validate_workers(root: Path, value: dict[str, object], column: int) -> None:
    lanes = value.get("lanes")
    if not isinstance(lanes, list):
        raise FanoutError("invalid batch lanes")
    records = [retire.validate_record(lane) for lane in lanes]
    paths = {Path(record.path) for record in records}
    if len(paths) != len(records) or root in paths:
        raise FanoutError("duplicate or self-referential worker")

    retired = value.get("retired")
    if not isinstance(retired, dict):
        raise FanoutError("invalid retirement journal")
    by_path = {record.path: record for record in records}
    known = sum(path in by_path for path in retired)
    _batch_error(column, len(records), len(retired), known)
    for path, record in by_path.items():
        if path not in retired:
            continue
        result = retired.get(path)
        if not isinstance(result, dict) or not isinstance(status := result.get("status"), str):
            raise FanoutError(f"invalid retirement result for {path}")
        row = _journal.RESULT.get(status)
        index = (
            8 * record.owned
            + 4 * (result.get("path") == path)
            + 2 * (result.get("branch", _MISSING) == record.branch)
            + worktree.is_commit_id(result.get("revision"))
        )
        if row is None or row[index] != "1":
            raise FanoutError(f"invalid retirement result for {path}")


class Manager[B: Batch]:
    """Override policy hooks for a project while sharing the journal and Git lifecycle."""

    policy = "gitfanout"
    legacy_statuses: frozenset[str] = frozenset[str]()
    completion = "Local batch complete."
    resume_note = ""

    def add_options(self, parser: argparse.ArgumentParser) -> None:
        """Extend the init and complete parsers."""

    def options(self, root: Path, args: BatchArgs, /) -> dict[str, object]:
        """Return the project fields to persist at initialization."""
        del root, args
        return {}

    def validate_options(self, state: B) -> None:
        """Validate project fields before the first save and on each reload."""

    def repair(self, root: Path) -> None:
        """Repair derived inputs before the explicit commit, if any."""

    def validate(self, root: Path, state: B) -> None:
        """Raise on a failed check. The caller verifies the exact commit after return."""

    def completed_revision(self, state: B) -> str | None:
        return state.get("revision")

    def _load(self, path: Path, root: Path) -> B:
        return self._validated(read_json(path), path, root)

    def _phase(self, status: object) -> int:
        if not isinstance(status, str) or status not in _STATUSES | self.legacy_statuses:
            raise FanoutError("invalid batch status")
        return _journal.PHASES.get(status, _journal.LEGACY)

    def _advance(
        self,
        state: B,
        path: Path,
        event: Literal["Merged", "Joined", "Validated", "Recorded", "Settled"],
    ) -> None:
        """Commit the next HoldFast phase only after the corresponding operation succeeded."""
        phase = self._phase(state["status"])
        same = "revision" in state and state["revision"] == state.get("validated_revision")
        full = len(state["lanes"]) == len(state["retired"])
        code = _journal.NEXT[event][4 * phase + 2 * same + full]
        if code == "0":
            raise FanoutError(f"invalid batch transition from {state['status']} on {event}")
        state["status"] = _journal.STATES[int(code)]
        _save(path, state)

    def _validated(self, value: dict[str, object], path: Path, root: Path) -> B:
        """Check new and persisted batches at the same boundary before use."""
        header = worktree._code(
            _journal.HEADER,
            type(value.get("version")) is int and value["version"] == 1,
            value.get("root") == str(root),
            value.get("batch") == path.parent.name,
            "policy" in value,
            value.get("policy") == self.policy,
            self.policy != "gitfanout",
            worktree.is_commit_id(value.get("base")),
            value.get("branch") == "main",
        )
        if header == "1":
            raise ValueError("unsupported fanout journal")
        if header == "2":
            raise ValueError("journal belongs to a different integration checkout or batch")
        if header == "3":
            raise ValueError("journal belongs to a different validation policy")
        if header == "4":
            raise FanoutError("invalid local base")
        if header != "0":
            raise FanoutError("invalid batch branch")
        phase = self._phase(value.get("status"))
        for key in ("revision", "validated_revision"):
            if key in value and not worktree.is_commit_id(value[key]):
                raise ValueError(f"invalid local {key}")
        agreed = "revision" in value and value["revision"] == value.get("validated_revision")
        column = 4 * phase + 2 * (self.policy != "gitfanout") + agreed
        # Check revision errors before the optional lists, even for a malformed journal.
        _batch_error(column, 0, 0, 0)
        for key in ("deferred", "changed_paths"):
            items = value.get(key, [] if key == "changed_paths" else None)
            if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
                raise ValueError(f"invalid batch {key} list")
        _validate_workers(root, value, column)
        state = cast("B", value)
        self.validate_options(state)
        return state

    def initialize(self, root: Path, args: BatchArgs, *, allow_dirty: bool = False) -> B:
        if _git(root, "symbolic-ref", "HEAD") != "refs/heads/main":
            raise ValueError(
                "initialize completion on main; select the worktree as a worker to merge and retire"
            )
        path = _location(root, args.batch) / "state.json"
        if retire._lexists(path):
            raise ValueError(f"batch already exists: {path}")
        extras = self.options(root, args)
        base = _no_git_op(root) if allow_dirty else _clean(root)
        paths = [*args.worktree, *args.host_worktree]
        if len({worker.resolve() for worker in paths}) != len(paths):
            raise ValueError("a worktree may appear only once in a batch")
        for worker in paths:
            if worker.resolve() == root:
                raise ValueError("integration checkout cannot be its own worker")
        records = worktree.registered(root) if paths else []
        lanes = [
            _clean_snapshot(root, worker, owned=owned, records=records)
            for owned, selected in ((True, args.worktree), (False, args.host_worktree))
            for worker in selected
        ]
        _check_merge_paths(root, base, lanes)
        fields: dict[str, object] = {
            **extras,
            "policy": self.policy,
            "version": 1,
            "batch": args.batch,
            "root": str(root),
            "base": base,
            "branch": "main",
            "deferred": list(args.defer),
            "lanes": [retire.record_dict(lane) for lane in lanes],
            "retired": {},
            "status": "initialized",
        }
        state = self._validated(fields, path, root)
        _save(path, state)
        return state

    def integrate(self, root: Path, state: B, path: Path) -> None:
        head = _checkout(root, state)
        if _journal.ACTIONS[2 * self._phase(state["status"])] != "1":
            raise ValueError("batch already integrated, use finish to resume")
        lanes = [retire.validate_record(raw) for raw in state["lanes"]]
        # A resumed batch may predate the path check or have a different main tip.
        _check_merge_paths(root, head, lanes)
        for index, lane in enumerate(lanes):
            if lane.path in state["retired"]:
                continue
            current = _clean_snapshot(root, Path(lane.path), owned=lane.owned)
            if current != lane:
                raise ValueError(f"worker handoff changed; create a new batch: {lane.path}")
            # An already integrated lane permits authored integrator edits on resume.
            if _git(root, "merge-base", lane.head, "HEAD") == lane.head:
                continue
            _clean(root)
            message = _merge_message(root, lane)
            try:
                _git(root, "merge", "--no-ff", "--no-overwrite-ignore", "-m", message, lane.head)
            except worktree.WorktreeError as err:
                raise _MergeError(
                    f"could not merge {lane.branch or lane.lane} ({lane.head}) into {root}\n"
                    f"{err}\nRun git status on main. Resolve and commit any conflicts."
                ) from err
            if index + 1 < len(lanes):
                self._advance(state, path, "Merged")
        self._advance(state, path, "Joined")

    def _prepare(
        self, root: Path, paths: list[str], message: str | None, *, require_clean: bool = True
    ) -> str:
        """Preview and commit only the requested paths after project repair."""
        _check_edits(paths, message)
        _no_git_op(root)
        normalized = [_selected_file(root, name) for name in paths]
        if normalized:
            if _git(root, "diff", "--cached", "--name-only"):
                raise ValueError(
                    "index already contains staged changes; commit or unstage them first"
                )
            print(_git(root, "status", "--short", "--untracked-files=all"), flush=True)
            for relative in normalized:
                _preview(root, relative)
            _git(root, "--literal-pathspecs", "add", "--", *normalized)
        self.repair(root)
        if message is not None:
            _no_git_op(root)
            _commit_edits(root, normalized, message)
        if not require_clean:
            return _no_git_op(root)
        try:
            return _clean(root)
        except ValueError as err:
            raise ValueError(
                f"{err}\nInspect diffs and commit by path before rerunning fanout finish."
            ) from err

    def settle(self, root: Path, state: B, path: Path, args: BatchArgs) -> str:
        if path != root / "out" / "fanout" / state["batch"] / "state.json":
            raise FanoutError("unexpected batch path")
        facts = (state["status"] == "retiring", bool(args.path), args.message is not None)
        if _decision(_journal.INSPECT, *facts):
            head = _git(root, "rev-parse", "HEAD")
            checked = state.get("validated_revision")
            if _decision(_journal.REUSE, *facts, state.get("revision") == checked, checked == head):
                _clean(root)
                return head
        revision = self._prepare(root, args.path, args.message)
        self.validate(root, state)
        return revision

    def finish(self, root: Path, state: B, path: Path, args: BatchArgs) -> bool:
        _check_edits(args.path, args.message)
        action = _journal.ACTIONS[2 * self._phase(state["status"]) + 1]
        if action == "1":
            self.integrate(root, state, path)
        elif action in ("2", "3"):
            _checkout(root, state)
        else:
            raise FanoutError("invalid batch action")
        if action == "3":
            head = _clean(root)
            revision = self.completed_revision(state)
            if revision != head:
                raise ValueError("completed batch inputs changed; initialize a new batch")
            return True
        revision = self.settle(root, state, path, args)
        _settled(root, state, revision)
        state["changed_paths"] = _changed_paths(root, state["base"], revision)
        state["validated_revision"] = revision
        state["revision"] = revision
        self._advance(state, path, "Validated")
        for index, raw in enumerate(state["lanes"]):
            if index > 0:
                _settled(root, state, revision)
            lane = retire.validate_record(raw)
            _git(root, "merge-base", "--is-ancestor", lane.head, revision)
            if lane.path not in state["retired"]:
                state["retired"][lane.path] = retire.retire(
                    root,
                    lane,
                    revision,
                    path.parent / "retained",
                )
                self._advance(state, path, "Recorded")
        if state["lanes"]:
            _settled(root, state, revision)
        self._advance(state, path, "Settled")
        return True

    def complete(self, root: Path, args: BatchArgs, path: Path) -> B:
        """Initialize, integrate, repair, run scoped preparation and retire in one command."""
        _check_edits(args.path, args.message)
        if args.path and (args.worktree or args.host_worktree):
            raise ValueError(
                "--path and --message cannot be combined with worker lanes in complete; "
                "merge clean lanes first, then resume with fanout finish --path ... --message ..."
            )
        state = self.initialize(root, args, allow_dirty=bool(args.path))
        self.finish(root, state, path, args)
        return state

    def _add_init_args(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--worktree",
            metavar="PATH",
            action="append",
            type=Path,
            default=[],
            help="batch-owned worktree to integrate and retire (repeatable)",
        )
        parser.add_argument(
            "--host-worktree",
            metavar="PATH",
            action="append",
            type=Path,
            default=[],
            help="host-owned worktree to integrate and retain (repeatable)",
        )
        self.add_options(parser)
        parser.add_argument(
            "--defer",
            metavar="CHECK",
            action="append",
            default=[],
            help="record a deferred acceptance check",
        )

    def main(
        self,
        argv: list[str] | None = None,
        *,
        find_root: Callable[[], Path],
        prog: str = "gitfanout",
        resume: str = "-m gitfanout",
    ) -> int:
        parser = argparse.ArgumentParser(allow_abbrev=False, prog=prog, description=__doc__)
        subs = parser.add_subparsers(dest="command", required=True)
        init = subs.add_parser(
            "init",
            allow_abbrev=False,
            help="record completed worker handoffs and batch ownership",
        )
        self._add_init_args(init)
        joining = subs.add_parser(
            "integrate",
            allow_abbrev=False,
            help="merge recorded worker commits, stopping on conflicts",
        )
        finishing = subs.add_parser(
            "finish", allow_abbrev=False, help="repair, validate and retire"
        )
        completing = subs.add_parser(
            "complete",
            allow_abbrev=False,
            help="init, integrate and finish a batch in one command",
        )
        self._add_init_args(completing)
        for sub in (finishing, completing):
            sub.add_argument(
                "--path",
                metavar="FILE",
                action="append",
                default=[],
                help="individual file to stage and commit",
            )
            sub.add_argument(
                "--message",
                metavar="TEXT",
                help="commit message for explicitly selected --path files",
            )
        status = subs.add_parser("status", allow_abbrev=False, help="read only the local journal")
        status.add_argument("--json", action="store_true", help="print only the journal as JSON")
        for sub in (init, joining, finishing, completing, status):
            sub.add_argument("batch", help="name of the local integration batch")
        args = parser.parse_args(argv, namespace=BatchArgs())
        new_batch: Path | None = None
        try:
            root = find_root().resolve()
            access = (
                nullcontext(_location(root, args.batch))
                if args.command == "status"
                else _exclusive(root, args.batch)
            )
            with access as directory:
                path = directory / "state.json"
                if args.command == "init":
                    state = self.initialize(root, args)
                elif args.command == "complete":
                    if not retire._lexists(path):
                        new_batch = path
                    state = self.complete(root, args, path)
                    print(self.completion)
                else:
                    state = self._load(path, root)
                    if args.command == "integrate":
                        self.integrate(root, state, path)
                    elif args.command == "finish":
                        self.finish(root, state, path, args)
                        print(self.completion)
                print(json.dumps(state, indent=2))
                if args.command != "status" or not args.json:
                    print(f"Journal: {path}")
        except (OSError, ValueError, subprocess.SubprocessError) as err:
            print(f"fanout failed: {err}", file=sys.stderr)
            if isinstance(err, _MergeError) or (new_batch is not None and new_batch.exists()):
                runner = "python" if sys.platform == "win32" else "python3"
                action = "integrate" if args.command == "integrate" else "finish"
                print(
                    f"Resume after resolving with: {runner} {resume} {action} {args.batch}",
                    file=sys.stderr,
                )
                if self.resume_note and action == "finish":
                    print(self.resume_note, file=sys.stderr)
            return 1
        return 0
