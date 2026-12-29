# SPDX-License-Identifier: Apache-2.0
"""Journal publication with atomic replacement and duplicate-key refusal."""

import json
import math
import os
import sys
import tempfile
from pathlib import Path
from typing import cast


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON key: {key}")
        value[key] = item
    return value


def _finite_number(token: str) -> float:
    # json.loads also accepts NaN, Infinity and exponents that overflow to infinity.
    number = float(token)
    if not math.isfinite(number):
        raise ValueError("non-finite number in JSON")
    return number


def read_json(path: Path) -> dict[str, object]:
    """Read a UTF-8 object that can be safely written back as strict JSON."""
    if path.is_symlink() or path.is_junction() or not path.is_file():
        raise ValueError(f"expected an ordinary JSON file: {path}")
    try:
        result = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique,
            parse_constant=_finite_number,
            parse_float=_finite_number,
        )
    except RecursionError as exc:
        raise ValueError(f"JSON is nested too deeply: {path}") from exc
    if type(result) is not dict:
        raise ValueError(f"expected a JSON object: {path}")
    return cast(dict[str, object], result)


def write_json(path: Path, value: object) -> None:
    """Serialize before touching the destination so encoding failures leave it intact."""
    text = json.dumps(value, indent=2, sort_keys=True, allow_nan=False)
    write_bytes(path, (text + "\n").encode("utf-8"))


def write_bytes(path: Path, data: bytes) -> None:
    """Publish a fully flushed file by replacing its name on the same filesystem."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or path.is_junction():
        raise ValueError(f"destination must not redirect: {path}")
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f".{path.name}.", delete_on_close=False
    ) as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
        # Windows requires a closed handle for replacement. The context manager
        # still cleans up the temporary name if publication fails.
        stream.close()
        Path(stream.name).replace(path)
    if sys.platform != "win32":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
