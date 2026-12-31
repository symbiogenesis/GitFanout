# Worktrees and batch recovery

Start with the [two-worktree example](../README.md#work-in-parallel).
Run these commands from the root of the original checkout. GitFanout uses
only Git and the Python standard library. You can also invoke `gitfanout`
as `python -m gitfanout` (`python3` on Linux).

## Preview and create worktrees

GitFanout uses relative worktree links so Windows and WSL can share a
checkout. If you use both, check `git --version` in each environment.
GitFanout checks each Git executable before its first repository operation
and rejects versions it cannot identify or versions older than 2.53.

Choose a short name for each worktree. Worktree and batch names take 1–80
lowercase letters or digits, with hyphens allowed inside the name. Avoid
reserved Windows names such as `con`.

```sh
gitfanout worktree create parser docs --base HEAD --dry-run --json
gitfanout worktree create parser docs --base HEAD --json
```

The preview reports each path, branch, base commit, and `dry_run: true`.
It creates nothing, runs no checkout hooks, and reserves no names. Creation
repeats the checks, including checks for branches assigned to worktrees
without commits. If `HEAD` might move, pass the full commit ID from the
preview to `--base`. To choose a different branch, create one worktree at
a time with `--branch`.

## Verify an assignment

`worktree list` shows one row per checkout. Add `--json` for full commit
IDs, worktree metadata, and Git's lock and pruning reasons. Check `locked`
and `prunable` even when `lock_reason` or `prunable_reason` is null.

```sh
gitfanout worktree list --json
gitfanout worktree verify "$PWD/.worktrees/parser" --base HEAD --exact --json
```

This example assumes `main` still points to the starting commit. For an
existing assignment, use the absolute `path` and full `base` commit from
`worktree create`. Add `--branch work/parser` to check the branch name.
Use `--exact` before work starts. Omit it once the worktree has new commits
so GitFanout can verify that they descend from the base.

## Choose what to merge and keep

A **batch** records a group of worktrees, the exact commits to merge, and
the check to run. Use a fresh name for each batch. Finish committing in
every checkout before starting. Keep editors, builds, and other Git
processes from writing until cleanup finishes. The integration lock only
coordinates GitFanout commands.

Give each worktree's absolute path once. You can mix the two options.

| Option | After validation |
| --- | --- |
| `--worktree PATH` | Save ignored files, then remove the worktree and its merged branch. The worktree must be unlocked and directly under the original checkout's `.worktrees/`. |
| `--host-worktree PATH` | Keep the worktree, its files, and its branch. A locked worktree can participate this way. |

Only run checks, hooks, and merges in repositories you trust. Put `--check`
last. Everything after it belongs to the check command. GitFanout runs the
program directly in the integration checkout and clears inherited settings
such as `GIT_DIR`, `GIT_WORK_TREE`, and `GIT_INDEX_FILE`. Keep secrets out
of the command because GitFanout saves it in the journal. Without `--check`,
GitFanout verifies Git state only.

## Run a batch in stages

Use [`complete`](../README.md#merge-and-clean-up) for the whole operation.
To pause between steps, run these commands separately. Replace `NAME` with
the same batch name throughout.

| Command | What it does |
| --- | --- |
| `gitfanout init NAME` | Record the worktrees, cleanup choices, base, and optional check. Pass the same worktree and check arguments as for `complete`. Use `--defer` to record a postponed check. |
| `gitfanout integrate NAME` | Merge the recorded commits into `main` with merge commits. Stop on conflict. |
| `gitfanout finish NAME` | Merge any remaining commits, validate the result, save ignored files, and remove the selected worktrees and branches. Repeat the original `--check` arguments. |

## Recover a batch

If a command stops, earlier steps may have succeeded. Inspect the saved
progress and the current checkouts before making changes.

```sh
gitfanout status change-42
gitfanout worktree list
git status
```

`status` reads the last saved journal even during integration. Add `--json`
to print just the journal object.

- **Merge conflict.** GitFanout shows which worktree failed and Git's
  diagnostics. Resolve conflicts on `main`. On Git 2.56+, use
  `git add --resolved -- FILE` to check for conflict markers and stage
  only unmerged files. On Git 2.53–2.55, check for markers yourself and
  run `git add -- FILE`. Review `git diff --cached` and commit the resolution.
  To resume only the merges, run `gitfanout integrate change-42`.
- **Failed check.** Fix the problem on `main` and commit the changes.
  A new commit requires a new check.
- **Interrupted cleanup.** Leave the journal and saved files in place.
  GitFanout can reuse a successful check on the same clean commit.

Resume the saved batch with `finish`. Repeat the exact original `--check`
command and arguments. GitFanout never runs a command from the journal alone.
If you started without a check, omit `--check` here too.

```sh
gitfanout finish change-42 --check python -m unittest discover -s tests
gitfanout status change-42 --json
gitfanout worktree list
```

Look for `"status": "complete"` and confirm that the worktrees you chose
to keep are still listed. Completed batches are read-only.

### Commit selected fixes with finish

For explicit edits on `main`, `finish` accepts repeated `--path FILE`
options and one `--message TEXT`. Start with an empty staging area.
GitFanout prints the diff or new file contents, stages only the named files,
and commits them. Other changes block completion. `complete` accepts these
options only when you supply no worktrees.

## Find saved files

The original checkout holds the journal in `out/fanout/NAME/state.json`.
GitFanout checks worktree identity, ownership, cleanliness, and commit
ancestry before removal. It moves ignored files to `out/fanout/NAME/retained/`.
Keep that directory and the journal together during recovery.

Before saving a batch and again before merging, GitFanout checks incoming
commits for tracked files under `.worktrees/` or `out/fanout/`, including
case variants and files replacing those directories or `out` itself.
Back up other valuable ignored files on `main`. Git can overwrite them
during a merge. See [why GitFanout checks incoming paths](worktree-tools.md#why-check-incoming-paths-separately).
