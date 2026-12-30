# SPDX-License-Identifier: Apache-2.0
"""Local batch policy. Commands run only when provided by the current caller."""

import subprocess
from pathlib import Path
from typing import override

from . import _journal, worktree
from .manager import Batch, BatchArgs, Manager, _decision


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
        if not _decision(
            _journal.RESUME, state["status"] == "complete", self.check == state["check"]
        ):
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
