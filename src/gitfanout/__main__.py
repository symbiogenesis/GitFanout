# SPDX-License-Identifier: Apache-2.0
"""Local GitFanout CLI. Commands run only when provided by the current caller."""

import sys

from . import worktree
lazy from ._local import Local, _valid_check
lazy from ._local import LocalBatch as LocalBatch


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
