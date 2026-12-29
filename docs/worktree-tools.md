# What GitFanout can borrow from other worktree tools

GitFanout hands off exact commits, integrates on local `main` and removes
only explicitly owned workers. These are the criteria for adopting features
from tools that also manage remotes, launch agents or rewrite history.

## Changes in GitFanout

| Source | How GitFanout applies the idea |
| --- | --- |
| [Worktree Manager](https://github.com/Saez520/worktree-manager) marks planned creations. [Git Worktree Runner](https://github.com/coderabbitai/git-worktree-runner) previews file and removal operations. | `worktree create --dry-run --json` shares the real creation checks. A preview contains paths, branch names and the base commit. Only a real checkout can supply a verified HEAD. |
| [Workforest](https://github.com/ArkadyBuryakov/workforest) exposes lock and prune reasons. [wtgc](https://github.com/ben-ranford/wtgc) excludes locked worktrees from cleanup. | Read the reasons from [Git's existing porcelain listing](https://git-scm.com/docs/git-worktree#_porcelain_format). Reject locked workers selected for retirement at handoff and recheck before removal. Reserve branch names held by unborn worktrees even when no branch ref exists yet. |
| [Worktrunk](https://worktrunk.dev/list/#json-output) separates human and machine output. | Plain listings show one row per checkout. `status NAME --json` emits one validated journal object without a path footer and works while the integration lock is held. |
| [Worktrunk's report on inherited Git variables](https://github.com/max-sixty/worktrunk/issues/3373) and [Git's hook guidance](https://git-scm.com/docs/githooks#_description) describe commands resolving the wrong checkout. | Pass the same filtered checkout environment to project checks and Git. Keep ordinary project variables intact and leave the calling process unchanged. |
| [Agent-WT](https://github.com/himanchalkaushale/Agent-WT) reports merge conflicts in place. [Git Town](https://www.git-town.com/commands/continue) resumes the operation after resolution. | Preserve Git's merge diagnostics from both output streams. Name the worker, commit and integration checkout. Resume `integrate` independently of validation and retirement. Remind the caller to repeat a required check when resuming `finish`. |
| [Lazygit](https://github.com/jesseduffield/lazygit/blob/master/pkg/commands/git_commands/repo_paths.go) groups repository queries in one Git process. | Read the commit and Git directory together when confirming a clean revision. Skip the validation reuse probe outside retirement. Check all worker tips together with [git diff-tree](https://git-scm.com/docs/git-diff-tree) and verify that Git answered for every tip. |

### Why check incoming paths separately?

[Git's merge manual](https://git-scm.com/docs/git-merge#Documentation/git-merge.txt---overwrite-ignore)
describes `--no-overwrite-ignore`. GitFanout requests it, but a test with
Git 2.56.1 for Windows still overwrote an ignored file during a `--no-ff`
merge. The [Git 2.48 merge implementation](https://github.com/git/git/blob/v2.48.0/merge-ort.c#L4205-L4212)
also disables preservation of ignored files in that checkout step.

GitFanout therefore checks incoming tracked paths before its first merge,
including a later worker that could overwrite the journal or another checkout.
When a candidate differs from `main`, GitFanout checks its history so a file
deleted on `main` and unchanged on the worker can stay deleted. The check
is deliberately limited to GitFanout storage. It cannot predict arbitrary
merge drivers, hooks or concurrent writes.

## Recommendations

| Idea | Recommendation and reason |
| --- | --- |
| [Agent-WT merge previews](https://github.com/himanchalkaushale/Agent-WT#agentwt-merge) | **Consider first if conflicts are frequent.** Offer an explicit preview of the next pending merge. [git merge-tree](https://git-scm.com/docs/git-merge-tree) leaves the index and working tree alone but can write objects. Comparing every tip against the same `main` misses conflicts between workers. A batch forecast needs to model the recorded order. |
| [Worktrunk's build cache copying](https://worktrunk.dev/step/#wt-step-copy-ignored) | **Measure checkout setup time first.** If builds dominate, let projects opt in to copying specific reproducible caches. Exclude secrets, lock files and live databases. Require independent writes and test the fallback cost on filesystems without copy-on-write. |
| [Worktrunk's fuller status view](https://worktrunk.dev/list/) and [Git's background refresh guidance](https://git-scm.com/docs/git-status#_background_refresh) | **Keep live probes optional.** A future detailed listing could show dirty state and divergence with bounded concurrency and `--no-optional-locks`. Measure on Windows and WSL before adding per-checkout Git calls. Keep journal reads independent of live worker availability. |
| [Worktrunk's merge workflow](https://worktrunk.dev/merge/#pipeline) and [content-based branch cleanup](https://worktrunk.dev/remove/#branch-cleanup) | **Keep exact ancestry and synchronous retirement.** Squash, rebase and patch equivalence cannot establish that the recorded commit is reachable. Background deletion would also need a durable worker process and recovery protocol. |
| [Git Worktree Runner's automatic setup](https://github.com/coderabbitai/git-worktree-runner) | **Leave setup to explicit project integrations.** Automatically running repository-defined commands or copying environment files expands what a checkout can execute or inherit. The caller can already supply a trusted validation command. |
