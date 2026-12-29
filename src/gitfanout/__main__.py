# SPDX-License-Identifier: Apache-2.0
"""Local GitFanout CLI. Commands run only when provided by the current caller."""

import subprocess
import sys
from pathlib import Path
from typing import override

from . import worktree
from .manager import Batch, BatchArgs, Manager


class LocalBatch(Batch):
    check: list[str]


def _valid_check(value: object) -> bool:
    if not isinstance(value, list):
        return False
    for index, arg in enumerate(value):
        if not isinstance(arg, str) or "\0" in arg or (index == 0 and not arg):
            return False
    return True


class Local(Manager[LocalBatch]):
    def __init__(self, check: list[str]) -> None:
        self.check = check
        if check:
            self.resume_note = "Append the original --check command and arguments last."

    @override
    def options(self, root: Path, args: BatchArgs) -> dict[str, object]:
        return {"check": self.check.copy()}

    @override
    def validate_options(self, state: LocalBatch) -> None:
        if not _valid_check(state.get("check")):
            raise ValueError("invalid check in batch")

    @override
    def finish(self, root: Path, state: LocalBatch, path: Path, args: BatchArgs) -> bool:
        # Compare before integrating any pending workers. Completed batches are read-only.
        if state["status"] != "complete" and self.check != state["check"]:
            raise ValueError("repeat the original --check command when resuming")
        return super().finish(root, state, path, args)

    @override
    def validate(self, root: Path, state: LocalBatch) -> None:
        if self.check:
            # The command always comes from this invocation, never the persisted journal.
            subprocess.run(  # noqa: S603 - explicit caller argv
                self.check, cwd=root, env=worktree._checkout_env(root), check=True
            )
        else:
            print("No project check requested. Verifying Git state only.")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["worktree"]:
        return worktree.main(args[1:])
    check: list[str] = []
    if "--check" in args:
        marker = args.index("--check")
        check, args = args[marker + 1 :], args[:marker]
        if (
            not check
            or not _valid_check(check)
            or args[:1] not in (["init"], ["complete"], ["finish"])
        ):
            print(
                "use --check COMMAND [ARG ...] last with init, complete or finish", file=sys.stderr
            )
            return 2
    if not args or args[0] in {"-h", "--help"}:
        print(
            "Use gitfanout worktree --help to list, create or verify workers.\n"
            "Append --check COMMAND [ARG ...] to init, complete or finish for local validation."
        )
    return Local(check).main(args, find_root=worktree.find_root)


if __name__ == "__main__":
    raise SystemExit(main())
