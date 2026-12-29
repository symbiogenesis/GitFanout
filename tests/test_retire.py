# SPDX-License-Identifier: Apache-2.0
"""Regression tests for safe, resumable worktree retirement."""

import hashlib
import json
import sys
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from typing import override
from unittest.mock import patch

from gitfanout import native, retire, worktree


class RetirementTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="gitfanout-retire-")
        self.addCleanup(temp.cleanup)
        self.addCleanup(retire.configure)
        self.root = Path(temp.name).resolve()
        self.archive = self.root / "out" / "fanout" / "batch" / "retained"
        (self.root / ".gitignore").write_text("/.worktrees/\n/out/\n", encoding="utf-8")
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.org")
        self.git("config", "commit.gpgsign", "false")
        self.git("add", ".gitignore")
        self.git("commit", "-qm", "initial")
        self.head = self.git("rev-parse", "HEAD")
        worktree.create(self.root, "worker", self.head)
        self.path = self.root / ".worktrees" / "worker"
        self.record = retire.snapshot(self.root, self.path)

    def git(self, *args: str) -> str:
        return worktree._git(self.root, *args).decode().strip()

    def finish(self) -> dict[str, object]:
        return retire.retire(self.root, self.record, self.head, self.archive)

    def test_malformed_handoffs_are_rejected_before_use(self) -> None:
        data = retire.record_dict(self.record)
        for key, value in (
            ("path", "relative"),
            ("primary", str(self.root / ".." / self.root.name)),
            ("admin", "bad\0name"),
            ("owned", 1),
            ("branch", "work/worker\0"),
            ("head", self.head[:-1]),
            ("lane", "C:redirect"),
            ("lane_root", 42),
            ("log_root", ""),
            ("unexpected", None),
        ):
            with self.subTest(key=key), self.assertRaises(retire.RetirementError):
                retire.validate_record({**data, key: value})

    def test_invalid_receipt_stops_retirement(self) -> None:
        destination, _ = retire._archive(self.root, self.record, self.archive)
        path = destination / "retirement.json"
        checkout = destination / "checkout"
        data = {
            "record": retire.record_dict(self.record),
            "phase": "prepared",
            "revision": self.head,
        }
        for key, value in (
            ("revision", "HEAD"),
            ("phase", []),
            ("retained", [str(checkout)]),
            ("retained", [str(checkout / "log") + "\0"]),
            ("retained", [str(checkout / ".." / "outside")]),
            ("native", {"retained": [None]}),
        ):
            with self.subTest(key=key, value=value):
                retire._write(path, {**data, key: value})
                with self.assertRaises(retire.RetirementError):
                    self.finish()
                self.assertTrue(self.path.is_dir())

    def test_invalid_guest_result_preserves_worker_and_prior_receipt(self) -> None:
        with (
            patch.object(retire, "_guest", return_value={"retained": "log"}),
            self.assertRaisesRegex(retire.RetirementError, "invalid retained"),
        ):
            self.finish()
        self.assertTrue(self.path.is_dir())
        self.assertEqual(self.finish()["status"], "retired")

    def test_resume_legacy_journal_and_preserve_outputs(self) -> None:
        record = asdict(self.record)
        del record["log_root"]
        self.assertEqual(retire.validate_record(record), self.record)
        digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()[:16]
        destination = self.archive / f"worker-{digest}"
        (self.path / "out").mkdir()
        (self.path / "out" / "log").write_bytes(b"result")
        write = retire._write

        def interrupt(path: Path, receipt: dict[str, object]) -> None:
            if receipt["phase"] == "removed":
                raise OSError("interrupted")
            write(path, receipt)

        with (
            patch.object(retire, "_write", interrupt),
            self.assertRaisesRegex(OSError, "interrupted"),
        ):
            self.finish()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.git("branch", "--list", "work/worker"), "work/worker")
        saved = json.loads((destination / "retirement.json").read_bytes())
        self.assertEqual(saved["phase"], "removing")
        self.assertEqual(saved["record"], record)
        result = self.finish()
        self.assertEqual(result["archive"], str(destination))
        self.assertEqual((destination / "checkout" / "out" / "log").read_bytes(), b"result")
        self.assertEqual(self.git("branch", "--list", "work/worker"), "")
        self.assertEqual(self.finish(), result)

    def test_recreated_branch_with_same_tip_survives_replay(self) -> None:
        self.finish()
        self.git("branch", "work/worker", self.head)
        with self.assertRaisesRegex(retire.RetirementError, "recreated"):
            self.finish()
        self.assertEqual(self.git("rev-parse", "refs/heads/work/worker"), self.head)

    def test_recreated_worktree_with_same_tip_survives_replay(self) -> None:
        self.finish()
        worktree.create(self.root, "worker", self.head)
        with self.assertRaisesRegex(retire.RetirementError, "recreated"):
            self.finish()
        self.assertTrue(self.path.is_dir())

    def test_guest_configuration_and_host_ownership(self) -> None:
        with patch.object(retire, "_guest", return_value={}) as guest:
            host = replace(self.record, owned=False)
            result = retire.retire(self.root, host, self.head, self.archive)
            self.assertEqual(result["status"], "retained-host-managed")
            guest.assert_not_called()
        calls: list[str] = []

        def retain(record: retire.LaneRecord, batch: str, root: Path) -> dict[str, object]:
            self.assertEqual(root, self.root)
            self.assertEqual(record.log_root, "/logs")
            calls.append(batch)
            return {"retained": ["proof.log"]}

        retire.configure(guest=retain, log_root=lambda: "/logs")
        with self.assertRaisesRegex(retire.RetirementError, "identity changed"):
            self.finish()
        self.assertFalse(calls)
        self.record = retire.snapshot(self.root, self.path)
        self.assertEqual(self.finish()["native"], {"retained": ["proof.log"]})
        self.assertEqual(len(calls), 1)

    def test_late_output_blocks_removal(self) -> None:
        write = retire._write
        output = self.path / "out" / "late"

        def race(path: Path, receipt: dict[str, object]) -> None:
            write(path, receipt)
            if receipt["phase"] == "removing":
                output.parent.mkdir()
                output.write_bytes(b"changed")

        with (
            patch.object(retire, "_write", race),
            self.assertRaisesRegex(retire.RetirementError, "new ignored outputs"),
        ):
            self.finish()
        self.assertEqual(output.read_bytes(), b"changed")
        saved = Path(str(self.finish()["archive"])) / "checkout" / "out" / "late"
        self.assertEqual(saved.read_bytes(), b"changed")

    def test_unfinished_git_operation_prevents_retention(self) -> None:
        (Path(self.record.admin) / "sequencer").mkdir()
        with self.assertRaisesRegex(retire.RetirementError, "unfinished Git operation"):
            self.finish()
        self.assertTrue(self.path.exists())

    def test_ancestry_is_checked_once_per_removal_stage(self) -> None:
        self.git("commit", "-qm", "advance", "--allow-empty")
        self.head = self.git("rev-parse", "HEAD")
        with patch.object(retire, "_git", wraps=retire._git) as git:
            self.assertEqual(self.finish()["status"], "retired")
        ancestry = [call.args[3:] for call in git.call_args_list if call.args[1] == "merge-base"]
        # Before retention, after retention and before deleting the branch.
        self.assertEqual(ancestry, [(self.record.head, self.head)] * 3)

    def test_dirty_and_locked_workers_remain(self) -> None:
        self.git("worktree", "lock", str(self.path))
        with self.assertRaisesRegex(retire.RetirementError, "locked"):
            self.finish()
        self.git("worktree", "unlock", str(self.path))
        (self.path / "new").write_bytes(b"pending")
        with self.assertRaisesRegex(retire.RetirementError, "dirty"):
            self.finish()
        self.assertTrue(self.path.exists())


class HostRetentionTests(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "Windows reports a missing path below a file")
    def test_archive_parents_can_be_missing_but_not_regular_files(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder).resolve() / "archive"
            destination = parent / "checkout" / "log"
            retire._plain(destination)
            parent.touch()
            with self.assertRaises(NotADirectoryError):
                retire._plain(destination)

    def test_guest_lock_selectors_still_receive_tree_entries(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            lock = root / "build" / "worker.lock"
            lock.parent.mkdir()
            lock.touch()
            self.assertEqual(retire._tree_safe(root), [lock.parent, lock])
            self.assertEqual(retire._tree_safe(root, collect=False), [])

    def test_nested_repository_markers_block_checkout_removal(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / ".git").touch()
            marker = root / "nested" / ".git"
            marker.parent.mkdir()
            marker.touch()
            with self.assertRaisesRegex(retire.RetirementError, "nested checkout"):
                retire._tree_safe(root, checkout=True, collect=False)
            marker.unlink()
            marker.mkdir()
            with self.assertRaisesRegex(retire.RetirementError, "nested repository"):
                retire._tree_safe(root, checkout=True, collect=False)

    def test_replaced_output_stays_in_checkout(self) -> None:
        with tempfile.TemporaryDirectory(prefix="gitfanout-retain-") as folder:
            root = Path(folder).resolve()
            source = root / "log"
            original = root / "previous"
            destination = root / "archive"
            source.write_bytes(b"original")

            def replace_output(target: str) -> None:
                self.assertEqual(Path(target), destination / "checkout" / source.name)
                source.rename(original)
                source.write_bytes(b"new")

            with (
                patch.object(retire, "_git", return_value=b"log\0"),
                self.assertRaisesRegex(retire.RetirementError, "output changed"),
            ):
                retire._retain_host(root, destination, replace_output)
            self.assertEqual(source.read_bytes(), b"new")
            self.assertEqual(original.read_bytes(), b"original")


@unittest.skipIf(sys.platform == "win32", "native locks require POSIX")
class NativeTests(unittest.TestCase):
    def test_reused_selection_and_overlapping_targets(self) -> None:
        with tempfile.TemporaryDirectory(prefix="gitfanout-native-") as folder:
            root = Path(folder).resolve()
            first, second = root / "one", root / "two"
            first.touch()
            second.touch()
            target = root / "archive"
            selected = {first, second}
            with self.assertRaisesRegex(retire.RetirementError, "overlapping"):
                native.move_locked([(first, target), (second, target)], lambda: selected)

            snapshots = iter(({first, second}, {second}))

            def changed() -> set[Path]:
                selected.clear()
                selected.update(next(snapshots))
                return selected

            with self.assertRaisesRegex(retire.RetirementError, "locks changed"):
                native.move_locked([(second, target)], changed)
            self.assertTrue(first.exists())
            self.assertTrue(second.exists())
            self.assertFalse(target.exists())

    def test_active_late_and_hard_linked_locks(self) -> None:
        if sys.platform == "win32":
            self.skipTest("native locks require POSIX")
        import fcntl

        with tempfile.TemporaryDirectory(prefix="gitfanout-native-") as folder:
            root = Path(folder).resolve()
            lane = root / "lane"
            lane.mkdir()
            lock = lane / "worker.lock"
            lock.touch()
            alias = lane / "alias.lock"
            alias.hardlink_to(lock)
            destination = root / "archive"
            targets = [(lane, destination)]

            def locks() -> set[Path]:
                return {lane, lock, alias}

            with alias.open("rb") as stream:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaisesRegex(retire.RetirementError, "lock is active"):
                    native.move_locked(targets, locks)
            late = iter((locks(), locks() | {lane / "late.lock"}))
            with self.assertRaisesRegex(retire.RetirementError, "locks changed"):
                native.move_locked(targets, lambda: next(late))
            self.assertTrue(lane.exists())
            native.move_locked(targets, locks)
            self.assertTrue((destination / alias.name).samefile(destination / lock.name))
