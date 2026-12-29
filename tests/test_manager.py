# SPDX-License-Identifier: Apache-2.0
"""Exercise the standalone entry point against real local Git metadata."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from typing import override
from unittest.mock import patch

from gitfanout import retire, worktree
from gitfanout.__main__ import main
from gitfanout.atomic import read_json, write_json
from gitfanout.manager import Batch, Manager, _exclusive


class CommandLine(unittest.TestCase):
    def test_worktree_help_skips_batch_imports(self) -> None:
        program = """
import runpy, sys
sys.path.insert(0, sys.argv[1])
for module in ('gitfanout.manager', 'gitfanout.retire', 'gitfanout.atomic'):
    sys.modules[module] = None
sys.argv = ['gitfanout', 'worktree', '--help']
runpy.run_module('gitfanout', run_name='__main__')
"""
        result = subprocess.run(  # noqa: S603 - this interpreter and checkout
            [sys.executable, "-ISB", "-c", program, Path(worktree.__file__).parents[1]],
            capture_output=True,
            check=True,
            timeout=60,
        )
        self.assertIn(b"gitfanout worktree", result.stdout)

    def test_reject_ambiguous_options_and_empty_check_before_git(self) -> None:
        with patch.object(worktree, "find_root") as discover, redirect_stderr(StringIO()):
            for args in (["init", "demo", "--work", "x"], ["finish", "demo", "--mes", "x"]):
                with self.subTest(args=args), self.assertRaises(SystemExit) as raised:
                    main(args)
                self.assertEqual(raised.exception.code, 2)
            self.assertEqual(main(["complete", "demo", "--check", ""]), 2)
            self.assertEqual(main(["complete", "demo", "--check", "a\0b"]), 2)
            discover.assert_not_called()


class Integration(unittest.TestCase):
    @override
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="gitfanout batch ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "GitFanout Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.commit(self.root, ".gitignore", "/.worktrees/\n/out/\n")
        self.lane = self.root / ".worktrees" / "one"
        self.batch = self.root / "out" / "fanout" / "demo" / "state.json"
        self.invoke("worktree", "create", "one", "--base", "HEAD", "--json")
        self.commit(self.lane, "worker", "from branch")

    def git(self, *args: str) -> str:
        return worktree._git(self.root, *args).decode().strip()

    @staticmethod
    def commit(root: Path, name: str, content: str) -> None:
        (root / name).write_text(content, encoding="utf-8")
        worktree._git(root, "add", "--", name)
        worktree._git(root, "commit", "-qm", f"write {name}")

    def invoke(self, *args: str, expected: int = 0) -> str:
        log = StringIO()
        with (
            redirect_stdout(log),
            redirect_stderr(log),
            patch.object(worktree, "find_root", return_value=self.root),
        ):
            code = main(list(args))
        self.assertEqual(code, expected, log.getvalue())
        return log.getvalue()

    def test_validation_failure_resume_and_read_only_status(self) -> None:
        check = [
            "--check",
            sys.executable,
            "-c",
            "from pathlib import Path; raise SystemExit(not Path('out/allow').exists())",
        ]
        self.invoke("complete", "demo", "--worktree", str(self.lane), *check, expected=1)
        self.assertTrue(self.lane.exists())
        self.assertEqual(read_json(self.batch)["status"], "integrated")
        self.assertIn("original --check", self.invoke("finish", "demo", expected=1))
        (self.root / "out" / "allow").touch()
        self.invoke("finish", "demo", *check)
        self.assertFalse(self.lane.exists())
        self.assertEqual(self.git("branch", "--list", "work/one"), "")
        state = read_json(self.batch)
        self.assertEqual(state["changed_paths"], ["worker"])
        self.assertEqual(state["validated_revision"], self.git("rev-parse", "HEAD"))
        original = self.batch.read_bytes()
        with _exclusive(self.root):
            self.assertIn("Journal:", self.invoke("status", "demo"))
            self.assertEqual(json.loads(self.invoke("status", "demo", "--json")), state)
            self.assertIn("another fanout", self.invoke("finish", "demo", expected=1))
        self.invoke("finish", "demo")
        self.assertEqual(original, self.batch.read_bytes())

    def test_conflict_resume_and_host_retention(self) -> None:
        self.commit(self.root, "worker", "from main")
        check = ["--check", sys.executable, "-c", "pass  # check argument"]
        with patch.dict(os.environ, LC_ALL="C"):
            error = self.invoke(
                "complete", "demo", "--host-worktree", str(self.lane), *check, expected=1
            )
        self.assertIn("work/one", error)
        self.assertIn("CONFLICT", error)
        self.assertIn("worker", error)
        self.assertIn("git status", error)
        self.assertIn("finish demo", error)
        self.assertIn("original --check", error)
        self.assertNotIn("check argument", error)
        self.assertIn("AA worker", self.git("status", "--short"))
        self.invoke("finish", "demo", *check, expected=1)
        self.commit(self.root, "worker", "resolved")
        self.invoke("finish", "demo", *check)
        self.assertTrue(self.lane.exists())
        self.assertEqual(self.git("rev-parse", "HEAD^2"), self.git("rev-parse", "work/one"))

    def test_integrate_conflict_preserves_the_requested_recovery_step(self) -> None:
        self.commit(self.root, "worker", "from main")
        self.invoke("init", "demo", "--worktree", str(self.lane))
        self.assertNotIn("Resume", self.invoke("complete", "demo", expected=1))
        error = self.invoke("integrate", "demo", expected=1)
        self.assertIn("integrate demo", error)
        self.assertNotIn("finish demo", error)
        self.assertEqual(self.git("rev-parse", "MERGE_HEAD"), self.git("rev-parse", "work/one"))

    def test_check_uses_integration_checkout_even_with_inherited_git_paths(self) -> None:
        script = (
            "import os, subprocess, sys\n"
            "from pathlib import Path\n"
            "top = subprocess.check_output([sys.argv[1], 'rev-parse', '--show-toplevel'])\n"
            "if Path(os.fsdecode(top).strip()).resolve() != Path.cwd(): raise SystemExit(1)\n"
            "if 'GIT_INDEX_FILE' in os.environ or os.getenv('PROJECT_FLAG') != 'ok': "
            "raise SystemExit(2)"
        )
        with patch.dict(
            os.environ,
            GIT_DIR=str(self.lane / ".git"),
            GIT_WORK_TREE=str(self.lane),
            GIT_INDEX_FILE=str(self.lane / "other-index"),
            PROJECT_FLAG="ok",
        ):
            self.invoke(
                "complete", "demo", "--check", sys.executable, "-c", script, worktree._executable()
            )
            self.assertEqual(os.environ["GIT_WORK_TREE"], str(self.lane))

    def test_changed_handoff_and_policy_mismatch(self) -> None:
        self.invoke("init", "demo", "--worktree", str(self.lane))
        self.commit(self.lane, "new", "new work")
        self.assertIn("handoff changed", self.invoke("finish", "demo", expected=1))
        state = read_json(self.batch)
        state["policy"] = "another-client"
        self.batch.write_text(json.dumps(state), encoding="utf-8")
        self.assertIn("different validation policy", self.invoke("finish", "demo", expected=1))
        self.assertTrue(self.lane.exists())

    def test_locked_worker_can_only_be_handed_off_for_retention(self) -> None:
        self.git("worktree", "lock", "--reason", "still reviewing", str(self.lane))
        base = self.git("rev-parse", "HEAD")
        error = self.invoke("complete", "demo", "--worktree", str(self.lane), expected=1)
        self.assertIn("still reviewing", error)
        self.assertFalse(self.batch.exists())
        self.assertEqual(self.git("rev-parse", "HEAD"), base)
        self.invoke("complete", "demo", "--host-worktree", str(self.lane))
        self.assertEqual(self.git("rev-parse", "HEAD^2"), self.git("rev-parse", "work/one"))
        self.assertTrue(worktree.registered(self.root)[1].locked)

    def test_reserved_paths_in_later_worker_block_new_and_resumed_batches(self) -> None:
        other = self.lane.with_name("two")
        self.invoke("worktree", "create", "two", "--base", "HEAD")
        workers = ["--worktree", str(self.lane), "--host-worktree", str(other)]
        self.invoke("init", "demo", *workers)
        base = self.git("rev-parse", "HEAD")
        incoming = other / "out" / "fanout" / "demo" / "state.json"
        incoming.parent.mkdir(parents=True)
        incoming.write_bytes(b"worker content")
        worktree._git(other, "add", "-f", "--", "out/fanout/demo/state.json")
        worktree._git(other, "commit", "-qm", "track ignored storage")
        error = self.invoke("complete", "new", *workers, expected=1)
        self.assertIn("out/fanout/demo/state.json", error)
        self.assertIn(str(other), error)
        self.assertFalse((self.batch.parents[1] / "new" / "state.json").exists())

        # Simulate a journal frozen before the preflight was introduced.
        state = json.loads(self.batch.read_bytes())
        state["lanes"][1]["head"] = "1" * len(base)
        write_json(self.batch, state)
        self.invoke("integrate", "demo", expected=1)
        self.assertEqual(self.git("rev-parse", "HEAD"), base)
        state["lanes"][1]["head"] = self.git("rev-parse", "work/two")
        write_json(self.batch, state)
        original = self.batch.read_bytes()
        self.assertIn("reserved", self.invoke("integrate", "demo", expected=1))
        self.assertEqual(self.batch.read_bytes(), original)
        self.assertEqual(self.git("rev-parse", "HEAD"), base)
        self.assertTrue(self.lane.is_dir())

    def test_old_storage_path_deleted_on_main_is_not_an_incoming_change(self) -> None:
        self.commit(self.root, "out", "formerly a tracked file")
        self.invoke("worktree", "create", "old", "topic", "--base", "HEAD")
        old = self.lane.with_name("old")
        topic = self.lane.with_name("topic")
        self.commit(topic, "unrelated", "new work")
        self.git("rm", "--", "out")
        self.git("commit", "-qm", "reserve out for GitFanout")
        self.invoke("complete", "demo", "--worktree", str(old), "--worktree", str(topic))
        self.assertTrue((self.root / "unrelated").exists())
        self.assertEqual(read_json(self.batch)["status"], "complete")

    def test_reserved_paths_include_case_variants_and_storage_ancestors(self) -> None:
        for name in (".WorkTrees/one/worker", "OUT/Fanout/entry", "out"):
            with self.subTest(name=name):
                target = self.lane / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"collision")
                worktree._git(self.lane, "add", "-f", "--", name)
                worktree._git(self.lane, "commit", "-qm", "collision")
                error = self.invoke("init", "demo", "--worktree", str(self.lane), expected=1)
                self.assertIn("reserved", error)
                self.assertFalse(self.batch.exists())
                worktree._git(self.lane, "rm", "--", name)
                worktree._git(self.lane, "commit", "-qm", "remove collision")
        allowed = self.lane / "out" / "fanout2" / "entry"
        allowed.parent.mkdir(parents=True)
        allowed.write_bytes(b"ordinary tracked path")
        worktree._git(self.lane, "add", "-f", "--", "out/fanout2/entry")
        worktree._git(self.lane, "commit", "-qm", "similar but distinct path")
        self.invoke("complete", "demo", "--worktree", str(self.lane))
        self.assertEqual(
            (self.root / "out" / "fanout2" / "entry").read_bytes(), b"ordinary tracked path"
        )

    def test_invalid_resume_arguments_leave_pending_merges_untouched(self) -> None:
        check = ["--check", sys.executable, "-c", "pass"]
        self.invoke("init", "demo", "--worktree", str(self.lane), *check)
        original = self.batch.read_bytes()
        base = self.git("rev-parse", "HEAD")
        self.assertIn("original --check", self.invoke("finish", "demo", expected=1))
        self.assertIn(
            "--path and --message",
            self.invoke("finish", "demo", "--path", "worker", *check, expected=1),
        )
        self.assertEqual(self.batch.read_bytes(), original)
        self.assertEqual(self.git("rev-parse", "HEAD"), base)
        self.assertTrue(self.lane.exists())

    def test_staging_scope_and_deletion(self) -> None:
        manager = Manager[Batch]()
        (self.root / "allowed").touch()
        (self.root / "other").touch()
        with (
            patch.object(manager, "repair", side_effect=lambda _root: self.git("add", "other")),
            self.assertRaisesRegex(ValueError, "unexpected staged"),
            redirect_stdout(StringIO()),
        ):
            manager._prepare(self.root, ["allowed"], "only allowed")
        self.assertEqual(self.git("log", "-1", "--format=%s"), "write .gitignore")
        self.git("commit", "-qm", "keep both")
        (self.root / "allowed").unlink()
        self.invoke("complete", "demo", "--path", "allowed", "--message", "delete only allowed")
        self.assertEqual(self.git("diff", "--name-only", "HEAD^", "HEAD"), "allowed")

    def test_staging_rejects_deleted_directories_and_git_metadata(self) -> None:
        directory = self.root / "nested"
        directory.mkdir()
        self.commit(self.root, "nested/tracked", "keep")
        (directory / "tracked").unlink()
        directory.rmdir()
        manager = Manager[Batch]()
        for name in ("nested", ".git/config", "../outside"):
            with (
                self.subTest(name=name),
                self.assertRaisesRegex(ValueError, "--path"),
                redirect_stdout(StringIO()),
            ):
                manager._prepare(self.root, [name], "no implicit paths")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")

    def test_staging_rechecks_files_after_repair(self) -> None:
        self.commit(self.root, "selected", "original")
        manager = Manager[Batch]()

        def replace_file(root: Path) -> None:
            selected = root / "selected"
            selected.unlink()
            selected.mkdir()
            (selected / "unexpected").touch()

        with (
            patch.object(manager, "repair", side_effect=replace_file),
            self.assertRaisesRegex(ValueError, "regular file"),
            redirect_stdout(StringIO()),
        ):
            manager._prepare(self.root, ["selected"], "only selected")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")
        self.assertEqual(self.git("log", "-1", "--format=%s"), "write selected")

    def test_interrupted_retirement_reuses_validation(self) -> None:
        check = [
            "--check",
            sys.executable,
            "-c",
            "from pathlib import Path; Path('out/once').touch(exist_ok=False)",
        ]
        with patch.object(retire, "retire", side_effect=OSError("interrupted")):
            self.invoke("complete", "demo", "--worktree", str(self.lane), *check, expected=1)
        self.assertEqual(read_json(self.batch)["status"], "retiring")
        self.invoke("finish", "demo", *check)
        self.assertFalse(self.lane.exists())

    def test_duplicate_journal_keys_fail_closed(self) -> None:
        self.invoke("init", "demo", "--worktree", str(self.lane))
        journal = self.batch.read_text(encoding="utf-8")
        self.batch.write_text('{"version": 1,' + journal[1:], encoding="utf-8")
        self.assertIn("duplicate JSON key", self.invoke("finish", "demo", expected=1))
        self.assertTrue(self.lane.exists())

    def test_detached_retirement_requires_an_explicit_null_branch(self) -> None:
        worktree._git(self.lane, "switch", "--detach")
        self.invoke("complete", "demo", "--host-worktree", str(self.lane))
        state = json.loads(self.invoke("status", "demo", "--json"))
        self.assertIsNone(state["retired"][str(self.lane)].pop("branch"))
        write_json(self.batch, state)
        self.assertIn("invalid retirement result", self.invoke("status", "demo", expected=1))

    def test_inconsistent_retirement_cannot_skip_a_worker(self) -> None:
        self.invoke("init", "demo", "--worktree", str(self.lane))
        original = read_json(self.batch)
        revision = self.git("rev-parse", "HEAD")
        for changes in (
            {"validated_revision": "a" * 40},
            {"status": "complete"},
            {"retired": {str(self.lane): False}},
            {"retired": {str(self.lane): {"status": "retained-host-managed"}}},
        ):
            with self.subTest(changes=changes):
                data = {
                    **original,
                    "status": "retiring",
                    "revision": revision,
                    "validated_revision": revision,
                    **changes,
                }
                write_json(self.batch, data)
                self.invoke("finish", "demo", expected=1)
                self.assertEqual(read_json(self.batch), data)
        self.assertEqual(self.git("rev-parse", "HEAD"), revision)
        self.assertTrue(self.lane.exists())

    def test_lock_and_ignore_rules_must_belong_to_the_checkout(self) -> None:
        lock = self.batch.parent.parent / ".lock"
        lock.parent.mkdir(parents=True)
        unrelated = lock.with_name("unrelated")
        unrelated.touch()
        lock.hardlink_to(unrelated)
        self.assertIn("unshared", self.invoke("init", "demo", expected=1))
        self.assertEqual(unrelated.read_bytes(), b"")
        lock.unlink()
        self.commit(self.root, ".gitignore", "/.worktrees/\n")
        (self.root / ".git" / "info" / "exclude").write_text("/out/\n", encoding="utf-8")
        self.assertIn(".gitignore", self.invoke("init", "demo", expected=1))
        self.assertFalse(self.batch.exists())

    def test_same_batch_name_in_another_repository_does_not_contend(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            other = Path(directory).resolve()
            worktree._git(other, "init", "-q", "-b", "main")
            (other / ".gitignore").write_text("/out/\n", encoding="utf-8")
            with _exclusive(other, "demo"):
                self.invoke("init", "demo")
                self.assertEqual(read_json(self.batch)["root"], str(self.root))
                self.assertFalse((other / "out" / "fanout" / "demo").exists())
                with _exclusive(self.root, "demo"):
                    self.assertIn("another fanout", self.invoke("init", "other", expected=1))

    def test_worker_operation_blocks_initialization_and_resume(self) -> None:
        marker = Path(worktree._git(self.lane, "rev-parse", "--absolute-git-dir").decode().strip())
        operation = marker / "BISECT_LOG"
        operation.touch()
        args = ["init", "demo", "--worktree", str(self.lane)]
        self.assertIn("BISECT_LOG", self.invoke(*args, expected=1))
        self.assertFalse(self.batch.exists())
        operation.unlink()
        self.invoke(*args)
        operation.touch()
        self.assertIn("BISECT_LOG", self.invoke("integrate", "demo", expected=1))
        self.assertEqual(read_json(self.batch)["status"], "initialized")

    def test_unfinished_bisect_blocks_initialization(self) -> None:
        (self.root / ".git" / "BISECT_LOG").touch()
        self.assertIn("BISECT_LOG", self.invoke("init", "demo", expected=1))
        self.assertFalse(self.batch.exists())

    def test_dirty_validation_blocks_retirement(self) -> None:
        self.invoke(
            "complete",
            "demo",
            "--worktree",
            str(self.lane),
            "--check",
            sys.executable,
            "-c",
            "from pathlib import Path; Path('write').touch()",
            expected=1,
        )
        self.assertTrue(self.lane.exists())
        self.assertNotIn("validated_revision", read_json(self.batch))
