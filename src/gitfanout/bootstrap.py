# SPDX-License-Identifier: Apache-2.0
# Adapted from FreeHold and HoldFast. Copyright 2026 Edward Miller.
"""Authenticate and publish a GitFanout package before the first package import.

Keep this module self-contained. A consumer can authenticate just this blob
with its pin and load it without trusting the checkout, cache or an installation.
"""

import hashlib
import json
import ntpath
import os
import re
import sys
from functools import cache
from pathlib import Path
from typing import Final, cast
lazy import shutil
lazy import subprocess
lazy import tempfile

REPOSITORY: Final = "https://github.com/symbiogenesis/GitFanout"


def is_module(name: str) -> bool:
    """Accept only portable module names in a flat GitFanout package."""
    return re.fullmatch(r"[a-z_][a-z_0-9]*\.py", name) is not None and not ntpath.isreserved(name)


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate GitFanout pin key")
    return data


def read(root: Path) -> tuple[str, dict[str, str]]:
    """Read the consumer's source pin without importing, provisioning or running Git."""
    return read_pin(root / "tools" / "gitfanout-pin.json")


def read_pin(pin: Path) -> tuple[str, dict[str, str]]:
    if pin.is_symlink() or pin.is_junction() or not pin.is_file():
        raise ValueError("missing or redirected GitFanout pin")
    data = json.loads(pin.read_bytes(), object_pairs_hook=_unique)
    if (
        not isinstance(data, dict)
        or data.keys() != {"repository", "revision", "files"}
        or data["repository"] != REPOSITORY
    ):
        raise ValueError("invalid GitFanout pin")
    revision, files = data["revision"], data["files"]
    if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", revision):
        raise ValueError("expected a full GitFanout commit ID")
    if (
        not isinstance(files, dict)
        or "__init__.py" not in files
        or any(
            not is_module(name)
            or not isinstance(digest, str)
            or not re.fullmatch("[0-9a-f]{64}", digest)
            for name, digest in files.items()
        )
    ):
        raise ValueError("invalid GitFanout module hashes")
    return revision, cast(dict[str, str], files)


def verify_package(package: Path, files: dict[str, str]) -> None:
    """Check the complete on-disk module inventory and each pinned digest."""
    if package.is_symlink() or package.is_junction() or not package.is_dir():
        raise ValueError(f"missing or redirected GitFanout package: {package}")
    found: dict[str, str] = {}
    for path in package.iterdir():
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"redirected GitFanout file: {path}")
        if path.name == "__pycache__" and path.is_dir():
            continue
        if path.name not in files or not path.is_file():
            raise ValueError(f"unexpected GitFanout file: {path}")
        found[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    if found != files:
        raise ValueError(f"GitFanout package differs from the pin: {package}")


def _verify(directory: Path, files: dict[str, str]) -> None:
    package = directory / "gitfanout"
    if (
        directory.resolve() != directory
        or not directory.is_dir()
        or list(directory.iterdir()) != [package]
    ):
        raise ValueError(f"missing, redirected or unexpected GitFanout cache: {directory}")
    verify_package(package, files)


def verify(root: Path) -> None:
    """Check an existing import root without fetching or repairing it."""
    revision, files = read(root)
    _verify(root.resolve() / "out" / "gitfanout" / revision, files)


@cache
def require_git(executable: str) -> None:
    """Check each resolved executable once, without probing Git on cache-only imports."""
    minimum = (2, 53)
    requirement = f"Git {minimum[0]}.{minimum[1]} or newer is required"
    try:
        result = subprocess.run(  # noqa: S603 - resolved Git executable, fixed arguments
            [executable, "--version"],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"{requirement}, could not check {executable}: {exc}") from exc
    version = result.stdout.decode("ascii", errors="replace").strip()
    match = re.fullmatch(
        r"git version ([0-9]+)\.([0-9]+)(?:\.([0-9]+)([.+~-]\S+)?)?(?: .+)?", version
    )
    if not match:
        raise ValueError(f"{requirement}, found {version!r}")
    release = int(match[1]), int(match[2])
    candidate = match[3] == "0" and (match[4] or "").startswith((".rc", "-rc", "~rc"))
    if release < minimum or (release == minimum and candidate):
        raise ValueError(f"{requirement}, found {version!r}")


def _git(repo: Path, *args: str, stdin: bytes = b"") -> bytes:
    executable = shutil.which("git.exe" if sys.platform == "win32" else "git")
    if executable is None or not Path(executable).is_absolute():
        raise ValueError("Git executable must be available on an absolute PATH entry")
    require_git(executable)
    env = os.environ.copy()
    for key in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_NAMESPACE",
    ):
        env.pop(key, None)
    env["GIT_NO_LAZY_FETCH"] = "1"
    return subprocess.run(  # noqa: S603 - resolved Git executable and separate arguments
        [executable, "--no-replace-objects", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        input=stdin,
        env=env,
        check=True,
        timeout=120,
    ).stdout


def _batch_blobs(repo: Path, objects: dict[str, bytes]) -> dict[str, bytes]:
    """Read one response per requested object. Blob bodies can contain NULs."""
    request = b"".join(oid + b"\0" for oid in objects.values())
    data = _git(repo, "cat-file", "--batch", "--buffer", "-Z", stdin=request)
    result: dict[str, bytes] = {}
    offset = 0
    for name, expected in objects.items():
        end = data.find(b"\0", offset)
        oid, _, size = data[offset:end].partition(b" blob ")
        if end < 0 or oid != expected or not size.isdigit():
            raise ValueError(f"invalid Git blob header for {name}")
        start = end + 1
        end = start + int(size)
        if data[end : end + 1] != b"\0":
            raise ValueError(f"invalid Git blob length for {name}")
        result[name] = data[start:end]
        offset = end + 1
    if offset != len(data):
        raise ValueError("unexpected trailing Git blob data")
    return result


def blobs(repo: Path, revision: str) -> dict[str, bytes]:
    """Read regular Python blobs from the exact commit, including pre-src snapshots."""
    if (
        not re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", revision)
        or _git(repo, "rev-parse", "--verify", f"{revision}^{{commit}}").strip()
        != revision.encode()
    ):
        raise ValueError("supply a full commit ID")
    paths = _git(repo, "ls-tree", "-z", "--name-only", revision, "--", "src/gitfanout", "gitfanout")
    if paths not in {b"src/gitfanout\0", b"gitfanout\0"}:
        raise ValueError("expected one GitFanout package in the selected commit")
    tree = f"{revision}:{paths[:-1].decode('ascii')}"
    entries = _git(repo, "ls-tree", "-z", tree)
    objects: dict[str, bytes] = {}
    for entry in entries.removesuffix(b"\0").split(b"\0"):
        metadata, _, path = entry.partition(b"\t")
        mode, kind, oid = metadata.split(b" ")
        name = path.decode()
        if mode not in {b"100644", b"100755"} or kind != b"blob":
            raise ValueError(f"expected a regular file in the package: {name}")
        if name == "py.typed":
            continue
        if not is_module(name) or name in objects:
            raise ValueError(f"unexpected package entry: {name}")
        if len(oid) != len(revision) or not re.fullmatch(rb"[0-9a-f]+", oid):
            raise ValueError(f"invalid Git object ID for {name}")
        objects[name] = oid
    if "__init__.py" not in objects:
        raise ValueError("missing GitFanout package initializer")
    return _batch_blobs(repo, objects)


def prepare(
    root: Path,
    repo: Path | None = None,
    *,
    seed: Path | None = None,
    activate: bool = False,
) -> Path:
    """Populate a private cache from a clone or another checkout's verified source files."""
    revision, files = read(root)
    directory = root.resolve() / "out" / "gitfanout" / revision
    if any(p.is_symlink() or p.is_junction() for p in (directory, *directory.parents[:2])):
        raise ValueError(f"redirected GitFanout cache: {directory}")
    if not directory.exists():
        if repo is not None:
            modules = blobs(repo, revision)
        elif seed is not None:
            # Trust only the destination pin. Never import from the other checkout.
            source = seed.resolve() / "out" / "gitfanout" / revision
            _verify(source, files)
            modules = {name: (source / "gitfanout" / name).read_bytes() for name in files}
        else:
            raise ValueError("missing GitFanout cache, supply a clone or a populated checkout")
        if modules.keys() != files.keys():
            raise ValueError("GitFanout module inventory differs from pin")
        directory.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory.parent) as tmp:
            staging = Path(tmp) / "package"
            package = staging / "gitfanout"
            package.mkdir(parents=True)
            for name, data in modules.items():
                (package / name).write_bytes(data)
            _verify(staging, files)
            try:
                staging.rename(directory)
            except OSError:
                # A concurrent first user may have published the same revision.
                if not directory.is_dir():
                    raise
    _verify(directory, files)
    if activate:
        loaded = sys.modules.get("gitfanout")
        if loaded is not None and loaded.__file__ != str(directory / "gitfanout" / "__init__.py"):
            raise ValueError("a different GitFanout package is already loaded")
        if not sys.path or sys.path[0] != str(directory):
            sys.path.insert(0, str(directory))
    return directory
