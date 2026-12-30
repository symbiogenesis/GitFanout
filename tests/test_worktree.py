# SPDX-License-Identifier: Apache-2.0
"""Real Git regressions for standalone provisioning, placement and handoff identity."""

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path, PureWindowsPath
from typing import override
from unittest.mock import patch

from gitfanout import worktree


class WorktreeValidationTests(unittest.TestCase):
    def test_old_project_git_is_rejected_before_checkout_access(self) -> None:
        self.addCleanup(worktree.configure)
        worktree.configure(git_executable=lambda: "project-git")
        executable = str(Path.cwd() / "project-git")
        error = io.StringIO()
        with (
            patch.object(shutil, "which", return_value=executable),
            patch.object(subprocess, "run") as run,
            redirect_stderr(error),
        ):
            run.return_value.stdout = b"git version 2.52.1\n"
            args = ["create", "one", "--base", "HEAD", "--repo", str(Path.cwd())]
            self.assertEqual(worktree.main(args), 1)
            self.assertIn("Git 2.53", error.getvalue())
            self.assertIn("2.52.1", error.getvalue())
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0], [executable, "--version"])

    def test_git_must_not_resolve_relative_to_the_current_checkout(self) -> None:
        with (
            patch.object(shutil, "which", return_value="./git.exe"),
            self.assertRaisesRegex(worktree.WorktreeError, "absolute PATH entry"),
        ):
            worktree._executable()

    def test_operation_markers_are_checked_even_when_metadata_is_unreadable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            admin = Path(directory)
            self.assertIsNone(worktree._operation_in_progress(admin))
            (admin / "BISECT_LOG").touch()
            self.assertEqual(worktree._operation_in_progress(admin), "BISECT_LOG")
            with patch.object(Path, "lstat", side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    worktree._operation_in_progress(admin)
                with self.assertRaises(PermissionError):
                    worktree._require_unused(admin / "new")

    def test_only_full_commit_ids_are_accepted(self) -> None:
        for length in (40, 64):
            self.assertTrue(worktree.is_commit_id("a" * length))
        for value in (None, "A" * 40, "1" * 39, "2" * 41, "a" * 64 + "\n", "HEAD"):
            self.assertFalse(worktree.is_commit_id(value))
        with (
            patch.object(worktree, "_git", return_value=b"bad-id\n"),
            self.assertRaisesRegex(worktree.WorktreeError, "invalid commit ID"),
        ):
            worktree._commit(Path.cwd(), "HEAD")

    def test_ambiguous_worktree_records_are_rejected(self) -> None:
        with (
            patch.object(worktree, "_git", return_value=b"worktree a\0worktree b\0\0"),
            self.assertRaisesRegex(worktree.WorktreeError, "duplicate worktree field"),
        ):
            worktree.registered(Path.cwd())


class WorktreeTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.executable = worktree._executable()
        directory = tempfile.TemporaryDirectory(prefix="gitfanout test ")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.git("init", "-q", "-b", "main")
        (self.root / ".gitignore").write_text("/.worktrees/\n", encoding="utf-8")
        self.git("add", "--", ".gitignore")
        self.git("commit", "-qm", "base")
        self.base = self.git("rev-parse", "HEAD")

    def git(self, *args: str, repo: Path | None = None) -> str:
        # Use ordinary Git to check the fixture independently of GitFanout's environment.
        result = subprocess.run(  # noqa: S603 - resolved Git binary with test-controlled arguments
            [
                self.executable,
                "-C",
                str(repo if repo is not None else self.root),
                "-c",
                "user.name=GitFanout test",
                "-c",
                "user.email=gitfanout@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            capture_output=True,
            check=True,
            timeout=60,
        )
        return result.stdout.decode().strip()

    def test_packed_branch_hook_stops_before_creating_a_lane(self) -> None:
        self.addCleanup(worktree.configure)
        names: list[tuple[bytes, bool]] = []

        def insert(data: bytearray, width: int, used: int, existing: bool) -> int:
            self.assertEqual(len(data), used + 11 * width)
            names.append((bytes(data[-width:]), existing))
            return used + 10 if existing else 2

        worktree.configure(insert_branch=insert)
        with self.assertRaisesRegex(worktree.WorktreeError, "branch namespace conflict"):
            worktree.create(self.root, "one", self.base)
        self.assertIn((b"main", True), names)
        self.assertEqual(names[-1], (b"work/one", False))
        self.assertFalse((self.root / ".worktrees").exists())

    def test_create_many_and_discover_from_linked_directory(self) -> None:
        output = io.StringIO()
        with chdir(self.root), redirect_stdout(output):
            self.assertEqual(worktree.main(["create", "one", "two", "--base", "HEAD", "--json"]), 0)
        first, second = json.loads(output.getvalue())
        self.assertEqual([first["lane"], second["lane"]], ["one", "two"])
        path = self.root / ".worktrees" / "one"
        self.assertEqual(first["lane_root"], str(path))
        forward = (path / ".git").read_text(encoding="utf-8").removeprefix("gitdir: ").strip()
        admin = (path / forward).resolve()
        backward = (admin / "gitdir").read_text(encoding="utf-8").strip()
        for value in (forward, backward):
            self.assertFalse(Path(value).is_absolute() or PureWindowsPath(value).is_absolute())
        self.assertEqual((admin / backward).resolve(), path / ".git")
        self.assertEqual(worktree.verify(self.root, path, self.base, exact=True), first)
        self.git("commit", "--allow-empty", "-qm", "next", repo=path)
        head = self.git("rev-parse", "HEAD", repo=path)
        nested = path / "subdirectory"
        nested.mkdir()
        output = io.StringIO()
        with chdir(nested), redirect_stdout(output):
            self.assertEqual(worktree.main(["create", "third", "--base", "HEAD", "--json"]), 0)
        created = json.loads(output.getvalue())
        self.assertEqual(created["base"], head)
        self.assertEqual(created["path"], str(path.parent / "third"))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_dry_run_previews_one_or_many_without_creating_branches_or_paths(self) -> None:
        options = ["--repo", str(self.root), "--base", "HEAD", "--json"]
        single = io.StringIO()
        with redirect_stdout(single):
            args = ["create", "one", "--branch", "review/one", "--dry-run", *options]
            self.assertEqual(worktree.main(args), 0)
        self.assertEqual(
            json.loads(single.getvalue()),
            {
                "dry_run": True,
                "path": str(self.root / ".worktrees" / "one"),
                "branch": "review/one",
                "base": self.base,
            },
        )
        multiple = io.StringIO()
        args = ["create", "one", "two", *options]
        with redirect_stdout(multiple):
            self.assertEqual(worktree.main([*args, "--dry-run"]), 0)
        self.assertFalse((self.root / ".worktrees").exists())
        self.assertEqual(self.git("branch", "--format=%(refname)"), "refs/heads/main")
        self.assertEqual(len(worktree.registered(self.root)), 1)
        actual = io.StringIO()
        with redirect_stdout(actual):
            self.assertEqual(worktree.main(args), 0)
        self.assertEqual(
            json.loads(multiple.getvalue()),
            [
                {"dry_run": True, **{key: row[key] for key in ("path", "branch", "base")}}
                for row in json.loads(actual.getvalue())
            ],
        )

    def test_dry_run_refuses_a_bad_base_or_later_branch_without_partial_output(self) -> None:
        self.git("branch", "work/two")
        for args in (["one", "--base", "missing"], ["one", "two", "--base", "HEAD"]):
            output = io.StringIO()
            with self.subTest(args=args), redirect_stdout(output), redirect_stderr(io.StringIO()):
                command = ["create", *args, "--dry-run", "--json", "--repo", str(self.root)]
                self.assertEqual(worktree.main(command), 1)
                self.assertEqual(output.getvalue(), "")
        self.assertFalse((self.root / ".worktrees").exists())
        self.assertEqual(self.git("branch", "--list", "work/one"), "")

    def test_preflight_batches_index_and_ignore_checks_for_generated_branches(self) -> None:
        specs = [("one", None), ("two", None), ("three", None)]
        with patch.object(worktree, "_git", wraps=worktree._git) as git:
            worktree._plan_lanes(self.root, specs, self.base)
        commands = [call.args[1] for call in git.call_args_list]
        self.assertNotIn("check-ref-format", commands)
        self.assertEqual(commands.count("check-ignore"), 2)  # root and all destinations
        self.assertEqual(sum("ls-files" in call.args for call in git.call_args_list), 1)
        with self.assertRaises(worktree.WorktreeError):
            worktree.create(self.root, "one", self.base, branch="work/invalid..name")

    def test_batched_ignore_matches_stay_with_their_paths(self) -> None:
        (self.root / ".gitignore").write_text("/one/\n/two/\n!/two/\n", encoding="utf-8")
        ignored = worktree._ignored_directories(self.root, ["one", "two", "three"])
        self.assertEqual(ignored, {"one"})

    def test_batch_rechecks_primary_once_and_each_worker_after_checkout(self) -> None:
        self.git("config", "worktree.guessRemote", "true")
        self.git("config", "branch.autoSetupMerge", "always")
        self.git("update-ref", "refs/remotes/origin/one", self.base)
        with patch.object(worktree, "_git", wraps=worktree._git) as git:
            workers = worktree.create_many(self.root, ["one", "two", "three"], self.base)
        calls = [call.args for call in git.call_args_list]
        checks = calls[
            max(i for i, call in enumerate(calls) if call[1:3] == ("worktree", "add")) + 1 :
        ]
        self.assertEqual(sum("ls-files" in call for call in checks), 1)
        self.assertEqual(sum("check-ignore" in call for call in checks), 1)
        self.assertEqual(sum(call[:2] == (self.root, "rev-parse") for call in checks), 1)
        self.assertEqual(sum("symbolic-ref" in call for call in checks), len(workers))
        self.assertEqual(self.git("refs", "list", "--format=%(upstream)", "refs/heads/work/"), "")

    def test_sha256_reftable_worktree_uses_full_commit_and_local_ref(self) -> None:
        repo = self.root / "reftable"
        self.git(
            "init", "-q", "--object-format=sha256", "--ref-format=reftable", "-b", "main", str(repo)
        )
        (repo / ".gitignore").write_text("/.worktrees/\n", encoding="utf-8")
        self.git("add", ".gitignore", repo=repo)
        self.git("commit", "-qm", "base", repo=repo)
        worker = worktree.create(repo, "sha", "HEAD")
        self.assertEqual(len(worker["base"]), 64)
        self.assertEqual(worker["branch"], "work/sha")
        self.assertEqual(worktree.verify(repo, Path(worker["path"]), worker["base"]), worker)
        with self.assertRaisesRegex(worktree.WorktreeError, "already exists"):
            worktree.create(repo, "other", "HEAD", branch="work/sha")

    def test_batch_preflights_branch_prefix_and_case_collisions(self) -> None:
        self.git("branch", "work/two/feature")
        self.git("branch", "work/Capital")
        for lane, reason in (("two", "namespace conflict"), ("capital", "already exists")):
            with self.subTest(lane=lane), self.assertRaisesRegex(worktree.WorktreeError, reason):
                worktree.create_many(self.root, ["one", lane], self.base)
        self.assertFalse((self.root / ".worktrees").exists())
        self.assertEqual(self.git("branch", "--list", "work/one"), "")

    def test_unborn_worktree_branch_reserves_its_namespace_before_batch_creation(self) -> None:
        other = self.root / "orphan"
        self.git("worktree", "add", "--orphan", "-b", "work/two", str(other))
        with self.assertRaisesRegex(worktree.WorktreeError, "already exists"):
            worktree.create_many(self.root, ["one", "two"], self.base)
        for branch, reason in (
            ("WORK/Two", "already exists"),
            ("work/two/child", "namespace conflict"),
            ("WORK", "namespace conflict"),
        ):
            with (
                self.subTest(branch=branch),
                self.assertRaisesRegex(worktree.WorktreeError, reason),
            ):
                worktree.create(self.root, "one", self.base, branch=branch)
        self.assertFalse((self.root / ".worktrees").exists())
        self.assertEqual(self.git("symbolic-ref", "HEAD", repo=other), "refs/heads/work/two")
        self.assertEqual(
            self.git("for-each-ref", "--format=%(refname)", "refs/heads/"), "refs/heads/main"
        )

    def test_list_preserves_optional_lock_and_prune_reasons(self) -> None:
        child = self.root / "linked"
        self.git("worktree", "add", "--detach", str(child), self.base)
        self.git("worktree", "lock", str(child))
        locked = worktree.registered(self.root)[1]
        self.assertTrue(locked.locked)
        self.assertIsNone(locked.lock_reason)
        self.assertIsNone(locked.prunable_reason)
        self.git("worktree", "unlock", str(child))
        reason = "review pending\nkeep this checkout"
        self.git("worktree", "lock", "--reason", reason, str(child))
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(worktree.main(["list", "--repo", str(self.root), "--json"]), 0)
        record = json.loads(output.getvalue())["worktrees"][1]
        self.assertTrue(record["locked"])
        self.assertEqual(record["lock_reason"], reason)
        listing = io.StringIO()
        with redirect_stdout(listing):
            self.assertEqual(worktree.main(["list", "--repo", str(self.root)]), 0)
        row = listing.getvalue().splitlines()[-1]
        self.assertIn(str(child), row)
        self.assertIn("(detached)", row)
        self.assertIn(repr(reason), row)
        self.git("worktree", "unlock", str(child))
        child.rename(self.root / "moved")
        missing = worktree.registered(self.root)[1]
        self.assertFalse(missing.locked)
        self.assertIsNone(missing.lock_reason)
        self.assertTrue(missing.prunable)
        self.assertTrue(missing.prunable_reason)

    def test_ambiguous_inputs_cannot_create_checkouts(self) -> None:
        with self.assertRaisesRegex(worktree.WorktreeError, "sequence of lane names"):
            worktree.create_many(self.root, "one", self.base)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as refused:
            worktree.main(["create", "one", "--bas", "HEAD", "--repo", str(self.root)])
        self.assertEqual(refused.exception.code, 2)
        self.assertFalse((self.root / ".worktrees").exists())

    def test_existing_empty_directory_blocks_the_whole_batch(self) -> None:
        existing = self.root / ".worktrees" / "two"
        existing.mkdir(parents=True)
        with self.assertRaisesRegex(worktree.WorktreeError, "already exists"):
            worktree.create_many(self.root, ["one", "two"], self.base)
        self.assertEqual(list(existing.iterdir()), [])
        self.assertFalse((existing.parent / "one").exists())
        self.assertEqual(self.git("branch", "--list", "work/*"), "")

    def test_reserved_names_and_unsafe_revisions(self) -> None:
        for name in ("con", "aux", "lpt1", "../escape", "-opt", "CAPS", "a" * 81):
            self.assertFalse(worktree.portable_name(name))
        for branch in ("work/NUL.txt", "work/COM¹", "work/conout$/a"):
            with (
                self.subTest(branch=branch),
                self.assertRaisesRegex(
                    worktree.WorktreeError,
                    "Windows-reserved",
                ),
            ):
                worktree.create(self.root, "valid", "HEAD", branch=branch)
        with self.assertRaisesRegex(worktree.WorktreeError, "--base"):
            worktree.create(self.root, "valid", "--all")
        self.assertFalse((self.root / ".worktrees").exists())

    def test_ignore_must_be_local_and_cannot_hide_tracked_files(self) -> None:
        rules = self.root / ".gitignore"
        rules.write_text("", encoding="utf-8")
        (self.root / ".git" / "info" / "exclude").write_text("/.worktrees/\n", encoding="utf-8")
        with self.assertRaisesRegex(worktree.WorktreeError, ".gitignore"):
            worktree.create(self.root, "blocked", self.base)
        rules.write_text("/.worktrees/\n", encoding="utf-8")
        blob = self.git("rev-parse", "HEAD:.gitignore")
        self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},.worktrees/blocked/file")
        with self.assertRaisesRegex(worktree.WorktreeError, "tracks entries"):
            worktree.create_many(self.root, ["first", "blocked"], self.base)
        self.assertFalse((self.root / ".worktrees").exists())

    def test_tag_ambiguity_and_stale_handoff(self) -> None:
        worktree.create(self.root, "one", self.base)
        path = self.root / ".worktrees" / "one"
        self.git("tag", "work/one")
        records = worktree.registered(self.root)
        worktree.verify(self.root, path, self.base, branch="work/one", records=records)
        self.git("commit", "--allow-empty", "-qm", "next", repo=path)
        with self.assertRaisesRegex(worktree.WorktreeError, "changed during verification"):
            worktree.verify(self.root, path, self.base, records=records)
        with self.assertRaisesRegex(worktree.WorktreeError, "expected exact base"):
            worktree.verify(self.root, path, self.base, exact=True)
        self.assertFalse(worktree.verify(self.root, path, self.base)["exact_base"])

    def test_ancestor_cannot_be_faked_by_local_replacements(self) -> None:
        worktree.create(self.root, "one", self.base)
        path = self.root / ".worktrees" / "one"
        self.git("commit", "--allow-empty", "-qm", "main")
        later = self.git("rev-parse", "HEAD")
        self.git("commit", "--allow-empty", "-qm", "worker", repo=path)
        worker = self.git("rev-parse", "HEAD", repo=path)
        self.git("replace", "--graft", worker, later)
        self.git("merge-base", "--is-ancestor", later, worker)
        with self.assertRaisesRegex(worktree.WorktreeError, "merge-base"):
            worktree.verify(self.root, path, later)

    def test_detached_checkout_remains_valid_and_inherited_git_paths_are_ignored(self) -> None:
        child = self.root / "host checkout"
        (self.root / ".gitignore").write_text("/host checkout/\n", encoding="utf-8")
        self.git("worktree", "add", "--detach", str(child), self.base)
        with patch.dict(
            os.environ,
            GIT_DIR=str(self.root / ".git"),
            GIT_WORK_TREE=str(self.root),
            GIT_GLOB_PATHSPECS="1",
        ):
            result = worktree.verify(self.root, child, self.base, exact=True)
        self.assertIsNone(result["branch"])
        with self.assertRaisesRegex(worktree.WorktreeError, "expected branch"):
            worktree.verify(self.root, child, self.base, branch="main")

    def test_project_hooks_and_explicit_repository(self) -> None:
        self.addCleanup(worktree.configure)
        worktree.configure(
            find_root=lambda: self.root,
            lane_fields=lambda path: (path.name, f"/guest/{path.name}"),
            git_env=lambda _root: {},
            git_executable=lambda: "git",
        )
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(worktree.main(["create", "one", "--base", "HEAD", "--json"]), 0)
        self.assertEqual(json.loads(output.getvalue())["lane_root"], "/guest/one")
        with patch.object(worktree, "find_root") as discover, redirect_stdout(io.StringIO()):
            self.assertEqual(worktree.main(["list", "--repo", str(self.root)]), 0)
            discover.assert_not_called()
