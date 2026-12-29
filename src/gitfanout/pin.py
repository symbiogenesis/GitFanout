# SPDX-License-Identifier: Apache-2.0
"""Verify a vendored GitFanout package without a network or a second checkout."""

from pathlib import Path

from .bootstrap import REPOSITORY as REPOSITORY
from .bootstrap import is_module as is_module
from .bootstrap import read_pin, verify_package


def verify(tools: Path) -> None:
    """Verify a pin's source identity and the complete on-disk module inventory."""
    _, files = read_pin(tools / "gitfanout-pin.json")
    verify_package(tools / "gitfanout", files)
