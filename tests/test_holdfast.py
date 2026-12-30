# SPDX-License-Identifier: Apache-2.0
"""Exercise the optional journal comparison without requiring a HoldFast checkout."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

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

    def test_proof_binds_the_translation_and_rejects_axioms(self) -> None:
        ledger = Mock()
        ledger.ledger.return_value = ()
        rocq = Mock()
        rocq.verify_gallina_units.return_value = (["Unproved"], 0, 0)
        with (
            patch.object(replay, "import_module", side_effect=[ledger, rocq]),
            self.assertRaisesRegex(ValueError, "unexpected assumptions"),
        ):
            replay.audit("translated journal")
        args, options = rocq.verify_gallina_units.call_args
        self.assertEqual(args[0][0], ("JournalSource.v", b"translated journal"))
        self.assertFalse(options["use_cache"])
        self.assertIn("JournalProof.completed_workers", options["theorem_refs"])

    def test_multiple_journals_keep_any_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            args = ["check_holdfast.py", "--holdfast-root", directory]
            for batch, status in (("early", "complete"), ("valid", "initialized")):
                path = root / "out" / "fanout" / batch / "state.json"
                write_json(
                    path,
                    {**next(replay.samples()), "batch": batch, "root": str(root), "status": status},
                )
                args.extend(["--journal", str(path)])
            evaluate = Mock(side_effect=[False, True])
            with (
                patch("sys.argv", args),
                patch.object(replay, "samples", return_value=[]),
                patch.object(replay, "evaluator", return_value=evaluate),
                patch("builtins.print"),
            ):
                self.assertEqual(replay.main(), 1)
            self.assertEqual(evaluate.call_count, 2)
