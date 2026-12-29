# SPDX-License-Identifier: Apache-2.0
"""Offline export and inventory checks."""

import hashlib
import io
import tempfile
import unittest
from contextlib import redirect_stderr
from functools import partial
from pathlib import Path
from unittest.mock import patch

from gitfanout import worktree
from gitfanout.atomic import read_json, write_json
from gitfanout.pin import REPOSITORY, verify
from scripts import sync as exporter


class PinTests(unittest.TestCase):
    def test_pin_only_writes_and_checks_the_manifest_without_exporting_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp)
            revision = "a" * 40
            args = [tmp, "--revision", revision, "--pin-only"]
            manifest = tools / "gitfanout-pin.json"
            blobs = {"__init__.py": b"# package", "worktree.py": b"# module"}
            with patch.object(exporter, "_blobs", return_value=blobs):
                self.assertEqual(exporter.main(args), 0)
                self.assertEqual(list(tools.iterdir()), [manifest])
                self.assertEqual(
                    read_json(manifest),
                    {
                        "repository": REPOSITORY,
                        "revision": revision,
                        "files": {
                            name: hashlib.sha256(data).hexdigest() for name, data in blobs.items()
                        },
                    },
                )
                self.assertEqual(exporter.main([*args, "--check"]), 0)
                original = manifest.read_bytes()
                with self.assertRaisesRegex(ValueError, "pin differs"):
                    exporter.sync(tools, "b" * 40, check=True, pin_only=True)
                blobs["extra.py"] = b"# another module"
                with self.assertRaisesRegex(ValueError, "pin differs"):
                    exporter.sync(tools, revision, check=True, pin_only=True)
                self.assertEqual(manifest.read_bytes(), original)
                self.assertFalse((tools / "gitfanout").exists())

    def test_pin_only_refuses_to_desynchronize_an_existing_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp)
            with patch.object(exporter, "_blobs", return_value={"__init__.py": b"# package"}):
                exporter.sync(tools, "1" * 40)
                with self.assertRaisesRegex(ValueError, "vendored"):
                    exporter.sync(tools, "2" * 40, pin_only=True)
                exporter.sync(tools, "1" * 40, check=True)

    def test_export_uses_the_package_layout_of_the_pinned_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            git = partial(worktree._git, root)
            git("init", "-q", "-b", "main")
            git("config", "user.name", "GitFanout Test")
            git("config", "user.email", "test@example.invalid")
            git("config", "commit.gpgsign", "false")
            revisions: dict[str, bytes] = {}
            for source in ("gitfanout", "src/gitfanout"):
                module = root / source / "__init__.py"
                module.parent.mkdir(parents=True)
                data = f"# {source}".encode()
                module.write_bytes(data)
                if source == "src/gitfanout":
                    (module.parent / "py.typed").touch()
                git("add", "-A")
                git("commit", "-qm", source)
                revisions[git("rev-parse", "HEAD").decode().strip()] = data
                module.unlink()

            tools = root / "tools"
            tools.mkdir()
            with patch.object(exporter, "ROOT", root):
                for revision, data in revisions.items():
                    with self.subTest(revision=revision):
                        exporter.sync(tools, revision)
                        self.assertEqual((tools / "gitfanout" / "__init__.py").read_bytes(), data)
                        self.assertFalse((tools / "gitfanout" / "py.typed").exists())
                        exporter.sync(tools, revision, check=True)

    def test_sha256_pin_requires_a_full_commit_and_regular_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            git = partial(
                worktree._git,
                root,
                "-c",
                "user.name=GitFanout Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
            )
            git("init", "-q", "-b", "main", "--object-format=sha256")
            module = root / "gitfanout" / "__init__.py"
            module.parent.mkdir()
            module.write_bytes(b"# original")
            git("add", "-A")
            git("commit", "-qm", "base")
            revision = git("rev-parse", "HEAD").decode().strip()
            tools = root / "tools"
            tools.mkdir()
            with patch.object(exporter, "ROOT", root):
                with self.assertRaisesRegex(ValueError, "full commit"):
                    exporter.sync(tools, revision[:40])
                self.assertFalse((tools / "gitfanout").exists())
                exporter.sync(tools, revision)
                exporter.sync(tools, revision, check=True)

                # Record a symlink in the index without needing OS symlink privileges.
                blob = git("rev-parse", "HEAD:gitfanout/__init__.py").decode().strip()
                git("update-index", "--add", "--cacheinfo", f"120000,{blob},gitfanout/link.py")
                git("commit", "-qm", "link")
                with self.assertRaisesRegex(ValueError, "regular file"):
                    exporter.sync(tools, git("rev-parse", "HEAD").decode().strip())
                exporter.sync(tools, revision, check=True)

    def test_hardlink_refusal_precedes_any_module_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp)
            package = tools / "gitfanout"
            original = {"__init__.py": b"# original", "last.py": b"# second"}
            changed = {"__init__.py": b"# changed", "last.py": b"# second"}
            with patch.object(exporter, "_blobs", side_effect=[original, changed]):
                exporter.sync(tools, "1" * 40)
                (tools / "hardlink").hardlink_to(package / "last.py")
                with self.assertRaisesRegex(ValueError, "hardlink"):
                    exporter.sync(tools, "2" * 40)
            self.assertEqual((package / "__init__.py").read_bytes(), original["__init__.py"])
            verify(tools)

    def test_cli_rejects_abbreviated_options_and_revisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
                exporter.main([tmp, "--rev", "HEAD"])
            self.assertEqual(failure.exception.code, 2)
            errors = io.StringIO()
            with redirect_stderr(errors):
                self.assertEqual(exporter.main([tmp, "--revision", "HEAD"]), 1)
            self.assertIn("full commit", errors.getvalue())

    def test_unexpected_missing_and_modified_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp)
            package = tools / "gitfanout"
            package.mkdir()
            module = package / "__init__.py"
            write_json(
                tools / "gitfanout-pin.json",
                {
                    "repository": REPOSITORY,
                    "revision": "1" * 40,
                    "files": {module.name: hashlib.sha256(b"original").hexdigest()},
                },
            )
            with self.assertRaises(ValueError):
                verify(tools)
            module.write_bytes(b"modified")
            with self.assertRaises(ValueError):
                verify(tools)
            module.write_bytes(b"original")
            verify(tools)
            (package / "extra.py").touch()
            with self.assertRaises(ValueError):
                verify(tools)
