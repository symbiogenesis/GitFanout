# SPDX-License-Identifier: Apache-2.0
"""Check the Git inventory and the pinned development tool from a checkout."""

import subprocess
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless((ROOT / ".git").exists(), "requires a Git checkout")
class LicensingTests(unittest.TestCase):
    def test_package_metadata_matches_policy(self) -> None:
        policy = tomllib.loads((ROOT / "licensing.toml").read_text(encoding="utf-8"))
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(policy["mode"], "reuse")
        self.assertEqual(policy["mirror"], "LICENSE")
        self.assertEqual(project["license"], policy["default"])
        self.assertCountEqual(project["license-files"], ["LICENSE", "NOTICE"])
        notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
        self.assertIn(" ".join(("Copyright", policy["copyright"])), notice.splitlines())

    def test_repository_policy_and_tool_pin(self) -> None:
        result = subprocess.run(
            [sys.executable, "-B", "-W", "error", "-m", "tools.markguard", "check"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
