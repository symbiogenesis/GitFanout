# SPDX-License-Identifier: Apache-2.0
"""Offline export and inventory checks."""

import hashlib
import tempfile
import unittest
from pathlib import Path

from gitfanout.atomic import write_json
from gitfanout.pin import REPOSITORY, verify


class PinTests(unittest.TestCase):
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
