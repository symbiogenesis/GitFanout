# SPDX-License-Identifier: Apache-2.0
"""Lower the journal rules to C11 and check native verdicts in a temporary directory."""

import ctypes
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
from importlib import import_module
from itertools import product
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gitfanout import worktree

SOURCES = Path(__file__).resolve().parents[1] / "holdfast"


def machine_source(source: bytes) -> bytes:
    """Specialize only the type and decimal tokens of the comparison-only journal predicates."""
    lines = []
    for line in source.splitlines(keepends=True):
        code, marker, comment = line.partition(b"//")
        code = re.sub(rb"\bNat\b", b"u32", code)
        code = re.sub(rb"\b([0-9]+)\b", rb"\1u32", code)
        lines.append(code + marker + comment)
    return b"".join(lines)


def execute(root: Path, digest: str, rows: bytes, *, qualify: bool = False) -> bytes:
    """Run in HoldFast's Linux environment with a trusted checkout on the import path."""
    source = (SOURCES / "Journal.hf").read_bytes()
    if hashlib.sha256(source).hexdigest() != digest:
        raise ValueError("HoldFast journal source changed before native execution")
    return lower_and_run(root, source, rows, qualify=qualify)


def check_receipt(receipt: dict[str, object], machine: bytes, emitted: bytes) -> None:
    if (
        receipt.get("source_sha256") != hashlib.sha256(machine).hexdigest()
        or receipt.get("lowered_c_sha256") != hashlib.sha256(emitted).hexdigest()
    ):
        raise ValueError("HoldFast receipt differs from the journal source or generated C")


def lower_and_run(root: Path, source: bytes, rows: bytes, *, qualify: bool = False) -> bytes:
    compiler = shutil.which("cc")
    if compiler is None:
        raise ValueError("native journal check requires a C11 compiler named cc")
    lowering = import_module("toolchain.sync_lowering")
    with tempfile.TemporaryDirectory(prefix="gitfanout-native-") as temp:
        folder = Path(temp)
        machine = machine_source(source)
        program = folder / "Journal.hf"
        program.write_bytes(machine)
        c_file = folder / "journal.c"
        receipt = lowering.lower_file(root, program, output_c=c_file)
        emitted = c_file.read_bytes()
        check_receipt(receipt, machine, emitted)
        if qualify:
            for field in ("source_sha256", "lowered_c_sha256"):
                try:
                    check_receipt({**receipt, field: "0" * 64}, machine, emitted)
                except ValueError:
                    continue
                raise ValueError(f"accepted a mismatched {field}")
            print(f"Represented HoldFast SHA256 {receipt['source_sha256']}")
            print(f"Lowered C SHA256 {receipt['lowered_c_sha256']}")
        driver = folder / "driver.c"
        driver.write_bytes((SOURCES / "JournalDriver.c").read_bytes())
        binary = folder / "journal"
        subprocess.run(  # noqa: S603 - local compiler and fixed flags
            [compiler, "-std=c11", "-O2", driver, "-o", binary],
            cwd=folder,
            check=True,
            timeout=60,
        )
        return subprocess.run(  # noqa: S603 - driver just built in our temporary directory
            [binary],
            cwd=folder,
            input=rows,
            stdout=subprocess.PIPE,
            check=True,
            timeout=30,
        ).stdout


def check(root: Path, source: bytes, cases: dict[bytes, bool], *, qualify: bool = False) -> None:
    if not cases:
        raise ValueError("no native journal cases")
    digest = hashlib.sha256(source).hexdigest()
    rows = b"".join(cases)
    if sys.platform == "linux":
        output = execute(root, digest, rows, qualify=qualify)
    elif sys.platform == "win32":
        # Keep the journal reader on Windows. Only numeric arguments cross to the guest.
        toolenv = import_module("toolchain.toolenv")
        probe = (
            "import runpy, subprocess; from pathlib import Path; "
            "path = subprocess.check_output(['wslpath', '-u', sys.argv[1]], text=True).strip(); "
            "run = runpy.run_path(path)['execute']; "
            "sys.stdout.buffer.write(run(Path.cwd(), sys.argv[2], sys.stdin.buffer.read()))"
        )
        command = toolenv.wsl_python_command(probe, str(Path(__file__).resolve()), digest)
        output = subprocess.run(  # noqa: S603 - trusted HoldFast runner and fixed probe
            command, cwd=root, input=rows, stdout=subprocess.PIPE, check=True, timeout=180
        ).stdout
    else:
        raise ValueError("--native requires Linux or Windows with WSL")
    expected = b"".join(b"1\n" if verdict else b"0\n" for verdict in cases.values())
    verify_output(output, expected)
    if qualify:
        for corrupt in (output[:-2], output + output[:2], bytes([output[0] ^ 1]) + output[1:]):
            try:
                verify_output(corrupt, expected)
            except ValueError:
                continue
            raise ValueError("accepted a shortened, extended or altered native reply")
    print(f"Native C11 agreed with the evaluator on {len(cases)} distinct journal decisions.")


def check_installed(root: Path, source: bytes) -> None:
    """Replay all installed diagnostics, including project policies and historical phases."""
    from gitfanout import _journal

    rows = []
    expected = []
    for shape, codes in enumerate(_journal.BATCH):
        for column, code in enumerate(codes):
            phase, flags = divmod(column, 4)
            rows.append(f"18 {phase + 1} {flags} {shape} 0 0\n")
            expected.append(f"{code}\n")
    for workers, results, known in product((0, 1, 2**32 - 1), repeat=3):
        shape = (
            8 * (results == 0)
            + 4 * (results == known)
            + 2 * (results <= workers)
            + (results == workers)
        )
        for column, code in enumerate(_journal.BATCH[shape]):
            phase, flags = divmod(column, 4)
            rows.append(f"3 {phase + 1} {flags} {workers} {results} {known}\n")
            expected.append(f"{code}\n")
    for oid, edge in product(range(2), repeat=2):
        alphabet = _journal.HEX if oid else _journal.ENDPOINT if edge else _journal.INTERIOR
        for point in (*range(256), 0xD800, 0x10FFFF, 0xFFFF_FFFF):
            rows.append(f"19 {oid} {edge} {point} 0 0\n")
            expected.append(f"{int(point < 128 and chr(point) in alphabet)}\n")
    for oid, expression in enumerate((_journal.LANE, _journal.OID)):
        for size in (*range(128), 0xFFFF_FFFF):
            accepted = size < 128 and re.fullmatch(expression, "a" * size) is not None
            rows.append(f"20 {oid} {size} 0 0 0\n")
            expected.append(f"{int(accepted)}\n")
    for disposition, name in enumerate(("retired", "retained-host-managed"), 1):
        for column, code in enumerate(_journal.RESULT[name]):
            owned, path, branch, valid = f"{column:04b}"
            rows.append(f"2 {owned} {disposition} {path} {branch} {valid}\n")
            expected.append(f"{code}\n")
    for kind, codes in (
        (4, _journal.RESUME),
        (5, _journal.EDIT),
        (6, _journal.INSPECT),
        (7, _journal.REUSE),
        (8, _journal.PREFIX),
        (9, _journal.BRANCH),
        (14, _journal.IGNORE),
        (15, _journal.RESERVED),
        (16, _journal.INCOMING),
        (17, _journal.CHECKOUT),
    ):
        width = len(codes).bit_length() - 1
        for column, code in enumerate(codes):
            flags = f"{column:0{width}b}".ljust(5, "0")
            rows.append(f"{kind} {' '.join(flags)}\n")
            expected.append(f"{code}\n")
    for phase, name in enumerate(("prepared", "removing", "removed", "complete"), 1):
        for column, code in enumerate(_journal.RECOVERY[name]):
            present, branch = divmod(column, 2)
            rows.append(f"10 {phase} {present} {branch} 0 0\n")
            expected.append(f"{code}\n")
    for column, code in enumerate(_journal.ACTIONS):
        phase, finish = divmod(column, 2)
        rows.append(f"11 {phase + 1} {finish} 0 0 0\n")
        expected.append(f"{code}\n")
    for event, codes in enumerate(_journal.NEXT.values(), 1):
        for column, code in enumerate(codes):
            phase, flags = divmod(column, 4)
            rows.append(f"12 {phase + 1} {event} {flags >> 1} {flags & 1} 0\n")
            expected.append(f"{code}\n")
    for phase, codes in enumerate(_journal.NEXT_RECEIPT.values(), 1):
        for event, code in enumerate(codes, 1):
            rows.append(f"13 {phase} {event} 0 0 0\n")
            expected.append(f"{code}\n")
    actual = lower_and_run(root, source, "".join(rows).encode("ascii"))
    verify_output(actual, "".join(expected).encode("ascii"))
    print(f"Native replay matched all {len(rows)} installed and boundary decisions.")


def verify_output(output: bytes, expected: bytes) -> None:
    if output != expected:
        raise ValueError("native journal decisions differ from the HoldFast evaluator")


_BRANCH_ABI = b"""
#include <limits.h>
_Static_assert(ULONG_MAX == 18446744073709551615UL, "HoldFast requires LP64");
typedef unsigned long word;
word gf_insert(unsigned char *backing, word size, word width, word used, int existing) {
    if (width > size) return 3;
    word split = size - width;
    struct holdfast_span_byte data = {0UL, 0UL, split, 1, 1, 1};
    struct holdfast_span_byte name = {split, split, width, 1, 1, 0};
    return Insert(backing, &data, &name, used, existing);
}
"""


def _compile(root: Path, module: str, abi: bytes) -> ctypes.CDLL:
    """Compile once in the trusted Linux HoldFast environment for worktree.configure."""
    compiler = shutil.which("cc")
    if sys.platform != "linux" or compiler is None or ctypes.sizeof(ctypes.c_ulong) != 8:
        raise ValueError("native GitFanout scans require LP64 Linux or WSL and cc")
    tools = root.resolve() / "tools"
    if not (tools / "toolchain/sync_lowering.py").is_file():
        raise ValueError("missing trusted HoldFast compiler")
    sys.path.insert(0, str(tools))
    try:
        lowering = import_module("toolchain.sync_lowering")
        if lowering.__file__ != str(tools / "toolchain/sync_lowering.py"):
            raise ValueError("a different HoldFast toolchain is loaded")
        with tempfile.TemporaryDirectory(prefix="gitfanout-scanner-") as temp:
            source = SOURCES / f"{module}.hf"
            emitted = Path(temp) / "scan.c"
            library = Path(temp) / "scan.so"
            receipt = lowering.lower_file(root.resolve(), source, output_c=emitted)
            body = emitted.read_bytes()
            check_receipt(receipt, source.read_bytes(), body)
            subprocess.run(  # noqa: S603 - trusted compiler, fixed arguments and local source
                [compiler, "-std=c11", "-O2", "-shared", "-fPIC", "-x", "c", "-", "-o", library],
                input=body + abi,
                check=True,
                timeout=60,
            )
            return ctypes.CDLL(str(library))
    finally:
        sys.path.pop(0)


def compile_branches(root: Path) -> worktree.BranchInsert:
    native = _compile(root, "Branches", _BRANCH_ABI).gf_insert
    native.argtypes = [ctypes.POINTER(ctypes.c_ubyte), *([ctypes.c_ulong] * 3), ctypes.c_int]
    native.restype = ctypes.c_ulong

    def insert(data: bytearray, width: int, used: int, existing: bool) -> int:
        if not 0 < width <= len(data) or not 0 <= used <= len(data):
            raise ValueError("invalid HoldFast branch frame")
        backing = ctypes.c_ubyte.from_buffer(data)
        return int(native(ctypes.byref(backing), len(data), width, used, existing))

    return insert


_CHANGE_ABI = b"""
#include <limits.h>
_Static_assert(ULONG_MAX == 18446744073709551615UL, "HoldFast requires LP64");
typedef unsigned long word;
word gf_changes(unsigned char *backing, word size, word output, word bytes, word width) {
    if (output > size || bytes > size - output || size - output - bytes < 23) return 0;
    word ids = output + bytes;
    word tail = size - 23;
    struct holdfast_span_byte data = {0UL, 0UL, output, 1, 1, 1};
    struct holdfast_span_byte stream = {output, output, bytes, 1, 1, 0};
    struct holdfast_span_byte tips = {ids, ids, tail - ids, 1, 1, 0};
    struct holdfast_span_byte names = {tail, tail, 23UL, 1, 1, 0};
    word cursor = 0;
    while (cursor <= bytes) {
        word next = Scan(backing, &data, &stream, &tips, &names, width, cursor);
        if (next <= cursor || next > bytes + 1) return 0;
        cursor = next;
    }
    return 1;
}
"""


def compile_changes(root: Path) -> worktree.ChangeScan:
    """Bind the diff-tree scanner to an ordered vector of full Git IDs."""
    from gitfanout import worktree

    if (
        sys.getfilesystemencoding() != "utf-8"
        or sys.getfilesystemencodeerrors() != "surrogateescape"
    ):
        raise ValueError("native Git path comparison requires UTF-8 with surrogateescape")
    native = _compile(root, "Changes", _CHANGE_ABI).gf_changes
    native.argtypes = [ctypes.POINTER(ctypes.c_ubyte), *([ctypes.c_ulong] * 4)]
    native.restype = ctypes.c_ulong

    def scan(raw: bytes, tips: tuple[str, ...]) -> bytes:
        if not tips or len(raw) > 0xFFFF_FFFF:
            return b""
        width = len(tips[0])
        if (
            len(tips) * width > 0xFFFF_FFFF
            or any(len(tip) != width or not worktree.is_commit_id(tip) for tip in tips)
            or any(tip >= tips[i + 1] for i, tip in enumerate(tips[:-1]))
        ):
            return b""
        size = 9 * len(tips)
        frame = bytearray(size + 4)
        frame.extend(raw)
        frame.extend("".join(tips).encode("ascii"))
        frame.extend(b".worktreesoutout/fanout")
        data = ctypes.c_ubyte.from_buffer(frame)
        if native(ctypes.byref(data), len(frame), size + 4, len(raw), width) != 1:
            return b""
        return bytes(memoryview(frame)[:size])

    return scan
