# SPDX-License-Identifier: Apache-2.0
"""Offline export and inventory checks."""

import hashlib
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

from gitfanout import worktree
from gitfanout.atomic import write_json
from gitfanout.pin import REPOSITORY, verify
from scripts import sync as exporter


class PinTests(unittest.TestCase):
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
                        exporter.sync(tools, revision, check=True)

    def test_unexpected_missing_and_modified_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp)
            package = tools / "gitfanout"
            package.mkdir()
            module = package / "__init__.py"
            write_json(tools / "gitfanout-pin.json", {
                "repository": REPOSITORY, "revision": "1" * 40,
                "files": {module.name: hashlib.sha256(b"original").hexdigest()}})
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
