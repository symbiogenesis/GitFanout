# SPDX-License-Identifier: Apache-2.0
"""Lower the journal rules to C11 and check native verdicts in a temporary directory."""

import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
from importlib import import_module
from pathlib import Path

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
    for (workers, results, known), codes in _journal.BATCH.items():
        for column, code in enumerate(codes):
            phase, flags = divmod(column, 4)
            rows.append(f"3 {phase + 1} {flags} {workers} {results} {known}\n")
            expected.append(f"{code}\n")
    for disposition, name in enumerate(("retired", "retained-host-managed"), 1):
        for column, code in enumerate(_journal.RESULT[name]):
            owned, path, branch, valid = f"{column:04b}"
            rows.append(f"2 {owned} {disposition} {path} {branch} {valid}\n")
            expected.append(f"{code}\n")
    for kind, codes in enumerate(
        (
            _journal.RESUME,
            _journal.EDIT,
            _journal.INSPECT,
            _journal.REUSE,
            _journal.PREFIX,
            _journal.BRANCH,
        ),
        4,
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
    actual = lower_and_run(root, source, "".join(rows).encode("ascii"))
    verify_output(actual, "".join(expected).encode("ascii"))
    print(f"Native replay matched all {len(rows)} installed cells.")


def verify_output(output: bytes, expected: bytes) -> None:
    if output != expected:
        raise ValueError("native journal decisions differ from the HoldFast evaluator")
