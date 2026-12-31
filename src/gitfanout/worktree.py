# SPDX-License-Identifier: Apache-2.0
# Adapted from FreeHold and HoldFast. Copyright 2026 Edward Miller.
"""Provision isolated Git worktrees beneath the primary checkout's .worktrees directory."""

import argparse
import ntpath
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from itertools import batched
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Final, Literal, TypedDict, TypeGuard
lazy import json
lazy import shutil
lazy import subprocess

from . import _journal
lazy from .bootstrap import require_git

DIRECTORY: Final = ".worktrees"
_SLUG = re.compile(_journal.LANE)
_COMMIT = re.compile(_journal.OID)
_GIT_OVERRIDES = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_IMPLICIT_WORK_TREE",
        "GIT_PREFIX",
        "GIT_COMMON_DIR",
        "GIT_INDEX_FILE",
        "GIT_NAMESPACE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_SHALLOW_FILE",
        "GIT_GRAFT_FILE",
        "GIT_LITERAL_PATHSPECS",
        "GIT_GLOB_PATHSPECS",
        "GIT_NOGLOB_PATHSPECS",
        "GIT_ICASE_PATHSPECS",
    }
)


class WorktreeError(ValueError):
    """A worktree cannot be provisioned or verified without guessing."""


class WorktreeSummary(TypedDict, closed=True):
    """Verified checkout identity returned by create and verify."""

    path: str
    base: str
    head: str
    branch: str | None
    exact_base: bool
    lane: str | None
    lane_root: str | None


@dataclass(frozen=True)
class Worktree:
    """Git's registered checkout, including records whose directory is missing.

    The lane comes from Git's metadata. The default lane root is the checkout
    itself. An integration can report a separate build root for each lane.
    Both fields are None for a registration whose directory is gone.
    """

    path: str
    head: str = ""
    branch: str | None = None
    bare: bool = False
    locked: bool = False
    prunable: bool = False
    lane: str | None = None
    lane_root: str | None = None
    lock_reason: str | None = None
    prunable_reason: str | None = None


def is_commit_id(value: object) -> TypeGuard[str]:
    """Check the full hexadecimal spelling of a SHA-1 or SHA-256 Git object ID."""
    return isinstance(value, str) and _COMMIT.fullmatch(value) is not None


def _operation_in_progress(admin: Path) -> str | None:
    """Detect unfinished operations even if the checkout has no uncommitted changes."""
    for name in (
        "MERGE_HEAD",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
        "rebase-merge",
        "rebase-apply",
        "sequencer",
        "BISECT_LOG",
    ):
        try:
            (admin / name).lstat()
        except FileNotFoundError:
            continue
        return name
    return None


def _discover() -> Path:
    value = _git(Path.cwd(), "rev-parse", "--show-toplevel")
    return _path(os.fsdecode(value).removesuffix("\n"))


def _pointer(path: Path) -> str:
    pointer = path / ".git"
    if not pointer.is_file():
        return ""
    return os.fsdecode(pointer.read_bytes()).removeprefix("gitdir: ").rstrip("\r\n")


def _default_lane(path: Path) -> tuple[str | None, str | None]:
    if not (path / ".git").exists():
        return None, None
    admin = PurePosixPath(_pointer(path).replace("\\", "/"))
    lane = admin.name if admin.parent.name == "worktrees" else ""
    return lane, str(path)


def _git_overlay(path: Path) -> dict[str, str]:
    if sys.platform != "win32" and PureWindowsPath(target := _pointer(path)).is_absolute():
        return {"GIT_DIR": str(_windows_path(target)), "GIT_WORK_TREE": str(path)}
    return {}


def _executable(name: str = "git") -> str:
    # Windows can search the current checkout before the directories on PATH.
    git = shutil.which("git.exe" if sys.platform == "win32" and name == "git" else name)
    if git is None or not Path(git).is_absolute():
        raise WorktreeError("Git executable must be available on an absolute PATH entry")
    return git


type BranchInsert = Callable[[bytearray, int, int, bool], int]
type ChangeScan = Callable[[bytes, tuple[str, ...]], bytes]


@dataclass(slots=True)
class _Hooks:
    discover: Callable[[], Path] = _discover
    lane_fields: Callable[[Path], tuple[str | None, str | None]] = _default_lane
    git_env: Callable[[Path], Mapping[str, str]] = _git_overlay
    git_executable: Callable[[], str] = _executable
    insert_branch: BranchInsert | None = None
    scan_changes: ChangeScan | None = None


_hooks = _Hooks()


def configure(
    *,
    find_root: Callable[[], Path] = _discover,
    lane_fields: Callable[[Path], tuple[str | None, str | None]] = _default_lane,
    git_env: Callable[[Path], Mapping[str, str]] = _git_overlay,
    git_executable: Callable[[], str] = _executable,
    insert_branch: BranchInsert | None = None,
    scan_changes: ChangeScan | None = None,
) -> None:
    """Install a project's process-wide callbacks at startup. No arguments restores defaults."""
    _hooks.discover = find_root
    _hooks.lane_fields = lane_fields
    _hooks.git_env = git_env
    _hooks.git_executable = git_executable
    _hooks.insert_branch = insert_branch
    _hooks.scan_changes = scan_changes


def find_root() -> Path:
    """Resolve the checkout used when the caller has not supplied an explicit repository."""
    return _hooks.discover()


def _checkout_env(root: Path) -> dict[str, str]:
    """Keep Git and project checks in this checkout, even when called from a Git hook."""
    env = {key: value for key, value in os.environ.items() if key not in _GIT_OVERRIDES}
    env.update(_hooks.git_env(root))
    return env


def _git(
    root: Path,
    *args: str,
    allowed: tuple[int, ...] = (0,),
    stdin: bytes | None = None,
) -> bytes:
    if os.environ.get("VOS_GIT_DIR", ""):
        raise WorktreeError(
            "unset VOS_GIT_DIR before using worktree commands; each checkout "
            "must resolve its own Git administrative directory"
        )
    executable = _hooks.git_executable()
    if not Path(executable).is_absolute():
        executable = _executable(executable)
    try:
        require_git(executable)
    except ValueError as exc:
        raise WorktreeError(str(exc)) from exc
    done = subprocess.run(  # noqa: S603 - trusted Git executable, separate argv, no shell
        [executable, "-C", str(root), *args],
        capture_output=True,
        env={
            **_checkout_env(root),
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
        },
        input=stdin,
        check=False,
        timeout=60,
    )
    if done.returncode not in allowed:
        detail = done.stderr.decode("utf-8", errors="replace").strip()
        # Merge reports conflicting paths on stdout. Other commands can emit binary data.
        if args[0] == "merge" and done.stdout:
            detail = f"{done.stdout.decode('utf-8', errors='replace').strip()}\n{detail}".strip()
        raise WorktreeError(detail or f"git {args[0]} exited {done.returncode}")
    return done.stdout


def _windows_path(value: str) -> Path:
    bridge = shutil.which("wslpath")
    if bridge is None:
        raise WorktreeError(f"cannot resolve this platform's worktree path: {value}")
    done = subprocess.run(  # noqa: S603 - resolved wslpath binary and a single path argument
        [bridge, "-u", value],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if done.returncode:
        raise WorktreeError(f"cannot translate worktree path: {value}")
    return Path(done.stdout.removesuffix("\n"))


def _path(value: str) -> Path:
    """Translate a Windows registration when Git is being read through WSL."""
    path = Path(value)
    if sys.platform != "win32" and not path.exists():
        # Linux Git can prepend the admin directory to a Windows absolute backlink.
        # Only its own gitdir file may establish that this suffix is a Windows path.
        windows = re.search(r"/([A-Za-z]:/.*)$", value)
        if windows:
            admin = Path(value[: windows.start()])
            pointer = admin / "gitdir"
            if admin.parent.name == "worktrees" and pointer.is_file():
                target = PureWindowsPath(pointer.read_text(encoding="utf-8").removesuffix("\n"))
                if (
                    target.is_absolute()
                    and target.name == ".git"
                    and target.parent == PureWindowsPath(windows[1])
                ):
                    return _path(windows[1])
    if not path.is_absolute() and PureWindowsPath(value).is_absolute():
        path = _windows_path(value)
    if not path.is_absolute():
        raise WorktreeError(f"Git returned a non-absolute worktree path: {value}")
    return path.resolve()


def registered(root: Path) -> list[Worktree]:
    """Parse NUL-delimited porcelain; spaces, newlines and quotes are path content."""
    result: list[Worktree] = []
    for block in _git(root, "worktree", "list", "--porcelain", "-z").split(b"\0\0"):
        if not block:
            continue
        fields: dict[str, str] = {}
        for part in block.split(b"\0"):
            if not part:
                continue
            key, _, value = os.fsdecode(part).partition(" ")
            if key in fields:
                raise WorktreeError(f"Git returned a duplicate worktree field: {key}")
            fields[key] = value
        if "worktree" not in fields:
            raise WorktreeError("Git returned a worktree record without its path")
        branch = fields.get("branch", "").removeprefix("refs/heads/") or None
        where = _path(fields["worktree"])
        lane, lane_root = _hooks.lane_fields(where)
        result.append(
            Worktree(
                str(where),
                fields.get("HEAD", ""),
                branch,
                bare="bare" in fields,
                locked="locked" in fields,
                prunable="prunable" in fields,
                lane=lane,
                lane_root=lane_root,
                lock_reason=fields.get("locked") or None,
                prunable_reason=fields.get("prunable") or None,
            )
        )
    if not result:
        raise WorktreeError("Git returned no worktrees")
    return result


def _primary_from_records(records: Sequence[Worktree]) -> Path:
    """Git lists the main checkout first, even when invoked in a linked checkout."""
    if not records:
        raise WorktreeError("Git returned no worktrees")
    first = records[0]
    if first.bare:
        raise WorktreeError("a bare repository has no primary checkout for .worktrees")
    path = Path(first.path)
    if not path.is_dir():
        raise WorktreeError(f"primary checkout is unavailable: {path}")
    return path


def primary(root: Path, *, records: list[Worktree] | None = None) -> Path:
    """Git lists the main checkout first, even when invoked in a linked checkout."""
    return _primary_from_records(registered(root) if records is None else records)


def _commit_and_paths(root: Path, revision: str, *options: str) -> tuple[str, tuple[Path, ...]]:
    """Ask Git for the checkout paths and the verified commit in one invocation."""
    if not revision or revision.startswith("-") or "\0" in revision:
        raise WorktreeError("--base must name a commit revision")
    query = ("rev-parse", "--path-format=absolute")
    raw = _git(root, *query, *options, "--verify", "--end-of-options", f"{revision}^{{commit}}")
    *paths, oid = raw.removesuffix(b"\n").split(b"\n")
    commit = os.fsdecode(oid)
    if not is_commit_id(commit):
        raise WorktreeError("Git returned an invalid commit ID")
    if len(paths) != len(options):
        # Git separates paths with LF, which can also be part of a filename.
        paths = [_git(root, *query, option).removesuffix(b"\n") for option in options]
    return commit, tuple(_path(os.fsdecode(path)) for path in paths)


def _commit(root: Path, revision: str) -> str:
    return _commit_and_paths(root, revision)[0]


def portable_name(name: str) -> bool:
    """Apply Windows filename restrictions to lane and batch names on every host."""
    return _SLUG.fullmatch(name) is not None


def _branch(root: Path, branch: str) -> None:
    validated = _git(root, "check-ref-format", "--branch", branch).decode("utf-8").strip()
    if validated != branch:
        raise WorktreeError("branch must be a literal fresh branch name")
    for part in branch.split("/"):
        if ntpath.isreserved(part):
            raise WorktreeError(f"branch contains a Windows-reserved component: {part}")


def _code(row: str, *facts: bool) -> str:
    """Read one HoldFast decision in declaration order."""
    index = 0
    for fact in facts:
        index = (index << 1) + fact
    return row[index]


def _decision(row: str, *facts: bool) -> bool:
    return _code(row, *facts) == "1"


def _relative(path: Path, *, edit: str | None = None) -> bool:
    """Project a proposed host edit or Git-reported ignored output before resolution."""
    admin = edit is not None and any(part.casefold() == ".git" for part in path.parts)
    reserved = edit is not None and sys.platform == "win32" and os.path.isreserved(edit)
    return _decision(
        _journal.RELATIVE, bool(path.parts), bool(path.anchor), ".." in path.parts, admin, reserved
    )


def _checkout_ignored(root: Path, relative: str) -> bool:
    return relative in _ignored_directories(root, [relative])


def _ignored_directories(root: Path, relatives: list[str]) -> set[str]:
    """Only a checkout's effective .gitignore rule travels with its sources."""
    ignored = _git(
        root,
        "check-ignore",
        "--no-index",
        "--verbose",
        "--stdin",
        "-z",
        allowed=(0, 1),
        stdin=b"".join(os.fsencode(f"{relative}/") + b"\0" for relative in relatives),
    )
    fields = ignored.split(b"\0")
    if fields.pop() or len(fields) % 4:
        raise WorktreeError("Git returned a malformed ignore match")
    matches: set[str] = set()
    for raw_source, _, pattern, raw_target in batched(fields, 4, strict=True):
        source = (root / os.fsdecode(raw_source)).resolve()
        relative = os.fsdecode(raw_target).removesuffix("/")
        target = root / relative
        if _decision(
            _journal.IGNORE,
            source.name == ".gitignore",
            source.is_relative_to(root),
            target == source.parent,
            target.is_relative_to(source.parent),
            pattern.startswith(b"!"),
        ):
            matches.add(relative)
    return matches


def _isolated(paths: Sequence[Path], records: list[Worktree]) -> None:
    """Check each enclosing checkout's index and ignore rules for all its destinations."""
    for record in records:
        ancestor = Path(record.path)
        relatives = [
            path.relative_to(ancestor).as_posix()
            for path in paths
            if ancestor != path and path.is_relative_to(ancestor)
        ]
        if not relatives:
            continue
        # Bound the command line even with 80-character lane names on Windows.
        for group in batched(relatives, 128, strict=False):
            tracked = _git(ancestor, "--literal-pathspecs", "ls-files", "-z", "--", *group)
            if tracked:
                first = os.fsdecode(tracked.partition(b"\0")[0])
                raise WorktreeError(
                    f"ancestor checkout {ancestor} tracks entries including "
                    f"{first}; choose a destination outside its tracked corpus"
                )
        ignored = _ignored_directories(ancestor, relatives)
        for relative in relatives:
            if relative not in ignored:
                raise WorktreeError(
                    f"ancestor checkout {ancestor} must ignore /{relative}/ in "
                    "its .gitignore before this worktree can be used"
                )


def _dedicated(path: Path, records: list[Worktree]) -> Worktree:
    matches = [record for record in records[1:] if Path(record.path) == path]
    if not _decision(_journal.DEDICATED, len(matches) == 1, bool(matches) and matches[0].bare):
        raise WorktreeError(f"not an available dedicated worktree of this repository: {path}")
    return matches[0]


def _verify_details(
    root: Path,
    path: Path,
    base: str,
    *,
    branch: str | None = None,
    exact: bool = False,
    _records: list[Worktree] | None = None,
) -> tuple[WorktreeSummary, Path]:
    """Verify a registered dedicated checkout and return ``(summary, admin_dir)``."""
    if not path.is_absolute():
        raise WorktreeError("verification requires the assigned absolute checkout path")
    path = path.resolve(strict=True)
    records = registered(root) if _records is None else _records
    record = _dedicated(path, records)
    _isolated([path], records)
    expected, (common_root,) = _commit_and_paths(root, base, "--git-common-dir")
    return _verify_checkout(record, branch, expected, common_root, exact=exact)


def _verify_checkout(
    record: Worktree,
    branch: str | None,
    expected: str,
    common_root: Path,
    *,
    exact: bool,
) -> tuple[WorktreeSummary, Path]:
    """Check each worker's live identity against the verified repository and base."""
    path = Path(record.path)
    head, (actual_root, common_path, admin) = _commit_and_paths(
        path,
        "HEAD",
        "--show-toplevel",
        "--git-common-dir",
        "--absolute-git-dir",
    )
    if actual_root != path:
        raise WorktreeError(f"assigned path is not a checkout root: {path}")
    if common_root != common_path:
        raise WorktreeError(f"registered path now belongs to a different repository: {path}")
    backlink = (admin / "gitdir").read_text(encoding="utf-8").removesuffix("\n")
    linked = (
        _path(backlink)
        if Path(backlink).is_absolute() or PureWindowsPath(backlink).is_absolute()
        else (admin / backlink).resolve()
    )
    if linked != path / ".git":
        raise WorktreeError(
            f"Git administrative directory points to a different checkout: {linked}"
        )
    # A tag may share a branch name. Git's --short would then include a heads/ prefix.
    ref = _git(path, "symbolic-ref", "--quiet", "HEAD", allowed=(0, 1)).decode("utf-8").strip()
    actual_branch = ref.removeprefix("refs/heads/") or None
    code = _code(
        _journal.CHECKOUT,
        not ref or ref.startswith("refs/heads/"),
        record.head == head and record.branch == actual_branch,
        branch is None or actual_branch == branch,
        head == expected,
        exact,
    )
    if code == "1":
        raise WorktreeError(f"HEAD is not a local branch: {ref}")
    if code == "2":
        raise WorktreeError(f"worktree HEAD or branch changed during verification: {path}")
    if code == "3":
        raise WorktreeError(f"expected branch {branch}, found {actual_branch or 'detached HEAD'}")
    if code in ("4", "5"):
        _git(path, "merge-base", "--is-ancestor", expected, head)
        if code == "5":
            raise WorktreeError(f"expected exact base {expected}, found HEAD {head}")
    elif code != "0":
        raise WorktreeError("invalid checkout decision")
    lane, lane_root = _hooks.lane_fields(path)
    return (
        {
            "path": str(path),
            "base": expected,
            "head": head,
            "branch": actual_branch,
            "exact_base": head == expected,
            "lane": lane,
            "lane_root": lane_root,
        },
        admin,
    )


def verify(
    root: Path,
    path: Path,
    base: str,
    *,
    branch: str | None = None,
    exact: bool = False,
    records: list[Worktree] | None = None,
) -> WorktreeSummary:
    """Accept a registered dedicated checkout, including one supplied by an application."""
    return _verify_details(root, path, base, branch=branch, exact=exact, _records=records)[0]


def _require_unused(target: Path) -> None:
    """Only a missing entry is safe. Even dangling links and empty directories count."""
    try:
        target.lstat()
    except FileNotFoundError:
        return
    raise WorktreeError(f"worktree path already exists, including an empty directory: {target}")


@dataclass(slots=True)
class _BranchIndex:
    """Index folded Git ref components without rescanning every ref for each lane."""

    occupied: bool = False
    children: dict[str, _BranchIndex] = field(default_factory=dict)

    def insert(self, name: str, *, existing: bool = False) -> None:
        # Existing refs can already collide under case folding. Keep them all
        # so a later exact match takes precedence over either prefix conflict.
        node = self
        blocked = False
        parts = name.casefold().split("/")
        for index, part in enumerate(parts, 1):
            child = node.children.get(part)
            if child is None:
                if blocked:
                    break
                child = node.children[part] = _BranchIndex()
            node = child
            if existing:
                continue
            code = _journal.PREFIX[
                8 * blocked + 4 * node.occupied + 2 * bool(node.children) + (index == len(parts))
            ]
            if code == "1":
                raise WorktreeError(f"branch already exists; choose a fresh branch: {name}")
            blocked = code != "0"
        if blocked:
            raise WorktreeError(f"branch namespace conflict; choose a fresh branch: {name}")
        node.occupied = True


class _PackedBranches:
    """Provide the storage and Unicode folding for the HoldFast byte trie."""

    def __init__(self, insert: BranchInsert) -> None:
        self._insert = insert
        self._data = bytearray(10)
        self._used = 10

    def insert(self, name: str, *, existing: bool = False) -> None:
        key = name.casefold().encode("utf-8", errors="surrogatepass")
        needed = self._used + 10 * len(key)
        if not key or b"\0" in key or needed > 0xFFFF_FFFF:
            raise WorktreeError("invalid or oversized HoldFast branch index input")
        self._data.resize(needed)
        self._data.extend(key)
        result = self._insert(self._data, len(key), self._used, existing)
        if type(result) is int:
            if not existing and result == 1:
                raise WorktreeError(f"branch already exists; choose a fresh branch: {name}")
            if not existing and result == 2:
                raise WorktreeError(f"branch namespace conflict; choose a fresh branch: {name}")
            if self._used <= result <= needed and result % 10 == 0:
                self._used = result
                return
        raise WorktreeError("invalid HoldFast branch index result")


def _plan_lanes(
    root: Path,
    specs: Sequence[tuple[str, str | None]],
    base: str,
) -> tuple[Path, str, list[tuple[Path, str]]]:
    """Resolve the primary, base commit and destinations without creating anything."""
    if not specs:
        raise WorktreeError("provide at least one lane name")
    seen: set[str] = set()
    for lane, _ in specs:
        if not portable_name(lane):
            raise WorktreeError(
                "lane must be 1-80 lowercase letters/digits with interior hyphens, "
                "and cannot be a Windows-reserved name"
            )
        if lane in seen:
            raise WorktreeError(f"duplicate lane name in batch create: {lane}")
        seen.add(lane)
    records = registered(root)
    owner = _primary_from_records(records)
    worktrees = owner / DIRECTORY
    if worktrees.is_symlink() or worktrees.is_junction() or worktrees.resolve() != worktrees:
        raise WorktreeError(
            f"worktree directory must not redirect outside its primary: {worktrees}"
        )
    if worktrees.exists() and not worktrees.is_dir():
        raise WorktreeError(f"worktree root is not a directory: {worktrees}")
    if not _checkout_ignored(owner, DIRECTORY):
        raise WorktreeError(f"add /{DIRECTORY}/ to the primary checkout's .gitignore first")
    prepared: list[tuple[Path, str]] = []
    # Check the whole local branch namespace before allocating the first lane.
    # A prefix collision can make an otherwise fresh branch impossible to create.
    insert_branch = _hooks.insert_branch
    branches = _BranchIndex() if insert_branch is None else _PackedBranches(insert_branch)
    registered_paths = {Path(record.path) for record in records}
    refs = _git(owner, "refs", "list", "--format=%(refname:lstrip=2)", "refs/heads/")
    for ref in os.fsdecode(refs).split("\n"):
        if ref:
            branches.insert(ref, existing=True)
    # An unborn branch occupies a worktree's HEAD before its first ref exists.
    for record in records:
        if record.branch is not None:
            branches.insert(record.branch, existing=True)
    for lane, branch in specs:
        target = worktrees / lane
        _require_unused(target)
        if target in registered_paths:
            raise WorktreeError(f"worktree path is already registered: {target}")
        name = branch if branch is not None else f"work/{lane}"
        # The fixed prefix and portable lane alphabet already form a valid Git ref.
        if branch is not None:
            _branch(owner, name)
        branches.insert(name)
        prepared.append((target, name))
    _isolated([target for target, _ in prepared], records)
    return owner, _commit(root, base), prepared


def _create_lanes(
    root: Path,
    specs: Sequence[tuple[str, str | None]],
    base: str,
) -> list[WorktreeSummary]:
    """Pre-validate every lane before creating any checkout or branch."""
    owner, expected, prepared = _plan_lanes(root, specs, base)
    worktrees = owner / DIRECTORY
    # mkdir is deliberately non-recursive: the resolved primary owns this one root.
    worktrees.mkdir(exist_ok=True)
    for target, name in prepared:
        if worktrees.is_symlink() or worktrees.is_junction() or worktrees.resolve() != worktrees:
            raise WorktreeError(f"worktree directory changed before provisioning: {worktrees}")
        _require_unused(target)
        _git(
            owner,
            "worktree",
            "add",
            "--relative-paths",
            "--no-guess-remote",
            "--no-track",
            "-b",
            name,
            "--",
            str(target),
            expected,
        )
    # Checkout hooks may have changed the primary. Repeat the isolation and base
    # checks once for the whole batch, then verify each worker's live metadata.
    post_records = registered(owner)
    _isolated([target for target, _ in prepared], post_records)
    commit, (common,) = _commit_and_paths(owner, expected, "--git-common-dir")
    if commit != expected:
        raise WorktreeError("base commit changed during worktree creation")
    return [
        _verify_checkout(_dedicated(target, post_records), name, expected, common, exact=True)[0]
        for target, name in prepared
    ]


def create(
    root: Path,
    lane: str,
    base: str,
    *,
    branch: str | None = None,
) -> WorktreeSummary:
    """Create once at an explicit commit; never reuse a path or reset an existing branch."""
    return _create_lanes(root, [(lane, branch)], base)[0]


def create_many(
    root: Path,
    lanes: Sequence[str],
    base: str,
) -> list[WorktreeSummary]:
    """Check every requested path and branch before creating the worktrees at one base commit."""
    if isinstance(lanes, str):
        raise WorktreeError("provide a sequence of lane names instead of a single string")
    return _create_lanes(root, [(lane, None) for lane in lanes], base)


def _format_plain(result: Mapping[str, object] | Sequence[Mapping[str, object]]) -> str:
    rows = (result,) if isinstance(result, Mapping) else result
    return "\n\n".join("\n".join(f"{key}: {value}" for key, value in row.items()) for row in rows)


def _format_list(owner: Path, records: list[Worktree]) -> str:
    """Keep each registration on one line, including multiline paths and lock reasons."""

    def display(value: str) -> str:
        return value if value.isprintable() else repr(value)

    lines = [f"primary: {display(str(owner))}", f"root: {display(str(owner / DIRECTORY))}"]
    for record in records:
        label = record.branch or ("(bare)" if record.bare else "(detached)")
        head = record.head[:12] or "-"
        if record.branch is not None and record.head and not record.head.strip("0"):
            head = "(unborn)"
        fields = [head, display(label), display(record.path)]
        if bool(record.lane) and record.lane != Path(record.path).name:
            fields.append(f"[lane {display(record.lane)}]")
        if record.lane_root is not None and record.lane_root != record.path:
            fields.append(f"[lane root {display(record.lane_root)}]")
        if record.locked:
            fields.append(
                "[locked]" if record.lock_reason is None else f"[locked {record.lock_reason!r}]"
            )
        if record.prunable:
            fields.append(
                "[prunable]"
                if record.prunable_reason is None
                else f"[prunable {record.prunable_reason!r}]"
            )
        lines.append("  ".join(fields))
    return "\n".join(lines)


class _Arguments(argparse.Namespace):
    command: Literal["list", "create", "verify"]
    repo: Path | None
    json: bool
    dry_run: bool
    lanes: list[str]
    base: str
    branch: str | None
    path: Path
    exact: bool


def main(argv: list[str] | None = None, *, prog: str = "gitfanout worktree") -> int:
    parser = argparse.ArgumentParser(prog=prog, allow_abbrev=False, description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    listing = subs.add_parser(
        "list",
        allow_abbrev=False,
        help="show primary, default directory and registered worktrees",
    )
    creating = subs.add_parser(
        "create",
        allow_abbrev=False,
        help="provision one or more fresh lanes at an explicit base commit",
    )
    creating.add_argument(
        "lanes",
        nargs="+",
        metavar="lane",
        help="fresh lowercase lane names with optional digits and interior hyphens",
    )
    creating.add_argument(
        "--dry-run",
        action="store_true",
        help="check all lane paths, branches and the base without creating anything",
    )
    verifying = subs.add_parser(
        "verify",
        allow_abbrev=False,
        help="verify an assigned registered checkout",
    )
    verifying.add_argument("path", type=Path, help="registered worktree to verify")
    verifying.add_argument("--exact", action="store_true", help="require HEAD equal to --base")
    for sub in (creating, verifying):
        sub.add_argument("--base", required=True, help="expected base commit revision")
        sub.add_argument(
            "--branch",
            help="fresh branch name (create), or expected branch (verify)",
        )
    for sub in (listing, creating, verifying):
        sub.add_argument("--json", action="store_true", help="emit machine-readable absolute paths")
        sub.add_argument(
            "--repo",
            type=Path,
            help="explicit repository checkout (defaults to the current repository)",
        )
    args = parser.parse_args(argv, namespace=_Arguments())
    try:
        root = args.repo.resolve() if args.repo is not None else find_root()
        result: Mapping[str, object] | Sequence[Mapping[str, object]]
        if args.command == "list":
            records = registered(root)
            owner = _primary_from_records(records)
            if not args.json:
                print(_format_list(owner, records))
                return 0
            result = {
                "primary": str(owner),
                "root": str(owner / DIRECTORY),
                "worktrees": [asdict(record) for record in records],
            }
        elif args.command == "create":
            if len(args.lanes) > 1 and args.branch is not None:
                raise WorktreeError(
                    "--branch applies to a single lane; omit it when creating multiple lanes"
                )
            specs = [(lane, args.branch) for lane in args.lanes]
            rows: Sequence[Mapping[str, object]]
            if args.dry_run:
                _, base, prepared = _plan_lanes(root, specs, args.base)
                rows = [
                    {"dry_run": True, "path": str(target), "branch": name, "base": base}
                    for target, name in prepared
                ]
            else:
                rows = _create_lanes(root, specs, args.base)
            result = rows[0] if len(rows) == 1 else rows
        else:
            result = verify(root, args.path, args.base, branch=args.branch, exact=args.exact)
        print(json.dumps(result, indent=2) if args.json else _format_plain(result))
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        print(f"worktree failed: {err}", file=sys.stderr)
        return 1
    return 0
