# SPDX-License-Identifier: Apache-2.0
"""Strict decoding and durable publication of journals and snapshots."""

import tempfile
import unittest
from pathlib import Path
from typing import override
from unittest.mock import patch

from gitfanout.atomic import read_json, write_bytes, write_json


class AtomicTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state.json"

    def test_invalid_input_is_rejected_even_in_nested_values(self) -> None:
        for document in (
            "[]",
            '{"worker":{"id":1,"id":2}}',
            '{"data":[NaN]}',
            '{"data":Infinity}',
            '{"data":-Infinity}',
            '{"data":1e999}',
        ):
            with self.subTest(document=document[:30]), self.assertRaises(ValueError):
                self.path.write_text(document, encoding="utf-8")
                read_json(self.path)

    def test_failures_leave_the_previous_file_and_no_temporary_files(self) -> None:
        original = {"data": [1.5, "é"]}
        write_json(self.path, original)
        with self.assertRaises(ValueError):
            write_json(self.path, {"data": float("nan")})
        for operation in ("os.fsync", "pathlib.Path.replace"):
            with (
                self.subTest(operation=operation),
                patch(operation, side_effect=OSError("interruption")),
                self.assertRaisesRegex(OSError, "interruption"),
            ):
                write_bytes(self.path, b"partial")
            self.assertEqual(read_json(self.path), original)
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_replacement_does_not_mutate_hard_links(self) -> None:
        write_bytes(self.path, b"old")
        other = self.path.with_name("other")
        other.hardlink_to(self.path)
        write_bytes(self.path, b"new")
        self.assertEqual(self.path.read_bytes(), b"new")
        self.assertEqual(other.read_bytes(), b"old")
