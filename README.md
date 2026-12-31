# GitFanout

GitFanout lets developers and coding agents work on the same repository
in parallel. Each task gets its own branch and checkout (a *worktree*).

When the work is ready, one command merges the commits into local `main`,
runs an optional check, and removes the worktrees you choose. If a step
fails, you can resume where it stopped. GitFanout never pushes or starts CI.

To work on GitFanout itself, follow the [contributor guide](docs/development.md).

## Set up your project

You need **Python 3.15+** and **Git 2.53+**. From a GitFanout checkout,
run `python -m pip install .` (use `python3` on Linux).

In the project you want to manage, commit these entries to the root
`.gitignore`. They keep worktrees and saved merge progress out of Git.

```gitignore
/.worktrees/
/out/fanout/
```

## Work in parallel

Start at the project root on a clean `main` branch with at least one commit.
Create a worktree for each task.

```sh
gitfanout worktree create parser docs --base HEAD --json
```

| Task | Worktree | Branch |
| --- | --- | --- |
| Change the parser | `.worktrees/parser` | `work/parser` |
| Update the docs | `.worktrees/docs` | `work/docs` |

Share the `path` and starting commit (`base`) from each JSON entry with
the assigned contributor. Contributors edit, test, and commit in their
own worktrees, leaving `main` free for merging.

## Merge and clean up

Once everyone has stopped work and all three checkouts are clean, run
`complete` from the original project root on `main`. Choose a fresh name
for this batch of changes (`change-42` here).

- Use `--worktree` to **remove the worktree and its branch** after validation.
- Use `--host-worktree` to **keep both** after merging.

Use absolute paths and put `--check` last. Replace the example test command
with your own or omit `--check` to verify Git state only. In PowerShell,
run the command on one line without the trailing backslashes.

```sh
gitfanout complete change-42 \
  --worktree "$PWD/.worktrees/parser" \
  --worktree "$PWD/.worktrees/docs" \
  --check python -m unittest discover -s tests
```

GitFanout records the exact commits, merges them, and runs the check on
`main`. It saves ignored files from removed worktrees under
`out/fanout/change-42/retained/`.

**If a merge or check fails**, earlier merges stay on `main`. Run
`gitfanout status change-42`, commit any fixes on `main`, then
[resume with `finish`](docs/workflow.md#recover-a-batch) using the same check.

## Guides

- [Preview worktrees, verify assignments, and recover a batch](docs/workflow.md)
- [Pin GitFanout or customize it for another project](docs/integrations.md)
- [How GitFanout compares with other worktree tools](docs/worktree-tools.md)
- [How HoldFast checks the merge journal](docs/holdfast.md)

## License

[Apache 2.0](LICENSE). See [NOTICE](NOTICE) for attribution.
