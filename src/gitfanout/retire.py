# SPDX-License-Identifier: Apache-2.0
# Adapted from FreeHold and HoldFast by Edward Miller. See NOTICE for provenance.
"""Retain outputs and retire an explicitly handed-off local Git worktree."""

import hashlib
import json
import ntpath
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Literal, Never

from . import _journal, worktree
from .atomic import read_json, write_json
from .worktree import _decision


class RetirementError(ValueError):
    """A retirement cannot establish ownership, integration or safe retention."""


@dataclass(frozen=True)
class LaneRecord:
    """Immutable handoff identity; ownership is declared by the batch integrator."""

    path: str
    head: str
    branch: str | None
    owned: bool
    lane: str
    lane_root: str
    primary: str
    admin: str
    log_root: str | None = None


_REQUIRED_FIELDS = frozenset(field.name for field in fields(LaneRecord)) - {"log_root"}


@dataclass(slots=True)
class _Retention:
    guest: Callable[[LaneRecord, str, Path], dict[str, object]] | None = None
    log_root: Callable[[], str | None] | None = None


_policy = _Retention()


def configure(
    *,
    guest: Callable[[LaneRecord, str, Path], dict[str, object]] | None = None,
    log_root: Callable[[], str | None] | None = None,
) -> None:
    """Bind guest retention once at application startup. Standalone Git uses host retention only."""
    _policy.guest = guest
    _policy.log_root = log_root


def _guest(record: LaneRecord, batch: str, root: Path) -> dict[str, object]:
    if _policy.guest is None:
        return {}
    return _policy.guest(record, batch, root)


def record_dict(record: LaneRecord) -> dict[str, object]:
    """Preserve the serialized handoff and archive keys of journals without a log root."""
    data = asdict(record, dict_factory=dict[str, object])
    if record.log_root is None:
        del data["log_root"]
    return data


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or "\0" in value:
        raise RetirementError(f"invalid lane {label}")
    return value


def _absolute(value: object, label: str) -> str:
    name = _text(value, label)
    path = Path(name)
    if not _decision(_journal.HANDOFF, path.is_absolute(), ".." in path.parts):
        raise RetirementError(f"invalid lane {label}")
    return name


def _lane(value: object) -> str:
    name = _text(value, "name")
    if name in {".", ".."} or any(c in name for c in "/\\:") or ntpath.isreserved(name):
        raise RetirementError("invalid lane name")
    return name


def validate_record(value: object) -> LaneRecord:
    """Reject malformed persisted input before interpreting it as a filesystem path."""
    if not isinstance(value, dict) or value.keys() - {"log_root"} != _REQUIRED_FIELDS:
        raise RetirementError("invalid lane record fields")
    branch = value.get("branch")
    logs = value.get("log_root")
    owned = value.get("owned")
    if not isinstance(owned, bool):
        raise RetirementError("invalid lane ownership")
    head = value.get("head")
    if not worktree.is_commit_id(head):
        raise RetirementError("invalid lane commit")
    return LaneRecord(
        path=_absolute(value.get("path"), "path"),
        head=head,
        branch=None if branch is None else _text(branch, "branch"),
        owned=owned,
        lane=_lane(value.get("lane")),
        lane_root=_text(value.get("lane_root"), "root"),
        primary=_absolute(value.get("primary"), "primary"),
        admin=_absolute(value.get("admin"), "admin"),
        log_root=None if logs is None else _text(logs, "log root"),
    )


def _git(root: Path, *args: str, allowed: tuple[int, ...] = (0,)) -> bytes:
    try:
        return worktree._git(root, *args, allowed=allowed)
    except worktree.WorktreeError as exc:
        raise RetirementError(str(exc)) from exc


def _registered(root: Path) -> list[worktree.Worktree]:
    try:
        return worktree.registered(root)
    except worktree.WorktreeError as exc:
        raise RetirementError(str(exc)) from exc


def _plain(path: Path) -> None:
    """Reject paths redirected by a link or a Windows junction."""
    # Archive parents may not exist yet. Propagate other resolution errors before any move.
    if not path.is_absolute() or Path(os.path.realpath(path, strict=os.path.ALLOW_MISSING)) != path:
        raise RetirementError(f"path redirects or is not absolute: {path}")
    for part in (path, *path.parents):
        if part.is_symlink() or part.is_junction():
            raise RetirementError(f"path contains a link or junction: {part}")


def _lexists(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError, NotADirectoryError:
        return False
    return True


def _contained(owner: Path, path: Path) -> None:
    _plain(owner)
    _plain(owner / worktree.DIRECTORY)
    _plain(path)
    if (
        path.parent != owner / worktree.DIRECTORY
        or path.is_mount()
        or (owner / worktree.DIRECTORY).is_mount()
    ):
        raise RetirementError(
            f"retirement requires a direct child of {owner / worktree.DIRECTORY}: {path}"
        )


def _clean(path: Path) -> None:
    if _git(path, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none"):
        raise RetirementError(f"worker is dirty, including untracked files: {path}")


def _unlistable(error: OSError) -> Never:
    raise RetirementError(
        f"directory cannot be listed: {error.filename} ({error.strerror or error})"
    ) from error


def _entries(directory: Path) -> list[str]:
    """List possible locks, accepting missing directories and propagating other errors."""
    try:
        return [entry.name for entry in directory.iterdir()]
    except FileNotFoundError, NotADirectoryError:
        return []
    except OSError as error:
        _unlistable(error)


def _tree_safe(path: Path, *, checkout: bool = False, collect: bool = True) -> list[Path]:
    """Keep internal directory links with their targets without traversing them.

    An unreadable directory may hide a nested repository or producer lock.
    Use os.walk to distinguish directory links from ordinary file links.
    Guest lock selectors need the entries. Host safety checks only need validation.
    """
    found: list[Path] = []
    if not _lexists(path):
        return found
    _plain(path)
    for directory, dirs, files in os.walk(path, onerror=_unlistable, followlinks=False):
        current = Path(directory)
        for name in dirs[:]:
            child = current / name
            if checkout and name == ".git":
                raise RetirementError(f"nested repository must be retained separately: {child}")
            if child.is_junction() or child.is_mount():
                raise RetirementError(f"output directory redirects or is mounted: {child}")
            if child.is_symlink():
                code = worktree._code(
                    _journal.FOLLOW, child.readlink().is_absolute(), name.endswith(".lock")
                )
                if code != "1" or not child.resolve(strict=True).is_relative_to(path):
                    raise RetirementError(f"output directory redirects outside its tree: {child}")
                # Python venv lib64 -> lib is retained by the enclosing rename.
                # Its real target is traversed, and its locks held, independently below.
                dirs.remove(name)
            elif collect:
                found.append(child)
        if checkout and current != path and ".git" in files:
            raise RetirementError(f"nested checkout must be retired separately: {current / '.git'}")
        if collect:
            found.extend(current / name for name in files)
    return found


def _require_removable(record: worktree.Worktree, *, owned: bool = True) -> None:
    code = worktree._code(_journal.AVAILABILITY, owned, record.locked, record.prunable)
    if code != "0":
        state = "locked" if code == "1" else "unavailable"
        reason = record.lock_reason if code == "1" else record.prunable_reason
        detail = f" ({reason!r})" if reason is not None else ""
        raise RetirementError(f"worktree is {state}{detail}: {record.path}")


def snapshot(
    root: Path,
    path: Path,
    owned: bool = True,
    *,
    records: list[worktree.Worktree] | None = None,
) -> LaneRecord:
    """Freeze Git's identity for one explicitly selected, available worker checkout."""
    _plain(path)
    try:
        if records is None:
            records = worktree.registered(root)
        owner = worktree._primary_from_records(records)
        record = next((item for item in records[1:] if Path(item.path) == path), None)
        if record is None:
            raise RetirementError(f"not a dedicated registered checkout: {path}")
        _require_removable(record, owned=owned)
        verified, admin = worktree._verify_details(
            root,
            path,
            record.head,
            branch=record.branch,
            exact=True,
            _records=records,
        )
        if verified["branch"] != record.branch:
            raise RetirementError("worker branch changed during handoff")
        if owned:
            _contained(owner, path)
        return LaneRecord(
            str(path),
            record.head,
            record.branch,
            owned,
            _lane(record.lane),
            _text(record.lane_root, "root"),
            str(owner),
            str(admin.resolve()),
            _policy.log_root() if _policy.log_root else None,
        )
    except worktree.WorktreeError as exc:
        raise RetirementError(str(exc)) from exc


def _write(path: Path, value: dict[str, object]) -> None:
    _plain(path)
    write_json(path, value)


def _archive(root: Path, record: LaneRecord, archive_root: Path) -> tuple[Path, str]:
    _plain(root)
    _plain(archive_root)
    allowed = root / "out" / "fanout"
    code = worktree._code(
        _journal.ARCHIVE,
        archive_root.is_relative_to(allowed),
        archive_root == allowed,
        archive_root.is_relative_to(record.path),
    )
    if code == "1":
        raise RetirementError(f"retention destination must be beneath {allowed}")
    if code != "0":
        raise RetirementError("retention destination is inside the retiring worktree")
    encoded = json.dumps(record_dict(record), sort_keys=True).encode()
    digest = hashlib.sha256(encoded).hexdigest()[:16]
    destination = archive_root / f"{record.lane}-{digest}"
    _plain(destination)
    # Include the integration identity: equal batch labels in separate checkouts do
    # not share a native archive. Only the native helper examines native outputs.
    batch = hashlib.sha256(str(archive_root).encode()).hexdigest()[:20]
    return destination, batch


def _check_identity(
    root: Path,
    record: LaneRecord,
    revision: str,
    *,
    records: list[worktree.Worktree] | None = None,
) -> bool:
    """Return whether the original checkout remains; never repair changed identity."""
    try:
        if records is None:
            records = worktree.registered(root)
        if str(worktree._primary_from_records(records)) != record.primary:
            raise RetirementError("record belongs to another primary checkout")
        path = Path(record.path)
        _contained(Path(record.primary), path)
        if root.resolve() == path:
            raise RetirementError("the integration checkout cannot retire itself")
        if record.head != revision:
            _git(root, "merge-base", "--is-ancestor", record.head, revision)
        matches = [item for item in records if Path(item.path) == path]
        if not matches:
            if _lexists(path):
                raise RetirementError("removed worktree path has been recreated")
            return False
        current = matches[0]
        _require_removable(current)
        if not _decision(
            _journal.WORKER,
            current.head == record.head,
            current.branch == record.branch,
            current.lane == record.lane,
            current.lane_root == record.lane_root,
        ):
            raise RetirementError("worker HEAD, branch or output lane changed after handoff")
        verified = snapshot(root, path, owned=True, records=records)
        if verified != record:
            raise RetirementError("worker administrative identity changed after handoff")
        for item in records:
            child = Path(item.path)
            if child != path and child.is_relative_to(path):
                raise RetirementError(f"nested registered worktree must remain: {child}")
        operation = worktree._operation_in_progress(Path(verified.admin))
        if operation is not None:
            raise RetirementError(f"unfinished Git operation in worker: {operation}")
        _clean(path)
        _tree_safe(path, checkout=True, collect=False)
    except worktree.WorktreeError as exc:
        raise RetirementError(str(exc)) from exc
    return True


def _branch_safe(
    root: Path,
    record: LaneRecord,
    revision: str,
    *,
    removing: bool,
    records: list[worktree.Worktree] | None = None,
) -> bool:
    if record.branch is None:
        return False
    ref = f"refs/heads/{record.branch}"
    current = _git(root, "rev-parse", "--verify", "--quiet", ref, allowed=(0, 1)).decode().strip()
    code = worktree._code(
        _journal.BRANCH, removing, bool(current), current == record.head, current == revision
    )
    if code == "0":
        return False
    if code == "3":
        raise RetirementError("worker branch disappeared before removal")
    if code == "2":
        _git(root, "merge-base", "--is-ancestor", current, revision)
    elif code != "1":
        raise RetirementError("worker branch changed after handoff")
    for item in records if records is not None else _registered(root):
        if not _decision(
            _journal.FREE_BRANCH, item.branch == record.branch, removing, item.path == record.path
        ):
            raise RetirementError(f"worker branch is checked out at {item.path}")
    return True


def _retain_host(path: Path, destination: Path, retaining: Callable[[str], None]) -> None:
    """Record ignored outputs before moving them, ancestors first.

    Git may list both a directory with its own ignore rules and its contents.
    Skip entries already moved with their parent during this pass.
    """
    ignored = _git(
        path,
        "ls-files",
        "--others",
        "--ignored",
        "--exclude-standard",
        "--directory",
        "-z",
    )
    entries: list[Path] = []
    for raw in ignored.split(b"\0"):
        if not raw:
            continue
        relative = Path(os.fsdecode(raw).rstrip("/"))
        if not worktree._relative(relative):
            raise RetirementError("Git returned an escaping ignored output")
        entries.append(relative)
    moved: set[Path] = set()
    for relative in sorted(entries, key=lambda entry: entry.parts):
        if not moved.isdisjoint(relative.parents):
            continue
        source, target = path / relative, destination / "checkout" / relative
        _plain(source.parent)
        _plain(target)
        original = source.lstat()
        if source.is_dir():
            _tree_safe(source, collect=False)
        if _lexists(target):
            raise RetirementError(
                f"retained output already exists; review before resuming: {target}"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        retaining(str(target))
        # Recording a move can take time. Recheck both paths before renaming.
        _plain(source.parent)
        if not os.path.samestat(original, source.lstat()):
            raise RetirementError(f"ignored output changed during retention: {source}")
        _plain(target.parent)
        if _lexists(target):
            raise RetirementError(f"retained output appeared during retention: {target}")
        source.rename(target)
        moved.add(relative)


def _receipt(path: Path, record: LaneRecord, revision: str) -> dict[str, object]:
    _plain(path)
    if not _lexists(path):
        return {"record": record_dict(record), "revision": revision, "phase": "prepared"}
    try:
        loaded = read_json(path)
    except ValueError as exc:
        raise RetirementError(f"invalid retirement receipt: {exc}") from exc
    if validate_record(loaded.get("record")) != record:
        raise RetirementError("retirement receipt belongs to another handoff")
    if not worktree.is_commit_id(loaded.get("revision")):
        raise RetirementError("invalid retirement receipt revision")
    _phase_row(loaded.get("phase"))
    return loaded


def _advance(
    path: Path, receipt: dict[str, object], event: Literal["BeginRemoval", "EndRemoval", "Finalize"]
) -> None:
    phase = receipt.get("phase")
    if not isinstance(phase, str) or phase not in _journal.NEXT_RECEIPT:
        raise RetirementError("invalid retirement receipt phase")
    code = _journal.NEXT_RECEIPT[phase][_journal.RECEIPT_EVENTS[event]]
    if code == "0":
        raise RetirementError(f"invalid retirement transition from {phase} on {event}")
    receipt["phase"] = _journal.RECEIPTS[int(code)]
    _write(path, receipt)


def _phase_row(phase: object) -> str:
    if not isinstance(phase, str) or phase not in _journal.RECOVERY:
        raise RetirementError("invalid retirement receipt phase")
    return _journal.RECOVERY[phase]


def _recovery(phase: object, present: bool, branch: bool) -> tuple[bool, bool]:
    """Return permission to remove the worker and to recheck the branch for pruning."""
    code = _phase_row(phase)[2 * present + branch]
    if code == "4":
        raise RetirementError("missing worker has no durable removal receipt")
    if code == "5":
        raise RetirementError("removed worktree has been recreated")
    if code == "6":
        raise RetirementError("retired worker branch has been recreated")
    if code not in "0123":
        raise RetirementError("invalid recovery decision")
    return code in "23", code in "13"


def _retained_paths(value: object, *, checkout: Path | None = None) -> list[str]:
    """Validate host destinations locally. A guest uses its own filesystem namespace."""
    if not isinstance(value, dict):
        raise RetirementError("invalid native retention receipt")
    entries = value.get("retained", [])
    if not isinstance(entries, list):
        raise RetirementError("invalid retained output paths")
    paths: list[str] = []
    for entry in entries:
        if not isinstance(entry, str) or not entry or "\0" in entry:
            raise RetirementError("invalid retained output path")
        if checkout is not None:
            path = Path(entry)
            if ".." in path.parts or checkout not in path.parents:
                raise RetirementError("invalid retained output path")
            _plain(path.parent)
        paths.append(entry)
    return paths


def retire(root: Path, record: LaneRecord, revision: str, archive_root: Path) -> dict[str, object]:
    """Retain outputs, remove one worktree, then prune only its unchanged merged branch.

    A durable receipt precedes removal. If interrupted after Git removes the checkout,
    a retry recognizes that receipt and still checks branch identity and ancestry.
    The receipt names each host output before it moves, and a retry keeps the native
    outputs an earlier pass moved, so a retirement interrupted while retaining still
    records each output once. Refusals preserve everything that has not already been
    safely archived.
    """
    validate_record(record_dict(record))
    if not record.owned:
        return {"status": "retained-host-managed", "path": record.path, "branch": record.branch}
    revision = worktree._commit(root, revision)
    destination, batch = _archive(root, record, archive_root)
    receipt_path = destination / "retirement.json"
    receipt = _receipt(receipt_path, record, revision)
    retained = _retained_paths(receipt, checkout=destination / "checkout")
    kept = _retained_paths(receipt.get("native", {}))
    records = _registered(root)
    present = _check_identity(root, record, revision, records=records)
    branch_exists = _branch_safe(root, record, revision, removing=present, records=records)
    remove, prune = _recovery(receipt["phase"], present, branch_exists)
    destination.mkdir(parents=True, exist_ok=True)
    if remove:
        _write(receipt_path, receipt)
        # A resumed native pass no longer finds the outputs an earlier one moved.
        native = _guest(record, batch, root)
        added = _retained_paths(native)
        if kept:
            native = {**native, "retained": list(dict.fromkeys(kept + added))}
        receipt["native"] = native
        _write(receipt_path, receipt)
        # Each host output is recorded once, before it moves, so a pass interrupted on
        # either side of a rename resumes with its target named, and an output still in
        # place moves to that target then; a target whose output had gone is dropped.
        receipt["retained"] = retained

        def retaining(target: str) -> None:
            if target not in retained:
                retained.append(target)
                _write(receipt_path, receipt)

        _retain_host(Path(record.path), destination, retaining)
        receipt["retained"] = [target for target in retained if _lexists(Path(target))]
        fresh = _registered(root)
        if not _check_identity(root, record, revision, records=fresh):
            raise RetirementError("worker disappeared during retention")
        _branch_safe(root, record, revision, removing=True, records=fresh)
        _advance(receipt_path, receipt, "BeginRemoval")
        # Git's removal check permits ignored paths. A late writer must keep its outputs.
        if _git(Path(record.path), "ls-files", "--others", "--ignored", "--exclude-standard", "-z"):
            raise RetirementError("new ignored outputs appeared during retention")
        _git(root, "worktree", "remove", "--", record.path)
        _advance(receipt_path, receipt, "EndRemoval")
    if prune and record.branch is not None and _branch_safe(root, record, revision, removing=False):
        _git(root, "branch", "-d", "--", record.branch)
    receipt["revision"] = revision
    _advance(receipt_path, receipt, "Finalize")
    return {
        "status": "retired",
        "path": record.path,
        "branch": record.branch,
        "archive": str(destination),
        "native": receipt.get("native"),
        "retained": receipt.get("retained", []),
        "revision": revision,
    }
