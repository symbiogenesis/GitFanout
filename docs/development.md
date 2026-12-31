# Working on GitFanout

Use this workflow for every change, even when working alone. Start from a
Git clone of GitFanout. Run commands from the root of the indicated checkout
with [uv](https://docs.astral.sh/uv/).
It loads GitFanout from that checkout's `src/` and the development tools
from `uv.lock`. You need Python 3.15+ and Git 2.53+.

## Create a worktree

Reserve local `main` for integration. From the original checkout on `main`,
create a worktree for each writer or builder. This example creates one for
a parser change. To create several at the same commit, give `create` more
names before `--base`.

```sh
uv run --locked python -m gitfanout worktree list --json
uv run --locked python -m gitfanout worktree create parser --base HEAD --json
```

Give each contributor their absolute `path` and `base` commit from the JSON,
the files they own, and the checks to run. For an existing assignment,
[verify the worktree](workflow.md#verify-an-assignment) with
`uv run --locked python -m gitfanout worktree verify`.

## Hand off changes

From each worktree, run focused checks and review `git status --short` and
`git diff -- PATH`. Stage files by path and commit each logical change
separately. Report the clean commit ID, check results, and any risks.
Stop using the worktree before integration.

## Integrate on main

One integrator runs the following from the original checkout on clean
`main`. Use a fresh batch name and pass each absolute path with `--worktree`
to remove the worktree and branch or `--host-worktree` to keep them.
In PowerShell, join the lines of the first command and remove the trailing
`\` characters.

```sh
uv run --locked python -m gitfanout complete change-42 \
  --worktree "$PWD/.worktrees/parser" \
  --check uv run --locked --isolated \
    python -B -W error -m unittest discover -s tests
uv run --locked python -m gitfanout status change-42 --json
uv run --locked python -m gitfanout worktree list --json
```

The check starts a fresh interpreter on the merged code. Run the remaining
[development checks](#development-checks) on that revision. If completion stops,
follow [batch recovery](workflow.md#recover-a-batch) and repeat the exact `--check`
arguments with `finish`. Coordinate with other integrators before editing
`main` or resuming a batch. Leave their worktrees and branches in place.
Report the integrated commit and any deferred checks. Leave pushes and
hosted CI to the user.

## Development checks

From the repository root, install the editable package and locked tools,
then check the package, export script, and tests.

```console
uv sync --locked
uv run --locked ruff format --check
uv run --locked ruff check
uv run --locked ty check --python-platform win32
uv run --locked ty check --python-platform linux
uv run --locked python -B -W error -m unittest discover -s tests -v
```

The project enables every ty rule as an error, with strict equality and
generic narrowing. Check each platform separately so ty evaluates both
implementations of file locking. Ruff checks type annotations, Python 3.15
idioms, error handling and subprocess usage. Run `uv run --locked ruff format`
to apply formatting.

To run `python -m gitfanout` without installing, set `PYTHONPATH` to the
absolute path of this checkout's `src/` directory. The tests require the
locked development dependencies. They use temporary repositories and
exercise real merges, failure recovery, output retention and branch removal.
Run on Windows and Linux to exercise both locking implementations.
For changes to the HoldFast rules, [regenerate and qualify the journal
data](holdfast.md#regenerate-the-journal-data).

## License checks

`REUSE.toml` assigns copyright and the Apache license. `licensing.toml`
defines the opening comment for each source format, the reasons for
exceptions, and the expected digest of `LICENSES/Apache-2.0.txt`.
Keep [LICENSE](../LICENSE) identical to that text.

[MarkGuard](https://github.com/symbiogenesis/MarkGuard) is a development
dependency pinned to a full Git commit in [pyproject.toml](../pyproject.toml)
and `uv.lock`. `uv sync --locked` fetches that commit from GitHub.
To update it, change the commit in the `dev` group, run `uv lock`, review
both files and rerun the checks.

The test suite runs the first check below in a Git checkout. For the optional
audit, put FSFE `reuse` 6.3.0 with `charset-normalizer` on `PATH`.

```console
uv run --locked markguard check
uv run --locked markguard audit
```

After `uv build --no-sources`, run
`uv run --locked markguard verify-distribution <wheel> <sdist>` with
the paths under `dist/`. Both archives must preserve LICENSE and NOTICE
and omit the development tool.
