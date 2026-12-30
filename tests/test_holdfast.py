# SPDX-License-Identifier: Apache-2.0
"""Exercise the optional journal comparison without requiring a HoldFast checkout."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gitfanout import manager
from gitfanout.atomic import write_json
from scripts import check_holdfast as replay


class JournalReplayTests(unittest.TestCase):
    def test_samples_cover_the_manager_and_preserve_result_identity(self) -> None:
        self.assertEqual(replay.PHASES.keys(), manager._STATUSES)
        calls = {
            call for case in replay.samples() for call in replay.decisions(case, replay.SAMPLE)
        }
        self.assertIn("AcceptBatch(Retiring, true, 2, 1, 1)", calls)
        self.assertIn("AcceptBatch(Complete, true, 2, 2, 1)", calls)
        self.assertIn("AcceptBatch(Complete, false, 2, 2, 2)", calls)
        self.assertIn("AcceptResult(true, Retired, true, true, false)", calls)
        self.assertIn("AcceptResult(false, Retained, true, false, true)", calls)

    def test_mismatch_and_non_boolean_are_errors(self) -> None:
        case = next(replay.samples())
        with self.assertRaisesRegex(ValueError, "Python accepted=True"):
            replay.compare(case, replay.SAMPLE, lambda _: False)
        with self.assertRaisesRegex(ValueError, "Boolean"):
            replay.compare(case, replay.SAMPLE, lambda _: 1)
        case["status"] = "complete"
        with self.assertRaisesRegex(ValueError, "Python accepted=False"):
            replay.compare(case, replay.SAMPLE, lambda _: True)

    def test_read_only_comparison_never_executes_the_saved_check(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "out" / "fanout" / "sample" / "state.json"
            case = {**next(replay.samples()), "root": str(root), "check": ["example"]}
            write_json(path, case)
            original = path.read_bytes()
            with patch("subprocess.run", side_effect=AssertionError("unexpected subprocess")):
                self.assertTrue(replay.compare(replay.read_json(path), path, lambda _: True))
            self.assertEqual(path.read_bytes(), original)
            with self.assertRaisesRegex(ValueError, "missing HoldFast toolchain"):
                replay.evaluator(root)
