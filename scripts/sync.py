# SPDX-License-Identifier: Apache-2.0
"""Export the exact Python blobs of a reviewed commit into a consumer's tools directory."""

import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

if __name__ == "__main__":
    # Use this checkout's helpers even without an installed package.
    sys.path.insert(0, str(ROOT / "src"))

from gitfanout.atomic import write_json
from gitfanout.pin import REPOSITORY, verify


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=ROOT)


def sync(tools: Path, revision: str, *, check: bool = False) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", revision) or git(
            "cat-file", "-t", revision).strip() != b"commit":
        raise ValueError("supply a full commit ID")
    package = tools / "gitfanout"
    manifest = tools / "gitfanout-pin.json"
    if not tools.is_dir() or package.is_symlink() or package.is_junction():
        raise ValueError("expected an existing tools directory and a plain package path")
    # A pinned commit can predate the move to src/.
    paths = git("ls-tree", "--name-only", revision, "--", "src/gitfanout", "gitfanout").splitlines()
    if len(paths) != 1:
        raise ValueError("expected one GitFanout package in the selected commit")
    tree = f"{revision}:{paths[0].decode()}"
    names = git("ls-tree", "-z", "--name-only", tree).decode().split("\0")[:-1]
    if not names or not all(re.fullmatch(r"[a-z_]+[a-z_0-9]*\.py", name) for name in names):
        raise ValueError("unexpected package layout")
    blobs = {name: git("cat-file", "blob", f"{tree}/{name}") for name in names}
    if check:
        verify(tools)
        from gitfanout.atomic import read_json
        if read_json(manifest).get("revision") != revision:
            raise ValueError("pinned revision differs")
        for name, data in blobs.items():
            if (package / name).read_bytes() != data:
                raise ValueError(f"upstream mismatch: {name}")
        if set(names) != {path.name for path in package.glob("*.py")}:
            raise ValueError("unexpected modules")
        return
    if manifest.exists():
        verify(tools)
    elif package.exists() and any(package.iterdir()):
        raise ValueError("refusing to overwrite an unmanaged package")
    package.mkdir(exist_ok=True)
    for path in package.iterdir():
        if path.name not in {*names, "__pycache__"}:
            raise ValueError(f"review obsolete module before updating: {path}")
    for name, data in blobs.items():
        dest = package / name
        if dest.exists() and dest.stat().st_nlink != 1:
            raise ValueError(f"refusing to edit a hardlink: {dest}")
        dest.write_bytes(data)
    write_json(manifest, {"repository": REPOSITORY, "revision": revision,
                          "files": {k: hashlib.sha256(v).hexdigest() for k, v in blobs.items()}})
    verify(tools)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tools", type=Path)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    sync(args.tools.resolve(), args.revision, check=args.check)
