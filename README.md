# GitFanout

GitFanout gives parallel contributors isolated Git worktrees and brings their
commits back to local `main`. It records exactly which commits to merge,
runs an optional project check, and retires only the checkouts and branches
you gave it permission to remove. It never pushes or dispatches CI.

## Quick start

Use Python 3.15 or newer and Git 2.48 or newer on every system that opens
these worktrees. GitFanout uses Git's relative worktree links so a Windows
checkout can also be read from WSL. The runtime uses the Python standard
library and the Git executable.

Install from a checkout with `python -m pip install .`. You can then run
`gitfanout` or `python -m gitfanout` from any directory. On Linux use `python3`.
In the repository you want to manage, commit these entries to the root
`.gitignore` before creating workers.

```gitignore
/.worktrees/
/out/fanout/
```

Start with a clean local `main` that has at least one commit.

```console
gitfanout worktree create parser docs --base HEAD --json
gitfanout worktree list --json
```

Each worker edits and commits in its own checkout. The JSON gives the
absolute paths and initial commit. To verify an assignment, substitute
those values in the following command.

```console
gitfanout worktree verify <absolute-worker-path> --base <commit> --exact --json
```

Once both workers have stopped, run the following from the primary checkout.
Use a project check appropriate for your repository. This example runs
Python's unit tests.

```console
gitfanout complete change-42 --worktree <parser-path> --worktree <docs-path> --check python -m unittest discover -s tests
gitfanout status change-42
```

Use an absolute path for each worker. Use `--host-worktree` for a checkout
whose owner will keep it and its branch. Without `--check`, completion
verifies the Git state only. `--check` consumes all remaining arguments
and runs the supplied program directly in the integration checkout. Only
run checks, hooks and merges in repositories you trust. Keep secrets out
of the command line and journal.

## Recovering a batch

| Command | Effect |
| --- | --- |
| `init NAME` | Freeze the workers, their ownership, the base, deferred checks and optional check command. |
| `integrate NAME` | Merge the recorded commits with merge commits. Leave conflicts for the integrator. |
| `finish NAME` | Integrate pending workers, validate, retain outputs and retire owned workers. |
| `complete NAME` | Run all three steps. |
| `status NAME` | Read the last saved journal, including while another process holds the batch lock. |

Resolve and commit conflicts on `main`. If validation fails, fix and commit
the problem there. Then resume with the same command arguments for the check.

```console
gitfanout finish change-42 --check python -m unittest discover -s tests
```

GitFanout never launches a check taken solely from a journal. An interrupted
retirement can reuse a successful check on the same clean commit. A new
commit requires new validation. A completed batch is read-only. Use a new
batch name for a new handoff.

For explicit integrator edits, `finish` accepts repeated `--path FILE` with
`--message TEXT`. Start with an empty index. The command prints the diff
or new file contents, stages only the named files and commits them. Other
changes block completion. `complete` accepts these options only without workers.

## What gets preserved

The integration checkout holds `out/fanout/NAME/state.json`. Each owned worker
must be a direct child of the primary checkout's `.worktrees/` directory.
GitFanout checks identity, ownership, cleanliness and ancestry before
non-forced removal. Ignored outputs move under the batch's `retained/`
directory. Keep that directory and the journal together during recovery.

Keep all writers stopped through retirement. The integration lock coordinates
GitFanout commands. It cannot stop another Git process, editor or build
from racing the final checks. A failed multi-worker operation can leave
earlier steps complete. Inspect `status` and `worktree list` before taking
manual action.

## Project integrations

Subclass [Manager](src/gitfanout/manager.py) to supply project-specific options,
repair and validation. Choose a unique `policy` string for the journal.
The [worktree](src/gitfanout/worktree.py) and [retirement](src/gitfanout/retire.py)
modules accept process-wide configuration at startup for checkout discovery,
external build directories and guest retention. Use one configuration per
process. [Native retention](src/gitfanout/native.py) takes nonblocking locks and
checks their identities again before moving guest outputs.

[FreeHold](https://github.com/symbiogenesis/FreeHold) and
[HoldFast](https://github.com/symbiogenesis/HoldFast) use pinned Python
source snapshots for offline bootstrap. To export a reviewed commit into an
existing tools directory, use the following commands from this checkout.

```console
python scripts/sync.py <tools-directory> --revision <full-commit-id>
python scripts/sync.py <tools-directory> --revision <full-commit-id> --check
```

The script works without an installation and accepts commits from before
the move to `src/gitfanout/`. In the consumer's tools directory, commit
`gitfanout/` and `gitfanout-pin.json` together. The offline
`gitfanout.pin.verify` checks file membership and hashes. Use `--check`
with a trusted local clone to compare the snapshot to the selected Git blobs.
Preserve [LICENSE](LICENSE) and [NOTICE](NOTICE) when redistributing.

## Development

The Python package lives in `src/gitfanout/`. From the repository root,
use [uv](https://docs.astral.sh/uv/) to install the editable package and the
development tools pinned in `uv.lock`. Run the checks against the package,
export script and tests.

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

To run the tests or `python -m gitfanout` without installing, set
`PYTHONPATH` to the absolute path of this checkout's `src/` directory.
Tests use temporary repositories and exercise real merges, failure recovery,
output retention and branch removal. Run on Windows and Linux to exercise
both locking implementations.

## License checks

[REUSE.toml](REUSE.toml) assigns copyright and the Apache license.
[licensing.toml](licensing.toml) defines the opening comment for each
source format, the reasons for exceptions and the expected digest of
[the license text](LICENSES/Apache-2.0.txt). Keep [LICENSE](LICENSE)
identical to that text.

From a Git checkout, the test suite runs the first command below. It
checks tracked files and verifies the pinned MarkGuard sources offline.
Use the second command for a full REUSE audit with the separate FSFE
`reuse` 6.3.0 executable on `PATH`. MarkGuard's locked `audit` dependency
group installs it with `charset-normalizer`.

```console
python -m tools.markguard check
python -m tools.markguard audit
```

After `uv build --no-sources`, run
`python -m tools.markguard verify-distribution <wheel> <sdist>` with
the paths under `dist/`. Both archives must preserve LICENSE and NOTICE
and omit the development tool.

[MarkGuard](tools/markguard/) is a development-only source snapshot
under the same Apache-2.0 terms. Its notice follows.

```text
MarkGuard
Copyright 2026 Edward Miller
Adapted from HoldFast and FreeHold.
```

To refresh from a reviewed MarkGuard checkout, run its `scripts/sync.py`
with the absolute path to this repository's `tools/` and
`--revision <full-commit-id>`. Run it again with `--check` to compare
against the Git blobs. Commit the snapshot and
[pin](tools/markguard-pin.json) together.

## License

GitFanout is licensed under [Apache 2.0](LICENSE). See [NOTICE](NOTICE)
for attribution.
