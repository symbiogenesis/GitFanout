# SPDX-License-Identifier: Apache-2.0
"""Verify a vendored GitFanout package without a network or a second checkout."""

import hashlib
import ntpath
import re
from pathlib import Path
from typing import Final

from .atomic import read_json
from .worktree import is_commit_id

REPOSITORY: Final = "https://github.com/symbiogenesis/GitFanout"


def is_module(name: str) -> bool:
    """Accept only portable module names in a flat GitFanout snapshot."""
    return re.fullmatch(r"[a-z_][a-z_0-9]*\.py", name) is not None and not ntpath.isreserved(name)


def verify(tools: Path) -> None:
    """Verify a pin's source identity and the complete on-disk module inventory."""
    manifest = read_json(tools / "gitfanout-pin.json")
    revision = manifest.get("revision")
    if manifest.get("repository") != REPOSITORY or not is_commit_id(revision):
        raise ValueError("invalid GitFanout source identity")
    package = tools / "gitfanout"
    if package.is_symlink() or package.is_junction() or not package.is_dir():
        raise ValueError("expected a plain GitFanout package directory")
    found: dict[str, str] = {}
    for path in sorted(package.iterdir()):
        if path.is_junction() or path.is_symlink():
            raise ValueError(f"unexpected redirect: {path}")
        if path.name == "__pycache__" and path.is_dir():
            continue
        if not is_module(path.name) or not path.is_file():
            raise ValueError(f"unexpected GitFanout package entry: {path}")
        with path.open("rb") as stream:
            found[path.name] = hashlib.file_digest(stream, "sha256").hexdigest()
    if "__init__.py" not in found or found != manifest.get("files"):
        raise ValueError(f"GitFanout package differs from {revision}, review and sync upstream")
