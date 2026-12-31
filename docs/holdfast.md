# HoldFast journal decisions

[Journal.hf](../src/holdfast/Journal.hf) owns the decisions for branch namespace
collisions, journal validation, resume, paired edit options, batch progression
and retirement recovery. The [generator](../scripts/generate_journal.py)
evaluates HoldFast for each decision class and writes
[the installed data](../src/gitfanout/_journal.py). The module contains
constants only. It ships in the standard Python package and in the same
verified source cache as the manager. Reading a journal needs no compiler,
additional process, network request or native extension.

## Names and checkout verification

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

[Worktree verification](../src/gitfanout/worktree.py) projects Git's ref and
registration, the requested branch and the base commit into HoldFast.
The decision selects the first identity error or an ancestry probe. Even
an exact-base request checks ancestry before reporting a different tip.
HoldFast also selects effective ignore matches, identifies protected
storage paths and determines when a divergent worker needs a second
comparison against its fork. The host resolves paths and runs Git.

When creating lanes, [worktree planning](../src/gitfanout/worktree.py) builds a
prefix tree of case-folded branch components, including unborn branches.
The portable host stores the tree and applies the HoldFast transition at each slash
boundary and at the final component. A name occupied in full takes priority
over a prefix conflict, even when existing names collide after case folding.
Each accepted proposal reserves its name for the rest of the batch. Planning
visits only the proposed name's components after indexing the existing refs.

## Optional native adapters

LP64 Linux and WSL can run both the [byte trie](../src/holdfast/Branches.hf) and
the [merge path scanner](../src/holdfast/Changes.hf) in HoldFast. Use the
[trusted HoldFast environment](#regenerate-the-journal-data) and put the
GitFanout checkout's `src` on `PYTHONPATH`. From that checkout, configure
either or both adapters at process startup.

```python
from pathlib import Path
from gitfanout import worktree
from scripts.native_journal import compile_branches, compile_changes

compiler = Path("HOLDFAST")
worktree.configure(
    insert_branch=compile_branches(compiler),
    scan_changes=compile_changes(compiler),
)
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

## Batch validation and recovery

The [manager](../src/gitfanout/manager.py) projects the journal header into
eight flags. HoldFast checks version, checkout and batch identity, policy,
base commit and branch in that order. Only a project manager may accept
a missing policy. An explicit null or a different policy always fails.
The manager gathers path, branch and ownership facts and compares counts
directly for any batch size. Four bits select the row. They indicate
whether results are empty, all result keys are known, the result count
fits the worker count and the counts are equal. The phase, validation policy and
revision agreement select the diagnostic. For a detached worker, a missing
branch field differs from an explicit null. A project manager can delegate
revision checks to its own policy and register historical phases with no
retirement results.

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

During [retirement](../src/gitfanout/retire.py), HoldFast selects the branch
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

## Regenerate the journal data

[The qualification pin](../scripts/holdfast-revision) contains the reviewed
HoldFast commit, as 40 lowercase hexadecimal digits and a single LF.
`--qualify` checks the compiler checkout root, revision and cleanliness
before importing the compiler and again before reporting success.
To update it, review the new revision, change the pin and both HoldFast
links here, regenerate the journal data, then rerun qualification and
the [development checks](development.md#development-checks). Keep a checkout
of the pinned revision available when newer consumer pins land in HoldFast.

Use a trusted [HoldFast checkout](https://github.com/symbiogenesis/HoldFast/tree/ca14ad142882a88ec2ba0c5a7ed0b834797d1abb)
with its Python 3.15.3 environment and checked parser set up. The developer
commands import code from this checkout. Replace `HOLDFAST` with its path.
After changing the HoldFast rules, run the generator from GitFanout, review
the data diff and [qualify the result](#qualify-the-journal-decisions).
The generator works even when the data module is missing.

```console
python -B scripts/generate_journal.py --holdfast-root HOLDFAST
```

## Compare the installed decisions

The [comparison](../scripts/check_holdfast.py) evaluates the source directly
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

## Qualify the journal decisions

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
lowered C. The [decision table](../scripts/journal_cases.py) supplies expected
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

## Run the journal decisions natively

Add `--native` for a third comparison on a host with a C11 compiler named
`cc` in Linux or WSL. Windows keeps the journal reader on the host and runs
the native step with the trusted HoldFast checkout's WSL environment.

```sh
python -B scripts/check_holdfast.py --holdfast-root HOLDFAST --native \
  --journal out/fanout/change-42/state.json
python3 -B scripts/check_holdfast.py --holdfast-root HOLDFAST --native --prove
```

The [native comparison](../scripts/native_journal.py) specializes the
comparison-only journal predicates to `u32` because HoldFast's C11 lowering
requires represented integers. It changes the `Nat` type and decimal literals
in a temporary copy and refuses arguments outside the unsigned 32-bit range.
It checks both hashes in the lowering receipt. HoldFast generates the
decimal input adapter and the byte span bindings in temporary storage.
The [journal module](../src/holdfast/Journal.hf) checks each six-field
row, unpacks its flags and selects the operation. Qualification rejects
malformed flags, padding and input rows.

The driver receives one row of integers per distinct decision. Every verdict
must match the HoldFast evaluator, including individual worker results in a
rejected journal. The Python reader checks the combined journal decision.
This comparison exercises the machine representation, lowering and host
compiler. The Rocq theorems cover the natural-number predicates only.

## Prove the journal decisions

From Linux or WSL, use the trusted checkout's locked Python environment,
checked parser and [Rocq switch](https://github.com/symbiogenesis/HoldFast/blob/ca14ad142882a88ec2ba0c5a7ed0b834797d1abb/tools/README.md#native-tooling).
Run from the GitFanout root with a Linux path for `HOLDFAST`.

```console
python3 -B scripts/check_holdfast.py --holdfast-root HOLDFAST --prove
```

The proof step links the [HoldFast properties](../tests/proofs/JournalProperties.hf)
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
