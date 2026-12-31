# SPDX-License-Identifier: Apache-2.0
"""Exercise the optional journal comparison without requiring a HoldFast checkout."""

import hashlib
import ntpath
import re
import struct
import tempfile
import unittest
from itertools import product
from pathlib import Path
from unittest.mock import Mock, patch

from gitfanout import _journal, manager, retire, worktree
from gitfanout.atomic import write_json
from scripts import check_holdfast as replay
from scripts import journal_cases, native_journal


class JournalReplayTests(unittest.TestCase):
    def test_samples_cover_the_manager_and_preserve_result_identity(self) -> None:
        self.assertEqual(replay.PHASES.keys(), manager._STATUSES)
        calls = {
            str(call) for case in replay.samples() for call in replay.decisions(case, replay.SAMPLE)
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
                replay.evaluator(root, b"")

    def test_proof_binds_the_translation_and_rejects_axioms(self) -> None:
        ledger = Mock()
        ledger.ledger.return_value = ()
        rocq = Mock()
        rocq.verify_gallina_units.return_value = (["Unproved"], 0, 0)
        with (
            patch.object(replay, "import_module", side_effect=[ledger, rocq]),
            self.assertRaisesRegex(ValueError, "unexpected assumptions"),
        ):
            replay.audit("translated journal", "translated properties", "lifted properties")
        args, options = rocq.verify_gallina_units.call_args
        self.assertEqual(args[0][0], ("JournalSource.v", b"translated journal"))
        self.assertEqual(args[0][1], ("JournalLaws.v", b"translated properties"))
        self.assertEqual(args[0][2], ("JournalProofs.v", b"lifted properties"))
        self.assertIn("Laws.CheckoutPermission", options["theorem_refs"])
        self.assertIn("Laws.BatchCodeSpec", options["theorem_refs"])
        self.assertIn("Laws.KeepEarly", options["theorem_refs"])
        self.assertIn("JournalProof.PrefixScan", options["theorem_refs"])
        self.assertIn("JournalProof.ValidationRequired", options["theorem_refs"])
        self.assertFalse(options["use_cache"])
        self.assertIn("JournalProof.CompletedWorkers", options["theorem_refs"])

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

    def test_projection_preserves_comments_and_checks_u32(self) -> None:
        source = b"public const Nat Initial = 1; // Nat 12\n"
        self.assertEqual(
            native_journal.machine_source(source),
            b"public const u32 Initial = 1u32; // Nat 12\n",
        )
        codes = {"Complete": 5}
        maximum = replay.Decision("AcceptBatch", ("Complete", True, 2**32 - 1, 0, 0))
        self.assertEqual(maximum.row(codes.__getitem__), b"1 5 1 4294967295 0 0\n")
        overflow = replay.Decision("AcceptBatch", (1, False, 2**32, 0, 0))
        with self.assertRaisesRegex(ValueError, "u32"):
            overflow.row(codes.__getitem__)

    def test_native_disagreement_or_missing_results_fail(self) -> None:
        cases = {b"1 1 0 0 0 0\n": True, b"2 0 1 1 1 1\n": False}
        with patch("sys.platform", "linux"):
            for output in (b"1\n1\n", b"1\n", b"1\n0\n1\n", b"1\n2\n"):
                with (
                    self.subTest(output=output),
                    patch.object(native_journal, "execute", return_value=output),
                    self.assertRaisesRegex(ValueError, "differ"),
                ):
                    native_journal.check(replay.ROOT, b"source", cases)
        with self.assertRaisesRegex(ValueError, "changed"):
            native_journal.execute(replay.ROOT, "wrong-source", b"")


class QualificationTests(unittest.TestCase):
    def test_matrix_requires_decisions_and_their_native_rows(self) -> None:
        answers = dict(journal_cases.matrix())
        self.assertEqual(len(answers), 1104)
        self.assertTrue(answers[replay.Decision("AcceptBatch", (5, True, 1, 1, 1))])
        self.assertFalse(answers[replay.Decision("AcceptBatch", (4, True, 1, 2**32 - 1, 1))])
        self.assertTrue(answers[replay.Decision("AcceptResult", (False, 2, True, True, False))])
        rows = {call.row(int): answer for call, answer in answers.items()}
        with patch("builtins.print"):
            journal_cases.check_matrix(answers.__getitem__, rows)
        rows.popitem()
        with self.assertRaisesRegex(ValueError, "does not cover"):
            journal_cases.check_matrix(answers.__getitem__, rows)
        with self.assertRaisesRegex(ValueError, "decision table expects"):
            journal_cases.check_matrix(lambda _: False, {})

    def test_mixed_ownership_agrees_with_the_standalone_reader(self) -> None:
        cases = list(journal_cases.mixed_journals(replay.ROOT))
        self.assertEqual([label for label, ok, _ in cases if ok], ["complete", "interrupted"])
        self.assertEqual(len(cases), 9)
        for label, accepted, value in cases:
            with self.subTest(label=label):
                if accepted:
                    replay.Local([])._validated(value, replay.SAMPLE, replay.ROOT)
                else:
                    with self.assertRaises(manager.FanoutError):
                        replay.Local([])._validated(value, replay.SAMPLE, replay.ROOT)

    def test_source_and_c_receipts_are_independent(self) -> None:
        source, emitted = b"source", b"c"
        receipt: dict[str, object] = {
            "source_sha256": hashlib.sha256(source).hexdigest(),
            "lowered_c_sha256": hashlib.sha256(emitted).hexdigest(),
        }
        native_journal.check_receipt(receipt, source, emitted)
        for machine, lowered in ((b"changed", emitted), (source, b"changed")):
            with self.assertRaisesRegex(ValueError, "receipt differs"):
                native_journal.check_receipt(receipt, machine, lowered)

    def test_a_compile_failure_cannot_count_as_a_detected_mutation(self) -> None:
        source = (replay.ROOT / "src" / "holdfast" / "Journal.hf").read_bytes()
        with (
            patch.object(replay, "evaluator", return_value=lambda _: True),
            patch.object(
                native_journal, "lower_and_run", side_effect=RuntimeError("compile error")
            ),
            self.assertRaisesRegex(RuntimeError, "compile error"),
        ):
            replay.qualify_changes(replay.ROOT, source, lambda _: False)

    def test_qualification_checks_the_compiler_before_import(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "scripts").mkdir()
            pin = root / "scripts" / "holdfast-revision"
            revision = "a" * 40
            with (
                patch.object(replay, "ROOT", root),
                patch.object(worktree, "_commit_and_paths") as git,
                patch.object(worktree, "_git", return_value=b"") as status,
            ):
                for data in (b"", b"a\n", b"A" * 40 + b"\n", b"a" * 40, b"a" * 40 + b"\r\n"):
                    pin.write_bytes(data)
                    with self.assertRaisesRegex(ValueError, "invalid HoldFast"):
                        replay.qualification_revision(root)
                git.assert_not_called()
                pin.write_bytes(revision.encode() + b"\n")
                for candidate in (("b" * 40, (root,)), (revision, (root.parent,))):
                    git.return_value = candidate
                    with self.assertRaisesRegex(ValueError, "requires a HoldFast checkout"):
                        replay.qualification_revision(root)
                git.return_value = (revision, (root,))
                self.assertEqual(replay.qualification_revision(root), revision)
                status.return_value = b" M tools/compiler.py"
                with self.assertRaisesRegex(ValueError, "clean HoldFast"):
                    replay.qualification_revision(root)

    def test_wrong_compiler_stops_qualification_before_evaluation(self) -> None:
        with (
            patch("sys.argv", ["check_holdfast.py", "--holdfast-root", ".", "--qualify"]),
            patch.object(replay, "qualification_revision", side_effect=ValueError("wrong pin")),
            patch.object(replay, "evaluator") as setup,
            patch("sys.stderr"),
            self.assertRaises(SystemExit) as failed,
        ):
            replay.main()
        self.assertEqual(failed.exception.code, 2)
        setup.assert_not_called()

    def test_qualification_requests_both_proof_and_native_and_stops_on_failure(self) -> None:
        with (
            patch("sys.argv", ["check_holdfast.py", "--holdfast-root", ".", "--qualify"]),
            patch.object(replay, "qualification_revision", return_value="a" * 40),
            patch.object(replay, "evaluator") as setup,
            patch.object(replay.generate_journal, "verify"),
            patch.object(native_journal, "check_installed"),
            patch.object(journal_cases, "check_matrix"),
            patch.object(replay, "qualify_journals"),
            patch.object(replay, "qualify_changes"),
            patch.object(replay, "qualify_recovery"),
            patch.object(replay, "qualify_branches"),
            patch.object(replay, "qualify_diff"),
            patch.object(replay, "samples", return_value=[]),
            patch.object(native_journal, "check", side_effect=ValueError("bad reply")) as native,
            patch("builtins.print") as log,
            patch("sys.stderr"),
            self.assertRaises(SystemExit) as refused,
        ):
            replay.main()
        self.assertEqual(refused.exception.code, 2)
        self.assertTrue(setup.call_args.kwargs["prove"])
        self.assertIs(setup.call_args.kwargs["native"], native.call_args.args[2])
        self.assertTrue(native.call_args.kwargs["qualify"])
        self.assertNotIn("qualification passed", str(log.call_args_list))


class InstalledJournalTests(unittest.TestCase):
    def test_header_projection_checks_error_order_and_legacy_policy(self) -> None:
        self.assertEqual(replay.check_headers(replay.ROOT, replay.SAMPLE), 256)
        with (
            patch.object(_journal, "HEADER", "0" * 256),
            self.assertRaisesRegex(ValueError, "journal header diagnostic"),
        ):
            replay.check_headers(replay.ROOT, replay.SAMPLE)

    def test_all_installed_cells_against_independent_decisions(self) -> None:
        source = (replay.ROOT / "src" / "holdfast" / "Journal.hf").read_bytes()
        self.assertEqual(_journal.SOURCE_SHA256, hashlib.sha256(source).hexdigest())
        reference = dict(journal_cases.matrix())
        counts = journal_cases.COUNTS
        self.assertEqual(len(_journal.BATCH), 16)
        self.assertEqual(len(_journal.RESULT), 2)
        for row in _journal.BATCH:
            self.assertEqual(len(row), 24)
        for workers, results, known in product(counts, repeat=3):
            for column in range(24):
                phase = column // 4 + 1
                call = replay.Decision(
                    "AcceptBatch",
                    (1 if phase == 6 else phase, bool(column % 4), workers, results, known),
                )
                if reference[call]:
                    manager._batch_error(column, workers, results, known)
                else:
                    with self.assertRaises(manager.FanoutError):
                        manager._batch_error(column, workers, results, known)
        # Order comparisons must remain exact beyond the represented u32 replay.
        huge = 1 << 256
        manager._batch_error(17, huge, huge, huge)
        with self.assertRaisesRegex(manager.FanoutError, "unfinished workers"):
            manager._batch_error(17, huge, huge - 1, huge - 1)
        with self.assertRaisesRegex(manager.FanoutError, "unknown worker"):
            manager._batch_error(17, huge, huge + 1, huge + 1)
        for name, status in (("retired", 1), ("retained-host-managed", 2)):
            self.assertEqual(len(_journal.RESULT[name]), 16)
            for i, code in enumerate(_journal.RESULT[name]):
                call = replay.Decision(
                    "AcceptResult", (bool(i & 8), status, bool(i & 4), bool(i & 2), bool(i & 1))
                )
                self.assertEqual(code == "1", reference[call], call)

    def test_holdfast_name_patterns_match_original_grammar(self) -> None:
        slug = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,78}[a-z0-9])?")
        oid = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
        for size in range(130):
            word = "a" * size
            self.assertEqual(worktree.portable_name(word), bool(slug.fullmatch(word)))
            self.assertEqual(worktree.is_commit_id(word), bool(oid.fullmatch(word)))
        for char in (*map(chr, range(256)), "\uff18", "\u03c3", "\udcff", "\U0010ffff"):
            for name in (char, char + "x", "x" + char, "x" + char + "y"):
                self.assertEqual(worktree.portable_name(name), bool(slug.fullmatch(name)), name)
            for size in (40, 64):
                for index in (0, size // 2, size - 1):
                    name = "b" * index + char + "a" * (size - index - 1)
                    self.assertEqual(worktree.is_commit_id(name), bool(oid.fullmatch(name)), name)
        devices = {"con", "prn", "aux", "nul"} | {
            f"{port}{number}" for port in ("com", "lpt") for number in range(1, 10)
        }
        self.assertEqual(set(_journal.DEVICES.split("|")), devices)
        for name in devices:
            self.assertFalse(worktree.portable_name(name))
            self.assertTrue(worktree.portable_name(name + "-x"))
            for i, replacement in product(range(len(name)), _journal.INTERIOR):
                word = name[:i] + replacement + name[i + 1 :]
                expected = bool(slug.fullmatch(word)) and not ntpath.isreserved(word)
                self.assertEqual(worktree.portable_name(word), expected, word)
        for word in ("com", "lpt", "com10", "lpt19", "xcon", "nul7", "conin$", "lpt¹"):
            expected = bool(slug.fullmatch(word)) and not ntpath.isreserved(word)
            self.assertEqual(worktree.portable_name(word), expected, word)

    def test_project_revision_and_historical_phases(self) -> None:
        class Project(manager.Manager[manager.Batch]):
            policy = "project"
            legacy_statuses = frozenset({"published"})

        _, _, case = next(journal_cases.mixed_journals(replay.ROOT))
        case["policy"] = Project.policy
        del case["validated_revision"]
        Project()._validated(case, replay.SAMPLE, replay.ROOT)
        case["status"] = "published"
        with self.assertRaisesRegex(manager.FanoutError, "invalid retirement journal"):
            Project()._validated(case, replay.SAMPLE, replay.ROOT)
        case["retired"] = {}
        Project()._validated(case, replay.SAMPLE, replay.ROOT)
        case["policy"] = "gitfanout"
        with self.assertRaisesRegex(manager.FanoutError, "invalid batch status"):
            replay.Local([])._validated(case, replay.SAMPLE, replay.ROOT)

    def test_regeneration_rejects_stale_data(self) -> None:
        with (
            patch.object(replay.generate_journal, "table", return_value=b"different"),
            self.assertRaisesRegex(ValueError, "differs from HoldFast"),
        ):
            replay.generate_journal.verify(b"source")

    def test_resume_and_edit_decisions_cover_all_inputs(self) -> None:
        for table, width, accepting in (
            (_journal.RESUME, 2, {1, 2, 3}),
            (_journal.EDIT, 3, {0, 1, 7}),
            (_journal.INSPECT, 3, {4}),
            (_journal.REUSE, 5, {19}),
        ):
            self.assertEqual(len(table), 2**width)
            for index in range(2**width):
                facts = tuple(ch == "1" for ch in f"{index:0{width}b}")
                self.assertEqual(worktree._decision(table, *facts), index in accepting)
        for paths, message in (([], "summary"), (["source"], None), (["source"], " \t")):
            with self.assertRaisesRegex(manager.FanoutError, "supplied together"):
                manager._check_edits(paths, message)

    def test_checkout_decisions_preserve_probe_order_and_errors(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            admin = root / "admin"
            admin.mkdir()
            (admin / "gitdir").write_text(str(root / ".git"), encoding="utf-8")
            base = "a" * 40
            for flags in product((False, True), repeat=5):
                local, stable, expected, equal, exact = flags
                head = base if equal else "b" * 40
                branch = "topic" if expected else "other"
                ref = ("refs/heads/" if local else "refs/tags/") + branch
                record = worktree.Worktree(str(root), head if stable else "c" * 40, branch)
                failure = None
                if not local:
                    failure = "not a local branch"
                elif not stable:
                    failure = "HEAD or branch changed"
                elif not expected:
                    failure = "expected branch"
                elif exact and not equal:
                    failure = "expected exact base"
                with (
                    self.subTest(flags=flags),
                    patch.object(
                        worktree, "_commit_and_paths", return_value=(head, (root, root, admin))
                    ),
                    patch.object(worktree, "_git", return_value=ref.encode()) as git,
                ):
                    if failure is None:
                        summary, _ = worktree._verify_checkout(
                            record, "topic", base, root, exact=exact
                        )
                        self.assertEqual(summary["exact_base"], equal)
                    else:
                        with self.assertRaisesRegex(worktree.WorktreeError, failure):
                            worktree._verify_checkout(record, "topic", base, root, exact=exact)
                    probe = local and stable and expected and not equal
                    self.assertEqual(git.call_count, 1 + probe)
                    if probe:
                        git.assert_called_with(root, "merge-base", "--is-ancestor", base, head)

    def test_ignore_and_incoming_comparisons_cover_each_row(self) -> None:
        for facts in product((False, True), repeat=5):
            self.assertEqual(
                worktree._code(_journal.IGNORE, *facts) == "1",
                facts == (True, True, False, True, False),
            )
        for merged, based, single in product((False, True), repeat=3):
            expected = "0" if merged else "2" if single and not based else "1"
            self.assertEqual(worktree._code(_journal.INCOMING, merged, based, single), expected)
        for workers, output, top, journal in product((False, True), repeat=4):
            code = worktree._code(_journal.RESERVED, workers, output, top, journal)
            self.assertEqual(code == "1", workers or (output and top) or (output and journal))

    def test_handoff_and_lexical_admission_tables(self) -> None:
        for facts in product((False, True), repeat=5):
            self.assertEqual(
                worktree._decision(_journal.RELATIVE, *facts),
                facts == (True, False, False, False, False),
            )
        for facts in product((False, True), repeat=4):
            self.assertEqual(worktree._decision(_journal.WORKER, *facts), all(facts))
        for a, b, c in product((False, True), repeat=3):
            archive = "1" if not a or b else "2" if c else "0"
            availability = "0" if not a else "1" if b else "2" if c else "0"
            self.assertEqual(worktree._code(_journal.ARCHIVE, a, b, c), archive)
            self.assertEqual(worktree._code(_journal.AVAILABILITY, a, b, c), availability)
            self.assertEqual(
                worktree._decision(_journal.FREE_BRANCH, a, b, c), not (a and (not b or not c))
            )
            self.assertEqual(
                worktree._decision(_journal.ARGUMENT, a, b, c), not c and (not a or not b)
            )
            self.assertEqual(worktree._decision(_journal.EXPLICIT, a, b, c), a and b and c)
        for a, b in product((False, True), repeat=2):
            self.assertEqual(worktree._decision(_journal.HANDOFF, a, b), a and not b)
            self.assertEqual(worktree._decision(_journal.DEDICATED, a, b), a and not b)
            self.assertEqual(worktree._decision(_journal.FOLLOW, a, b), not (a or b))

    def test_branch_occupancy_depends_on_registration_and_stage(self) -> None:
        record = retire.LaneRecord("worker", "a" * 40, "ref", True, "lane", "root", "repo", "admin")
        for removing, branch, path in product(
            (False, True), ("other", "ref"), ("worker", "elsewhere")
        ):
            item = worktree.Worktree(path, branch=branch)
            with patch.object(retire, "_git", return_value=record.head.encode()):
                if branch == "ref" and (path != "worker" or not removing):
                    with self.assertRaisesRegex(retire.RetirementError, "checked out"):
                        retire._branch_safe(
                            replay.ROOT, record, record.head, removing=removing, records=[item]
                        )
                else:
                    self.assertTrue(
                        retire._branch_safe(
                            replay.ROOT, record, record.head, removing=removing, records=[item]
                        )
                    )

    def test_reserved_path_matching_stops_at_component_boundaries(self) -> None:
        tip = "a" * 40
        base = "b" * 40
        for path, protected in (
            ("Out/FANOUT/batch/state.json", True),
            ("out/fanout", True),
            (".WORKTREES", True),
            (".worktrees/worker/file", True),
            ("OUT", True),
            ("output", False),
            ("out/fanout-old/notes", False),
            ("foo/out/fanout", False),
            (".worktrees.tmp/worker", False),
            ("out/other/fanout", False),
        ):
            raw = f"{tip}\0{path}\0".encode()
            with self.subTest(path=path), patch.object(worktree, "_git", return_value=raw):
                changes = manager._reserved_changes(replay.ROOT, base, {tip})
                self.assertEqual(changes, {tip: path} if protected else {})

    def test_holdfast_change_adapter_preserves_header_order_and_one_git_query(self) -> None:
        self.addCleanup(worktree.configure)
        tips = ("a" * 40, "b" * 40)
        raw = f"{tips[1]}\0out\0{tips[0]}\0.worktrees".encode()
        scan = Mock(return_value=b"\2\2" + struct.pack("<IIII", 86, 96, 41, 44))
        worktree.configure(scan_changes=scan)
        with patch.object(worktree, "_git", return_value=raw) as git:
            changed = manager._reserved_changes(replay.ROOT, "c" * 40, set(tips))
        self.assertEqual(list(changed.items()), [(tips[1], "out"), (tips[0], ".worktrees")])
        self.assertEqual(git.call_count, 1)
        scan.assert_called_once_with(raw, tips)

    def test_change_scan_rejects_missing_or_misframed_rows(self) -> None:
        tips = ("a" * 40,)
        raw = tips[0].encode() + b"\0out\0out\0"
        self.assertEqual(manager._change_rows(raw, tips, b"\1" + bytes(8)), {})
        for frame in (b"", bytes(9), b"\3" + bytes(8), bytes(10)):
            with self.assertRaises(manager.FanoutError):
                manager._change_rows(raw, tips, frame)
        for start, stop in ((0, 40), (41, 41), (41, 50), (42, 44), (41, 43), (41, 48)):
            with self.subTest(start=start, stop=stop), self.assertRaises(manager.FanoutError):
                manager._change_rows(raw, tips, b"\2" + struct.pack("<II", start, stop))

    def test_batch_steps_refuse_unvalidated_or_incomplete_closure(self) -> None:
        class Project(manager.Manager[manager.Batch]):
            legacy_statuses = frozenset({"published"})

        project = Project()
        _, _, sample = next(journal_cases.mixed_journals(replay.ROOT))
        state = project._validated(sample, replay.SAMPLE, replay.ROOT)
        phases = ("initialized", "integrating", "integrated", "retiring", "complete", "published")
        self.assertEqual(len(_journal.ACTIONS), 2 * len(phases))
        events = ("Merged", "Joined", "Validated", "Recorded", "Settled")
        self.assertEqual(tuple(_journal.NEXT), events)
        early = {"initialized", "integrating", "integrated", "published"}
        for status in phases:
            index = 2 * project._phase(status)
            actions = {"retiring": "02", "complete": "03"}.get(status, "11")
            self.assertEqual(_journal.ACTIONS[index : index + 2], actions)
        with self.assertRaisesRegex(manager.FanoutError, "invalid batch status"):
            project._phase("unknown")

        for phase, event, agree, full in product(phases, events, (False, True), (False, True)):
            expected = None
            if phase in early:
                expected = {"Merged": "integrating", "Joined": "integrated"}.get(event)
            if event == "Validated" and phase in {"integrated", "retiring"} and agree:
                expected = "retiring"
            if phase == "retiring" and agree:
                if event == "Recorded":
                    expected = "retiring"
                if event == "Settled" and full:
                    expected = "complete"
            case: manager.Batch = {
                **state,
                "status": phase,
                "validated_revision": state["base"] if not agree else state.get("revision", ""),
                "retired": state["retired"] if full else {},
            }
            with (
                self.subTest(phase=phase, event=event, agree=agree, full=full),
                patch.object(manager, "_save") as save,
            ):
                if expected is None:
                    with self.assertRaisesRegex(manager.FanoutError, "invalid batch transition"):
                        project._advance(case, replay.SAMPLE, event)
                    self.assertEqual(case["status"], phase)
                    save.assert_not_called()
                else:
                    project._advance(case, replay.SAMPLE, event)
                    self.assertEqual(case["status"], expected)
                    save.assert_called_once_with(replay.SAMPLE, case)

    def test_receipt_steps_cannot_skip_the_durable_removing_write(self) -> None:
        legal = {
            ("prepared", "BeginRemoval"): "removing",
            ("removing", "BeginRemoval"): "removing",
            ("removing", "EndRemoval"): "removed",
            ("removing", "Finalize"): "complete",
            ("removed", "Finalize"): "complete",
            ("complete", "Finalize"): "complete",
        }
        phases = ("prepared", "removing", "removed", "complete", "unknown")
        for phase, event in product(phases, ("BeginRemoval", "EndRemoval", "Finalize")):
            receipt: dict[str, object] = {"phase": phase}
            with self.subTest(phase=phase, event=event), patch.object(retire, "_write") as write:
                expected = legal.get((phase, event))
                if expected is None:
                    with self.assertRaises(retire.RetirementError):
                        retire._advance(replay.SAMPLE, receipt, event)
                    self.assertEqual(receipt["phase"], phase)
                    write.assert_not_called()
                else:
                    retire._advance(replay.SAMPLE, receipt, event)
                    self.assertEqual(receipt["phase"], expected)
                    write.assert_called_once_with(replay.SAMPLE, receipt)

    def test_recovery_permits_only_remaining_receipted_operations(self) -> None:
        phases = ("prepared", "removing", "removed", "complete")
        self.assertEqual(tuple(_journal.RECOVERY), phases)
        for phase, present, branch in product(phases, (False, True), (False, True)):
            with self.subTest(phase=phase, present=present, branch=branch):
                if not present and phase == "prepared":
                    error = "no durable removal receipt"
                elif present and phase in {"removed", "complete"}:
                    error = "removed worktree has been recreated"
                elif branch and phase == "complete":
                    error = "retired worker branch has been recreated"
                else:
                    self.assertEqual(retire._recovery(phase, present, branch), (present, branch))
                    continue
                with self.assertRaisesRegex(retire.RetirementError, error):
                    retire._recovery(phase, present, branch)
        for malformed in ("legacy", 0, {}, None):
            with self.assertRaisesRegex(retire.RetirementError, "invalid retirement receipt phase"):
                retire._recovery(malformed, True, True)

    def test_branch_disposition_and_ancestry_probe(self) -> None:
        record = retire.LaneRecord("path", "a" * 40, "ref", True, "lane", "root", "repo", "admin")
        for removing, current, revision in product(
            (False, True), ("", record.head, "b" * 40), (record.head, "b" * 40, "c" * 40)
        ):
            with (
                self.subTest(removing=removing, current=current, revision=revision),
                patch.object(retire, "_git", return_value=current.encode()) as git,
            ):
                if not current and removing:
                    error = "disappeared before removal"
                elif current and current != record.head:
                    error = "changed after handoff"
                else:
                    actual = retire._branch_safe(
                        replay.ROOT, record, revision, removing=removing, records=[]
                    )
                    self.assertEqual(actual, bool(current))
                    if current and not removing and current != revision:
                        self.assertEqual(git.call_count, 2)
                        git.assert_called_with(
                            replay.ROOT, "merge-base", "--is-ancestor", current, revision
                        )
                    else:
                        self.assertEqual(git.call_count, 1)
                    continue
                with self.assertRaisesRegex(retire.RetirementError, error):
                    retire._branch_safe(
                        replay.ROOT, record, revision, removing=removing, records=[]
                    )
                self.assertEqual(git.call_count, 1)

    def test_packed_index_rejects_invalid_storage_and_names(self) -> None:
        for result in (0, 1, 2, 3, 9, 11, 30, True):
            index = worktree._PackedBranches(Mock(return_value=result))
            with (
                self.subTest(result=result),
                self.assertRaisesRegex(worktree.WorktreeError, "invalid HoldFast"),
            ):
                index.insert("A", existing=True)
        callback = Mock()
        for name in ("", "a\0b"):
            with self.assertRaisesRegex(worktree.WorktreeError, "invalid or oversized"):
                worktree._PackedBranches(callback).insert(name)
        callback.assert_not_called()

    def test_branch_index_matches_the_pairwise_namespace_check(self) -> None:
        # Include existing refs that collide after case folding and a new
        # branch which must reserve its own prefix for subsequent proposals.
        pool = ("work", "WORK/A", "work/a/b", "work/ab", "Straße/tip", "main")
        proposals = (
            "WORK",
            "work/a",
            "work/A/B",
            "work/a/next",
            "work/ab/c",
            "work/aa",
            "strasse",
            "STRASSE/TIP",
            "Straße/tip/more",
            "Straße/other",
            "MAIN",
            "new/deep/path",
            "new",
            "new/DEEP/PATH",
            "New/Deep/neighbor",
        )
        for mask in range(1 << len(pool)):
            index = worktree._BranchIndex()
            branches = set()
            for bit, name in enumerate(pool):
                if mask & (1 << bit):
                    branches.add(name.casefold())
                    index.insert(name, existing=True)
            for name in proposals:
                key = name.casefold()
                with self.subTest(mask=mask, name=name):
                    if key in branches:
                        error = "branch already exists"
                    elif any(
                        key.startswith(f"{other}/") or other.startswith(f"{key}/")
                        for other in branches
                    ):
                        error = "branch namespace conflict"
                    else:
                        branches.add(key)
                        index.insert(name)
                        continue
                    with self.assertRaisesRegex(worktree.WorktreeError, error):
                        index.insert(name)
