# Project integrations

## Pin GitFanout with uv

[CheriAsm](https://github.com/symbiogenesis/CheriAsm) and
[MarkGuard](https://github.com/symbiogenesis/MarkGuard) use a
`fanout` development group with a full Git commit in `pyproject.toml` and
`uv.lock`. Run this command from either checkout.

```sh
uv run --locked --isolated --python 3.15 --only-group fanout \
  gitfanout worktree list --json
```

This installs just the locked tool group and leaves the project's environment,
runtime dependencies and Python minimum unchanged. Prime uv's cache once per
platform and pin, then add `--offline` after `uv run`. For an unpublished
revision, follow the consumer's instructions for a command-scoped Git URL
rewrite to a trusted local clone containing the commit.

## Bootstrap from a pinned commit

[FreeHold](https://github.com/symbiogenesis/FreeHold) and
[HoldFast](https://github.com/symbiogenesis/HoldFast) load GitFanout before
or outside their package environments. They track only a dependency manifest
and their integration code. To refresh the manifest, run both commands from
a trusted GitFanout checkout using the consumer's tools directory for
`TOOLS` and a full reviewed commit ID for `COMMIT`.

```console
python scripts/sync.py "TOOLS" --revision "COMMIT" --pin-only
python scripts/sync.py "TOOLS" --revision "COMMIT" --pin-only --check
```

Review and commit `gitfanout-pin.json` in the consumer. The manifest includes
the digest of [bootstrap.py](../src/gitfanout/bootstrap.py). This module uses
only the Python standard library and Git and runs before the package is on
the import path. Pin generation and cache installation use the same Git blob
reader and package checks. The reader validates the tree entries, then reads
all Python blobs by object ID in one `git cat-file --batch --buffer -Z` call.

### Load the pinned package

The consumer chooses where to get that first module. On a cache hit, read
`out/gitfanout/<commit>/gitfanout/bootstrap.py`. Otherwise read the Git blob
`<commit>:src/gitfanout/bootstrap.py` from a clone. Check the repository,
full commit ID and SHA-256 of those bytes against the tracked pin before
running them. Execute the checked bytes in a fresh module namespace and
call `prepare(root, repo, activate=True)`. Pass the consumer root and the
source clone, or `None` for the clone on a cache hit. The loader checks every
module and publishes the complete directory atomically. It returns the
verified import path. Omit `activate=True` to leave the import path unchanged.
Use `verify(root)` to check a populated cache without writing or running Git.

### Seed a new worktree

For a new worker without its own cache, the consumer can authenticate the
loader in the primary checkout's matching cache against the **worker's** pin.
Call `prepare(root, seed=primary, activate=True)` with the primary checkout
root. The loader verifies that cache against the worker's pin and copies only
the pinned sources into a separate, verified worker cache. Neither a warm
cache nor a matching seed needs a clone or a Git process for import.

Both projects use a sibling checkout, a clone selected by `GITFANOUT_REPO`,
or a temporary bare, shallow `git clone --revision=<commit>` from GitHub. Run
`python tools/run.py worktree list` to populate the checkout's ignored cache.
Set `GITFANOUT_OFFLINE=1` to disable fetching.

## Legacy snapshots

For older consumers that still distribute a snapshot, omitting `--pin-only`
exports the Python modules alongside the manifest. Use `--check` in the same
mode to compare against the selected Git blobs without writing files.
Preserve [LICENSE](../LICENSE) and [NOTICE](../NOTICE) when redistributing.

## Customize the workflow

Subclass [Manager](../src/gitfanout/manager.py) to supply project-specific
options, repair, and validation. Choose a unique `policy` string for the journal.
The [worktree](../src/gitfanout/worktree.py) and [retirement](../src/gitfanout/retire.py)
modules accept process-wide configuration at startup for checkout discovery,
external build directories and guest retention. Use one configuration per
process. [Native retention](../src/gitfanout/native.py) takes nonblocking locks and
checks their identities again before moving guest outputs.
