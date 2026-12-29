# SPDX-License-Identifier: Apache-2.0
# Adapted from FreeHold and HoldFast by Edward Miller. See NOTICE for provenance.
"""Move outputs under nonblocking native locks selected by the application."""

import contextlib
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path

from .retire import RetirementError, _lexists, _plain

type _Identity = tuple[int, int]


def _names_now(path: Path) -> _Identity | None:
    """The file a selected lock path names now, or None once it is gone."""
    try:
        status = path.lstat()
    except FileNotFoundError, NotADirectoryError:
        return None
    return status.st_dev, status.st_ino


def move_locked(
    targets: list[tuple[Path, Path]],
    select_locks: Callable[[], set[Path]],
) -> None:
    """Keep every selected lock open while renaming outputs on the same filesystem.

    Each source must itself be one of the selected locks. The caller also selects
    any adjacent or nested producer locks. A hard-linked lock needs one descriptor
    owner regardless of how many names it has. Repeating selection under lock
    detects changed names and replaced inodes. Producers must stay stopped through
    retirement, since an uncoordinated writer can still race the final rename.
    """
    if sys.platform == "win32":
        raise RetirementError("native output retention must run through the guest")
    import fcntl

    # A selector may update and return the same set on both calls.
    moves = tuple(targets)
    lock_paths = frozenset(select_locks())
    paths = {path for pair in moves for path in pair}
    if len(paths) != 2 * len(moves) or any(not paths.isdisjoint(path.parents) for path in paths):
        raise RetirementError("native moves must use distinct, non-overlapping paths")
    for before, after in moves:
        _plain(before)
        _plain(after)
        if before not in lock_paths or before.is_mount() or _lexists(after):
            raise RetirementError(
                f"native output or retained destination needs review: {before}, {after}"
            )
    with contextlib.ExitStack() as stack:
        opened: dict[Path, _Identity] = {}
        held: set[_Identity] = set()
        for path in sorted(lock_paths):
            _plain(path)
            try:
                selected = path.lstat()
                if not (stat.S_ISREG(selected.st_mode) or stat.S_ISDIR(selected.st_mode)):
                    raise RetirementError(
                        f"native lock must be a regular file or directory: {path}"
                    )
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                stack.callback(os.close, fd)
                status = os.fstat(fd)
                if not os.path.samestat(selected, status):
                    raise RetirementError(f"native output changed while opening: {path}")
                opened[path] = status.st_dev, status.st_ino
                if opened[path] not in held:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held.add(opened[path])
            except BlockingIOError as exc:
                raise RetirementError(f"native output lock is active: {path}") from exc
            except OSError as exc:
                raise RetirementError(
                    f"native output lock cannot be taken: {path} "
                    f"({exc.strerror or exc}; {len(lock_paths)} locks needed)"
                ) from exc
        again = frozenset(select_locks())
        changed = (lock_paths ^ again) | {
            path for path in lock_paths & again if _names_now(path) != opened[path]
        }
        if changed:
            raise RetirementError(
                "native output locks changed while retirement took them: "
                + ", ".join(str(path) for path in sorted(changed))
            )
        for before, after in moves:
            _plain(after)
            try:
                after.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise RetirementError(f"cannot prepare retained destination: {after}") from exc
            _plain(before)
            _plain(after)
            if _names_now(before) != opened[before] or _lexists(after):
                raise RetirementError(
                    f"native output or retained destination changed: {before}, {after}"
                )
            try:
                before.rename(after)
            except OSError as exc:
                raise RetirementError(
                    f"native output cannot be moved: {before} -> {after} ({exc.strerror or exc})"
                ) from exc
