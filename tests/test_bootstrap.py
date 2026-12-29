# SPDX-License-Identifier: Apache-2.0
"""Exercise the pre-import loader independently of a package installation."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import override
from unittest.mock import patch

from gitfanout import bootstrap, worktree
from gitfanout.atomic import write_json


class BootstrapTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.pin = self.root / "tools" / "gitfanout-pin.json"
        self.revision = "1" * 40
        self.modules = {"__init__.py": b"# package\n", "api.py": b"value = 42\n"}
        self.files = {name: hashlib.sha256(data).hexdigest() for name, data in self.modules.items()}
        self.directory = self.root / "out" / "gitfanout" / self.revision
        self.write_pin()

    def write_pin(self) -> None:
        write_json(
            self.pin,
            {"repository": bootstrap.REPOSITORY, "revision": self.revision, "files": self.files},
        )

    def test_git_version_checked_once_per_executable(self) -> None:
        versions = (b"2.53", b"2.53.0", b"2.56.1.windows.2", b"2.100.0 (Apple Git-123)", b"3.0.0")
        with patch("subprocess.run") as run:
            for index, version in enumerate(versions):
                executable = str(self.root / str(index) / "git")
                run.return_value.stdout = b"git version " + version + b"\n"
                bootstrap.require_git(executable)
                bootstrap.require_git(executable)
                self.assertEqual(run.call_count, index + 1)
                self.assertEqual(run.call_args.args[0], [executable, "--version"])

    def test_unsupported_or_unreadable_git_stops_before_repository_access(self) -> None:
        executable = str(self.root / "git")
        with patch("shutil.which", return_value=executable), patch("subprocess.run") as run:
            invalid = (
                b"git version 2.52.99",
                b"git version 2.53.0.rc1",
                b"git version 2.53x",
                b"unknown",
                b"",
            )
            for version in invalid:
                run.return_value.stdout = version
                with self.assertRaisesRegex(ValueError, r"Git 2\.53") as failure:
                    bootstrap.blobs(self.root, self.revision)
                self.assertIn(repr(version.decode()), str(failure.exception))
            run.side_effect = OSError("inaccessible Git")
            with self.assertRaisesRegex(ValueError, r"Git 2\.53.*inaccessible Git"):
                bootstrap.blobs(self.root, self.revision)
            self.assertEqual(run.call_count, len(invalid) + 1)
            for call in run.call_args_list:
                self.assertEqual(call.args[0], [executable, "--version"])

    def test_blobs_use_one_binary_safe_batch_after_inventory_checks(self) -> None:
        empty, binary = b"a" * 40, b"b" * 40
        entries = (
            b"100644 blob " + empty + b"\t__init__.py\0"
            b"100755 blob " + binary + b"\tapi.py\0"
            b"100644 blob " + empty + b"\tpy.typed\0"
        )
        reply = empty + b" blob 0\0\0" + binary + b" blob 3\0\n\0\xff\0"
        outputs = (self.revision.encode(), b"src/gitfanout\0", entries, reply)
        with patch.object(bootstrap, "_git", side_effect=outputs) as git:
            self.assertEqual(
                bootstrap.blobs(self.root, self.revision),
                {"__init__.py": b"", "api.py": b"\n\0\xff"},
            )
            git.assert_called_with(
                self.root,
                "cat-file",
                "--batch",
                "--buffer",
                "-Z",
                stdin=empty + b"\0" + binary + b"\0",
            )

    def test_batch_refuses_missing_misordered_or_malformed_blobs(self) -> None:
        oid = b"a" * 40
        good = oid + b" blob 1\0x\0"
        for reply in (
            b"",
            oid + b" missing\0",
            b"b" * 40 + b" blob 1\0x\0",
            oid + b" tree 1\0x\0",
            oid + b" blob -1\0x\0",
            oid + b" blob 2\0x\0",
            good[:-1],
            good + good,
        ):
            with (
                self.subTest(reply=reply),
                patch.object(bootstrap, "_git", return_value=reply),
                self.assertRaisesRegex(ValueError, "Git blob"),
            ):
                bootstrap._batch_blobs(self.root, {"__init__.py": oid})

    def test_standalone_loader_uses_only_committed_bytes(self) -> None:
        repo = self.root / "source"
        repo.mkdir()
        git = partial(
            worktree._git,
            repo,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
        )
        git("init", "-q", "-b", "main")
        package = repo / "src" / "gitfanout"
        package.mkdir(parents=True)
        (repo / ".gitattributes").write_bytes(b"* text eol=lf\n")
        (package / "py.typed").touch()
        for name, data in self.modules.items():
            (package / name).write_bytes(data)
        git("add", "-A")
        git("commit", "-qm", "package")
        self.revision = git("rev-parse", "HEAD").decode().strip()
        self.write_pin()
        (package / "api.py").write_bytes(b"raise RuntimeError\n")
        # No installation or package-relative imports are available in this interpreter.
        program = """
import runpy, sys
from pathlib import Path
loader = runpy.run_path(sys.argv[1])
root, *sources = map(Path, sys.argv[2:])
loader['prepare'](root, *sources, activate=True)
from gitfanout import api
print(api.value, 'subprocess' in sys.modules)
"""
        # The second interpreter reuses the cache without loading the Git subprocess machinery.
        for sources, expected in (([repo], b"42 True"), ([], b"42 False")):
            with self.subTest(sources=sources):
                result = subprocess.run(  # noqa: S603 - fixed program using this interpreter
                    [
                        sys.executable,
                        "-ISB",
                        "-c",
                        program,
                        bootstrap.__file__,
                        self.root,
                        *sources,
                    ],
                    capture_output=True,
                    check=True,
                    timeout=60,
                    env={**os.environ, "GIT_DIR": str(self.root / "wrong")},
                )
                self.assertEqual(result.stdout.strip(), expected)
                bootstrap.verify(self.root)

    def test_offline_reuse_and_tamper_refusal(self) -> None:
        with self.assertRaisesRegex(ValueError, "missing"):
            bootstrap.prepare(self.root)
        with patch.object(bootstrap, "blobs", return_value=self.modules) as fetch:
            self.assertEqual(bootstrap.prepare(self.root, self.root), self.directory)
            self.assertEqual(bootstrap.prepare(self.root), self.directory)
            package = self.directory / "gitfanout"
            (package / "__pycache__").mkdir()
            bootstrap.verify(self.root)
            extra = self.directory / "shadow.py"
            extra.touch()
            with self.assertRaisesRegex(ValueError, "unexpected"):
                bootstrap.prepare(self.root)
            extra.unlink()
            (package / "extra.py").touch()
            with self.assertRaisesRegex(ValueError, "unexpected"):
                bootstrap.verify(self.root)
            (package / "extra.py").unlink()
            (package / "api.py").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "differs"):
                bootstrap.prepare(self.root, self.root)
            fetch.assert_called_once()

    def test_bad_inventory_or_digest_never_published(self) -> None:
        for blobs in ({"__init__.py": b""}, {**self.modules, "api.py": b"changed"}):
            with patch.object(bootstrap, "blobs", return_value=blobs):
                with self.assertRaisesRegex(ValueError, "differs"):
                    bootstrap.prepare(self.root, self.root)
                self.assertFalse(self.directory.exists())

    def test_offline_seed_copies_only_verified_sources_to_a_private_cache(self) -> None:
        primary = self.root / "primary"
        source = primary / "out" / "gitfanout" / self.revision / "gitfanout"
        source.mkdir(parents=True)
        for name, data in self.modules.items():
            (source / name).write_bytes(data)
        bytecode = source / "__pycache__"
        bytecode.mkdir()
        (bytecode / "api.pyc").write_bytes(b"stale")
        with patch.object(bootstrap, "_git", side_effect=AssertionError("ran Git")):
            self.assertEqual(bootstrap.prepare(self.root, seed=primary), self.directory)
            package = self.directory / "gitfanout"
            self.assertFalse((package / "__pycache__").exists())
            (source / "api.py").write_bytes(b"changed")
            self.assertEqual(bootstrap.prepare(self.root, seed=primary), self.directory)
            self.assertEqual((package / "api.py").read_bytes(), self.modules["api.py"])
            bootstrap.verify(self.root)

    def test_seed_must_match_the_destination_pin_before_publication(self) -> None:
        worker = self.root / "worker"
        write_json(worker / "tools" / self.pin.name, json.loads(self.pin.read_bytes()))
        self.modules["api.py"] = b"different"
        self.files["api.py"] = hashlib.sha256(self.modules["api.py"]).hexdigest()
        self.write_pin()
        with patch.object(bootstrap, "blobs", return_value=self.modules):
            bootstrap.prepare(self.root, self.root)
        with self.assertRaisesRegex(ValueError, "differs"):
            bootstrap.prepare(worker, seed=self.root)
        self.assertFalse((worker / "out").exists())

    def test_concurrent_first_use_verifies_winning_cache(self) -> None:
        with (
            patch.object(bootstrap, "blobs", return_value=self.modules),
            ThreadPoolExecutor(max_workers=4) as pool,
        ):
            paths = list(pool.map(partial(bootstrap.prepare, self.root), [self.root] * 8))
        self.assertEqual(paths, [self.directory] * 8)
        bootstrap.verify(self.root)
        self.assertEqual(list(self.directory.parent.iterdir()), [self.directory])

    def test_malformed_pins_fail_before_git(self) -> None:
        valid = json.loads(self.pin.read_bytes())
        invalid = [
            {"revision": "main"},
            {"repository": "https://example.invalid"},
            {"extra": True},
            {"files": {}},
            {"files": {"__init__.py": "1"}},
            *({"files": {**self.files, name: "1" * 64}} for name in ("../a.py", "aux.py")),
        ]
        with patch.object(bootstrap, "blobs", side_effect=AssertionError("ran Git")):
            for change in invalid:
                write_json(self.pin, {**valid, **change})
                with self.assertRaises(ValueError):
                    bootstrap.prepare(self.root, self.root)
            self.pin.write_bytes(b'{"files": {}, "files": {}}')
            with self.assertRaisesRegex(ValueError, "duplicate"):
                bootstrap.read(self.root)
