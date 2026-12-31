# GitFanout

GitFanout gives parallel contributors isolated Git worktrees and brings their
commits back to local `main`. It records exactly which commits to merge,
runs an optional project check, and retires only the checkouts and branches
you gave it permission to remove. It never pushes or dispatches CI.

For changes to GitFanout itself, follow the [local workflow](#working-on-gitfanout).

## Quick start

Use Python 3.15 or newer and **Git 2.53 or newer** on every system running
GitFanout. Check `git --version` separately on Windows and in WSL. GitFanout
uses relative worktree links so both systems can read the same checkout.
It checks each selected Git executable before its first repository operation
and rejects older or unrecognized versions. The runtime uses the Python
standard library and Git.

Install from a checkout with `python -m pip install .`. You can then run
`gitfanout` or `python -m gitfanout` from any directory. On Linux use `python3`.
In the repository you want to manage, commit these entries to the root
`.gitignore` before creating workers.

```gitignore
/.worktrees/
/out/fanout/
```

Start with a clean local `main` that has at least one commit. The first
command previews the paths, branches and resolved base. The second creates
the checkouts.

```console
gitfanout worktree create parser docs --base HEAD --dry-run --json
gitfanout worktree create parser docs --base HEAD --json
gitfanout worktree list --json
```

`--dry-run` checks every requested lane and reports `dry_run: true` in
each result. It creates no branches or directories, runs no checkout hooks
and reserves no names. Creation repeats the checks, including branches
already assigned to worktrees that have no commits yet. To use exactly the
previewed base, pass its full commit ID to `--base`.

Plain `worktree list` shows one row per checkout. Use `--json` for full
commit IDs, lane metadata and Git's `lock_reason` and `prunable_reason`.
The `locked` and `prunable` flags apply even if the reason is null.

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
gitfanout status change-42 --json
```

Use an absolute path for each worker. Use `--host-worktree` for a checkout
whose owner will keep it and its branch. A locked checkout can participate
as a host worker. A lock blocks handoff for removal with `--worktree`.

Without `--check`, completion verifies the Git state only. `--check` consumes
all remaining arguments and runs the supplied program directly in the
integration checkout. GitFanout clears inherited checkout overrides such as
`GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE` for the check. Only run checks,
hooks and merges in repositories you trust. Keep secrets out of the command
line and journal.

## Recovering a batch

| Command | Effect |
| --- | --- |
| `init NAME` | Freeze the workers, their ownership, the base, deferred checks and optional check command. |
| `integrate NAME` | Merge the recorded commits with merge commits. Leave conflicts for the integrator. |
| `finish NAME` | Integrate pending workers, validate, retain outputs and retire owned workers. |
| `complete NAME` | Run all three steps. |
| `status NAME [--json]` | Read the last saved journal, even while another process holds the batch lock. Use `--json` to emit only the journal object. |

When a merge stops, GitFanout identifies the worker and prints Git's
diagnostics. Run `git status` on `main`, resolve any conflicts and review the
affected paths. On Git 2.56 or newer, `git add --resolved -- <paths>` checks
for leftover conflict markers and stages only unmerged paths. On Git 2.53
through 2.55, review for markers and use `git add -- <paths>`. Check the
staged diff and commit the resolution.
Run `integrate NAME` again to resume merging only. To finish the batch
after a conflict or a validation fix, repeat the original check arguments.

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

Before saving a new batch and before merging, GitFanout checks all worker
tips for incoming tracked files under `.worktrees/` or `out/fanout/`, or
files replacing those directories or `out` itself. This includes case
variants. Keep other valuable ignored files on `main` backed up. Git can
overwrite them during a merge.

Keep all writers stopped through retirement. The integration lock coordinates
GitFanout commands. It cannot stop another Git process, editor or build
from racing the final checks. A failed multi-worker operation can leave
earlier steps complete. Inspect `status` and `worktree list` before taking
manual action.

See the [comparison with other worktree tools](docs/worktree-tools.md) for
the design choices and recommendations on merge previews, caching and cleanup.

## Working on GitFanout

Run this checkout's own package from the repository root. The lock supplies
the development tools. GitFanout itself comes from `src/` in this checkout.
For example, create two lanes at the same committed base in one command.

```console
uv run --locked python -m gitfanout worktree list --json
uv run --locked python -m gitfanout worktree create parser docs --base HEAD --json
```

Give each worker a distinct set of files and its path and base from the JSON.
Run focused checks from each worker's own root. When all workers have committed
and stopped, one integrator runs the following from clean local `main`. Replace
the paths with the absolute paths returned above and choose a fresh batch name.

```console
uv run --locked python -m gitfanout complete change-42 --worktree "<parser-path>" --worktree "<docs-path>" --check uv run --locked --isolated python -B -W error -m unittest discover -s tests
uv run --locked python -m gitfanout status change-42 --json
uv run --locked python -m gitfanout worktree list --json
```

The check starts a fresh interpreter on the merged code. Run the remaining
[development checks](#development) on that revision. If completion stops,
follow [batch recovery](#recovering-a-batch) and repeat the exact `--check`
arguments with `finish`. Coordinate with other integrators before editing
`main` or resuming a batch. Leave their worktrees and branches in place.

## HoldFast journal decisions

[Journal.hf](src/holdfast/Journal.hf) owns the decisions for branch namespace
collisions, journal validation, resume, paired edit options, batch progression
and retirement recovery. The [generator](scripts/generate_journal.py)
evaluates HoldFast for each decision class and writes
[the installed data](src/gitfanout/_journal.py). The module contains
constants only. It ships in the standard Python package and in the same
verified source cache as the manager. Reading a journal needs no compiler,
additional process, network request or native extension.

HoldFast specifies the lengths and permitted characters of lane names,
batch names and lowercase Git object IDs. The generator checks the widths
and emits character classes and repetition counts for the host's compiled
regular expressions. A lane can contain a hyphen only in its interior.
HoldFast also recognizes Windows device names in the lane alphabet. The
generator follows the finite set of live prefixes and excludes exact
matches in the compiled lane expression. A suffix such as `-test` makes
`com1-test` distinct from `com1`. Branch components can use a wider
alphabet and still go through the platform's Windows filename checks.
The self-contained source loader checks its own inputs before this data
is available.

[Worktree verification](src/gitfanout/worktree.py) projects Git's ref and
registration, the requested branch and the base commit into HoldFast.
The decision selects the first identity error or an ancestry probe. Even
an exact-base request checks ancestry before reporting a different tip.
HoldFast also selects effective ignore matches, identifies protected
storage paths and determines when a divergent worker needs a second
comparison against its fork. The host resolves paths and runs Git.

When creating lanes, [worktree planning](src/gitfanout/worktree.py) builds a
prefix tree of case-folded branch components, including unborn branches.
The portable host stores the tree and applies the HoldFast transition at each slash
boundary and at the final component. A name occupied in full takes priority
over a prefix conflict, even when existing names collide after case folding.
Each accepted proposal reserves its name for the rest of the batch. Planning
visits only the proposed name's components after indexing the existing refs.

LP64 Linux and WSL can run both the [byte trie](src/holdfast/Branches.hf) and
the [merge path scanner](src/holdfast/Changes.hf) in HoldFast. From the GitFanout
source checkout, with `src` on `PYTHONPATH` and the trusted HoldFast environment
described below, configure either or both adapters at process startup.

```python
from pathlib import Path
from gitfanout import worktree
from scripts.native_journal import compile_branches, compile_changes

compiler = Path("HOLDFAST")
worktree.configure(insert_branch=compile_branches(compiler), scan_changes=compile_changes(compiler))
```

The adapter verifies the lowering receipt and compiles in a temporary
directory. Each plan gets a separate byte array. Python folds names and
encodes them as UTF-8 with surrogate preservation. HoldFast traverses,
checks and inserts names, including existing refs that collide after
folding. A rejected proposal leaves the live tree unchanged. Each distinct
byte prefix costs ten bytes. Four-byte links limit storage to 4 GiB minus
one byte, including headroom for the entire next name. Invalid storage
aborts planning before checkout creation. Keep the portable default on
other platforms and in source caches without the compiler.

For merge checks, one `git diff-tree` process still handles the batch. The
native scanner reads its NUL-delimited bytes directly and looks up candidate
headers by binary search in the sorted full commit IDs. It retains the first
protected path per tip, even when Git repeats a header. A missing comparison
or a protected path without a preceding tip stops the merge. The host decodes
only the matching paths and preserves their original order. The adapter
requires UTF-8 with surrogate escape. Streams larger than 4 GiB minus one byte
use the portable reader. The caller supplies a zeroed buffer with nine bytes
per tip and four bytes for the current header.

The [manager](src/gitfanout/manager.py) projects the journal header into
eight flags. HoldFast checks version, checkout and batch identity, policy,
base commit and branch in that order. Only a project manager may accept
a missing policy. An explicit null or a different policy always fails.
The manager gathers path, branch and ownership facts and compares counts
directly for any batch size. Four bits select the row. They indicate
whether results are empty, all result keys are known, the result count
fits the worker count and the counts are equal. The phase, validation policy and revision agreement
select the diagnostic. An absent branch field differs from an explicit null
branch on a detached worker. A project manager can delegate revision checks
to its own policy and register historical phases with no retirement results.

The CLI identifies subcommands supporting explicit checks. HoldFast
requires this flag, a nonempty executable name and NUL-free arguments.
It also decides when a resumed check command must match, when a path
requires a nonblank message and when GitFanout may reuse earlier validation.
Only an interrupted retirement with no explicit edits probes the current
revision for reuse. Both saved revisions must match it. The manager still
checks cleanliness before proceeding.

The same data directs `integrate` and `finish` and selects the next durable
phase after each merge, validation and worker result. A resumed retirement
can repeat validation. Completion needs matching revisions and a result
for every worker. A completed batch permits only verification. Each
retirement receipt must pass through `removing` before it can record the
removal. A retry that finds the checkout gone can finish directly from
`removing`.

During [retirement](src/gitfanout/retire.py), HoldFast selects the branch
ancestry check and the permitted operations from the receipt phase and
worker and branch presence. A `removing` receipt can describe either side
of Git's removal. A `removed` receipt blocks a recreated checkout and a
`complete` receipt also blocks a recreated branch, even at the original
commit. HoldFast checks lock and availability flags for owned workers
at handoff and again at removal. It compares the commit, branch, output
lane and lane root with the handoff. Only the original registration may
occupy the branch during removal. After removal even a registration at
the same path blocks branch deletion.

HoldFast also checks lexical scope before the host resolves proposed edit
paths or moves ignored entries. It excludes absolute and parent references,
protects Git metadata during edits, and requires archive destinations below
batch storage and outside the worker. A directory link must be relative
and must not name a lock before the host can check its target. The host
obtains these facts from Git and filesystem probes, checks ancestry and
rechecks the live identities before changing the checkout or branch.

[The qualification pin](scripts/holdfast-revision) contains the reviewed
HoldFast commit, as 40 lowercase hexadecimal digits and a single LF.
`--qualify` checks the compiler checkout root, revision and cleanliness
before importing the compiler and again before reporting success.
To update it, review the new revision, change the pin and both HoldFast
links here, regenerate the journal data, then rerun qualification and
the [development checks](#development). Keep a checkout of the pinned
revision available when newer consumer pins land in HoldFast.

Use a trusted [HoldFast checkout](https://github.com/symbiogenesis/HoldFast/tree/ca14ad142882a88ec2ba0c5a7ed0b834797d1abb)
with its Python 3.15.3 environment and checked parser set up. The developer
commands import code from this checkout. Replace `HOLDFAST` with its path.
After changing the HoldFast rules, run the generator from GitFanout, review
the data diff and [qualify the result](#qualify-the-journal-decisions).
The generator works even when the data module is missing.

```console
python -B scripts/generate_journal.py --holdfast-root HOLDFAST
```

### Compare the installed decisions

The [comparison](scripts/check_holdfast.py) evaluates the source directly
and checks the installed reader on in-memory standalone journals.
The second example also reads a journal in its original location. Use the
same OS that wrote it so the recorded paths have their original meaning.

```console
python -B scripts/check_holdfast.py --holdfast-root HOLDFAST
python -B scripts/check_holdfast.py --holdfast-root HOLDFAST --journal out/fanout/change-42/state.json
```

Repeat `--journal` to compare several standalone batches. Exit 0 means
agreement and acceptance of all supplied journals. Exit 1 means both readers
rejected at least one journal. Exit 2 signals a disagreement or an input
or tool error. The comparison never executes journal commands or changes
worktrees.

### Qualify the journal decisions

Use Linux or WSL with the [proof environment](#prove-the-journal-decisions)
and a C11 compiler named `cc`. Run from this checkout with the trusted
HoldFast checkout's locked Python environment.

```console
python3 -B scripts/check_holdfast.py --holdfast-root HOLDFAST --qualify
```

This command regenerates the data in memory and rejects any byte difference.
It compares every installed cell with compiled HoldFast, including resume,
edit pairing, delegated revision checks, historical phases, branch
namespace transitions, checkout identity, ignore matches, merge path
protection, ancestry checks, worker identity, path scope, command arguments,
batch and receipt transitions and recovery. Device recognition is replayed
against an independent prefix table. Host tests also compare the device
names and their single-character variants against Windows filename rules.
It also requires the proof audit and the
[native replay](#run-the-journal-decisions-natively). It prints SHA-256
digests of the original source, the represented HoldFast source and the
lowered C. The [decision table](scripts/journal_cases.py) supplies expected
verdicts independently of both the Python reader and the HoldFast rules.

- The table crosses all Boolean inputs with every named phase or
  disposition, zero, the next unrecognized code and the largest `u32`.
  Each of the three counts ranges over zero, one and the two largest
  `u32` values. These representatives cover every ordering and equality
  pattern of the counts, including tests against zero.
- Header checks cross valid and invalid version, checkout, batch, base
  and branch values with omitted, null, matching and nonmatching policies.
  Both standalone and project readers must return the first expected error.
- Temporary standalone JSON journals pair a worker on a branch with a
  detached, host-managed checkout. The check requires the expected
  decisions for completion, interruption and inconsistent results.
  Repeat `--journal` to include existing standalone journals.
- Two temporary variants each drop one revision guard. Each must compile
  and accept a case the original rejects in both the evaluator and the
  native driver. Separate variants must expose a missing descendant
  check, a changed branch tip, a recreated worktree, premature completion,
  a skipped removal receipt, a negated ignore match, an exact-base
  mismatch, an extra hexadecimal letter, a shortened lane limit and
  an omitted standalone policy.
  The check also rejects oversized arguments, changed receipt hashes and
  shortened, extended or altered replies.

Qualification covers these decision classes and controls. It cannot establish
correct translation or native execution for every possible input, or
authorize removal of a real worktree.

### Run the journal decisions natively

Add `--native` for a third comparison on a host with a C11 compiler named
`cc` in Linux or WSL. Windows keeps the journal reader on the host and runs
the native step with the trusted HoldFast checkout's WSL environment.

```console
python -B scripts/check_holdfast.py --holdfast-root HOLDFAST --native --journal out/fanout/change-42/state.json
python3 -B scripts/check_holdfast.py --holdfast-root HOLDFAST --native --prove
```

The [native comparison](scripts/native_journal.py) specializes the
comparison-only journal predicates to `u32` because HoldFast's C11 lowering
requires represented integers. It changes the `Nat` type and decimal literals
in a temporary copy and refuses arguments outside the unsigned 32-bit range.
It checks both hashes in the lowering receipt. HoldFast generates the
decimal input adapter and the byte span bindings in temporary storage.
The [journal module](src/holdfast/Journal.hf) checks each six-field
row, unpacks its flags and selects the operation. Qualification rejects
malformed flags, padding and input rows.

The driver receives one row of integers per distinct decision. Every verdict
must match the HoldFast evaluator, including individual worker results in a
rejected journal. The Python reader checks the combined journal decision.
This comparison exercises the machine representation, lowering and host
compiler. The Rocq theorems cover the natural-number predicates only.

### Prove the journal decisions

From Linux or WSL, use the trusted checkout's locked Python environment,
checked parser and [Rocq switch](https://github.com/symbiogenesis/HoldFast/blob/ca14ad142882a88ec2ba0c5a7ed0b834797d1abb/tools/README.md#native-tooling).
Run from the GitFanout root with a Linux path for `HOLDFAST`.

```console
python3 -B scripts/check_holdfast.py --holdfast-root HOLDFAST --prove
```

The proof step links the [HoldFast properties](tests/proofs/JournalProperties.hf)
after the same HoldFast bytes the comparison evaluates. The compiler emits
universal theorems over Booleans and unbounded natural numbers. Its list
contracts lift the completion counts, ancestor scan and validation invariant
to lists and traces of arbitrary length. The audit replays the generated
units without the proof cache, rejects additional assumptions and runs
`rocqchk`.
The theorems fix the phase and disposition codes and characterize both
acceptance decisions in both directions for all natural numbers and Booleans.
They also show that a zero diagnostic means acceptance and that preserving
the order and equality of counts preserves acceptance. The resume and
edit theorems characterize every combination of the supplied flags.

- Early phases require no results. Retirement and completion require
  matching revisions. All results must be known and fit the worker count.
  Completion also requires one result per worker.
- A result must match the path and branch. A batch-owned worker requires
  a retirement result with a valid revision. A host-managed worker requires
  a retention result.
- Given distinct worker paths and an accurate test for result-key membership,
  acceptance at completion implies that workers and result keys have exactly
  the same members.

The name proofs characterize all natural-number character codes and widths.
Native replay compares character membership across all byte values and
selected larger codes. The package tests compare the installed patterns
with the earlier expressions at endpoints, interiors and length boundaries.
The host regular expression engine remains outside the proofs.

The checkout proofs identify the conditions for accepting a registration,
including the ancestry result, and characterize ignore matches, storage
paths and decisions to compare against a fork.

The transition proofs characterize each dispatch and durable update. For
any sequence of batch events starting in an early phase, reaching retirement
or completion requires a validation event with matching revisions. These
statements assume the host reports the corresponding operations accurately.

The branch proofs characterize the transition over any number of
ancestor components and specify when Git must check ancestry again.
The recovery proofs characterize the phases that permit checkout removal
and branch pruning for every combination of presence flags.

Qualification separately compares the native byte trie and the portable
index to a pairwise scan, checks that failed insertions preserve prior
reservations and exercises all nonzero sibling labels, short frames and
a cyclic sibling list. Rocq also checks the translated insertion routine
and its five span restoration obligations. The same audit checks the change scanner
and its five span restoration obligations. Replay checks both object ID
widths, duplicate and missing headers, invalid UTF-8, every nonzero byte
at each position in the protected names and the non-ASCII Unicode case
folds relevant to those names. Correctness of the scans relies on these
differential tests.

The proofs cover the translated predicates. The Python reader, projection
of JSON to facts, HoldFast translation and actual filesystem operations
remain outside these theorems.

## Project integrations

Subclass [Manager](src/gitfanout/manager.py) to supply project-specific options,
repair and validation. Choose a unique `policy` string for the journal.
The [worktree](src/gitfanout/worktree.py) and [retirement](src/gitfanout/retire.py)
modules accept process-wide configuration at startup for checkout discovery,
external build directories and guest retention. Use one configuration per
process. [Native retention](src/gitfanout/native.py) takes nonblocking locks and
checks their identities again before moving guest outputs.

[CheriAsm](https://github.com/symbiogenesis/CheriAsm) and
[MarkGuard](https://github.com/symbiogenesis/MarkGuard) use a
`fanout` development group with a full Git commit in `pyproject.toml` and
`uv.lock`. From either checkout, run
`uv run --locked --isolated --python 3.15 --only-group fanout gitfanout worktree list --json`.
This installs just the locked tool group and leaves the project's environment,
runtime dependencies and Python minimum unchanged. Prime uv's cache once per
platform and pin, then add `--offline` after `uv run`. For an unpublished
revision, follow the consumer's instructions for a command-scoped Git URL
rewrite to a trusted local clone containing the commit.

[FreeHold](https://github.com/symbiogenesis/FreeHold) and
[HoldFast](https://github.com/symbiogenesis/HoldFast) load GitFanout before
or outside their package environments. They track only a dependency manifest
and their integration code. To refresh the manifest, run both commands from
a trusted GitFanout checkout with a full reviewed commit ID.

```console
python scripts/sync.py <tools-directory> --revision <full-commit-id> --pin-only
python scripts/sync.py <tools-directory> --revision <full-commit-id> --pin-only --check
```

Review and commit `gitfanout-pin.json` in the consumer. The manifest includes
the digest of [bootstrap.py](src/gitfanout/bootstrap.py). This module uses
only the Python standard library and Git and runs before the package is on
the import path. Pin generation and cache installation use the same Git blob
reader and package checks. The reader validates the tree entries, then reads
all Python blobs by object ID in one `git cat-file --batch --buffer -Z` call.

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

For older consumers that still distribute a snapshot, omitting `--pin-only`
exports the Python modules alongside the manifest. Use `--check` in the same
mode to compare against the selected Git blobs without writing files.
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

To run `python -m gitfanout` without installing, set `PYTHONPATH` to the
absolute path of this checkout's `src/` directory. The tests require the
locked development dependencies. They use temporary repositories and
exercise real merges, failure recovery, output retention and branch removal.
Run on Windows and Linux to exercise both locking implementations.

## License checks

[REUSE.toml](REUSE.toml) assigns copyright and the Apache license.
[licensing.toml](licensing.toml) defines the opening comment for each
source format, the reasons for exceptions and the expected digest of
[the license text](LICENSES/Apache-2.0.txt). Keep [LICENSE](LICENSE)
identical to that text.

[MarkGuard](https://github.com/symbiogenesis/MarkGuard) is a development
dependency pinned to a full Git commit in [pyproject.toml](pyproject.toml)
and [uv.lock](uv.lock). `uv sync --locked` fetches that commit from GitHub.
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

## License

GitFanout is licensed under [Apache 2.0](LICENSE). See [NOTICE](NOTICE)
for attribution.
