# Working rules

## GitFanout

Follow the [local GitFanout workflow](README.md#gitfanout) for every change,
even when working alone. Use the checkout itself when developing GitFanout.
In consumers, use the pinned dependency and never vendor its source. Reserve
local `main` for integration. Leave pushes and hosted CI to the user.

1. **Isolate.** Run `worktree create` with an explicit base and `--json`.
   Give each writer or builder a separate checkout, its absolute path, base
   commit, owned files and focused checks. Verify existing assignments with
   `worktree verify`. Read-only reviewers can share a clean, idle checkout.
2. **Hand off.** Run focused checks. Review `git status --short` and
   `git diff -- <path>`, stage only your changes by path and commit each
   logical change separately. Report the clean tip, results and risks.
   Stop using the worktree before integration.
3. **Integrate.** One integrator runs `complete` from clean `main` with a
   unique batch name and the project's validation options. Pass each absolute
   path with `--worktree` to retire an owned checkout and branch or
   `--host-worktree` to preserve them.
4. **Confirm.** If interrupted, inspect `status`, resolve and commit repairs
   on `main`, then resume the same batch with `finish` and any required check
   arguments. Confirm validation and cleanup with `status` and `worktree list`.
   Report the integrated commit and any deferred checks.
