# SPDX-License-Identifier: Apache-2.0
"""Pin a reviewed GitFanout commit, optionally exporting its Python modules."""

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path
from typing import Final

if __name__ == "__main__":
    # Use this checkout's helpers even without an installed package.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from gitfanout import bootstrap
from gitfanout.atomic import read_json, write_bytes, write_json
from gitfanout.pin import REPOSITORY, verify

ROOT: Final = Path(__file__).resolve().parents[1]


def _blobs(revision: str) -> dict[str, bytes]:
    return bootstrap.blobs(ROOT, revision)


def sync(tools: Path, revision: str, *, check: bool = False, pin_only: bool = False) -> None:
    """Write or compare a pin and, unless pin_only is set, its source snapshot."""
    package = tools / "gitfanout"
    manifest = tools / "gitfanout-pin.json"
    if (
        not tools.is_dir()
        or package.is_symlink()
        or package.is_junction()
        or (package.exists() and not package.is_dir())
    ):
        raise ValueError("expected an existing tools directory and a plain package path")
    blobs = _blobs(revision)
    pin = {
        "repository": REPOSITORY,
        "revision": revision,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in blobs.items()},
    }
    if pin_only:
        if package.exists() and any(path.name != "__pycache__" for path in package.iterdir()):
            raise ValueError("remove the vendored gitfanout package before using --pin-only")
        if check:
            if read_json(manifest) != pin:
                raise ValueError("GitFanout pin differs from the selected commit")
        else:
            write_json(manifest, pin)
        return
    if check:
        verify(tools)
        if read_json(manifest).get("revision") != revision:
            raise ValueError("pinned revision differs")
        if blobs.keys() != {path.name for path in package.glob("*.py")}:
            raise ValueError("unexpected modules")
        for name, data in blobs.items():
            if (package / name).read_bytes() != data:
                raise ValueError(f"upstream mismatch: {name}")
        return
    if manifest.exists() or manifest.is_symlink() or manifest.is_junction():
        verify(tools)
    elif package.exists() and any(package.iterdir()):
        raise ValueError("refusing to overwrite an unmanaged package")
    package.mkdir(exist_ok=True)
    # Refuse the entire update before changing any module if one entry is unsafe.
    for path in package.iterdir():
        if path.name == "__pycache__":
            continue
        if path.name not in blobs:
            raise ValueError(f"review obsolete module before updating: {path}")
        if path.stat().st_nlink != 1:
            raise ValueError(f"refusing to edit a hardlink: {path}")
    for name, data in blobs.items():
        write_bytes(package / name, data)
    write_json(manifest, pin)
    verify(tools)


class _Arguments(argparse.Namespace):
    tools: Path
    revision: str
    check: bool
    pin_only: bool


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False, suggest_on_error=True)
    parser.add_argument("tools", type=Path, help="existing tools directory")
    parser.add_argument("--revision", required=True, help="full local commit ID")
    parser.add_argument(
        "--pin-only", action="store_true", help="use only gitfanout-pin.json, without a source copy"
    )
    parser.add_argument("--check", action="store_true", help="compare without writing files")
    args = parser.parse_args(argv, namespace=_Arguments())
    try:
        sync(args.tools.resolve(), args.revision, check=args.check, pin_only=args.pin_only)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"sync failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
