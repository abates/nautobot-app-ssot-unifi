"""Basic tests that do not require Django."""

import unittest
import os
import tomllib


class TestDocsPackaging(unittest.TestCase):
    """Test Version in doc requirements is the same as pyproject's dev dependency group."""

    def test_version(self):
        """Verify that pyproject.toml dev dependencies have the same versions as in the docs requirements.txt."""
        parent_path = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
        pyproject_path = os.path.join(parent_path, "pyproject.toml")
        with open(pyproject_path, "rb") as file:
            pyproject = tomllib.load(file)
        dev_dependencies = {}
        for entry in pyproject["dependency-groups"]["dev"]:
            if "==" in entry:
                pkg, version = entry.split("==")
            else:
                pkg, version = entry, "*"
            dev_dependencies[pkg] = version
        with open(f"{parent_path}/docs/requirements.txt", "r", encoding="utf-8") as file:
            requirements = [line for line in file.read().splitlines() if (len(line) > 0 and not line.startswith("#"))]
        for pkg in requirements:
            if len(pkg.split("==")) == 2:
                pkg, version = pkg.split("==")
            else:
                version = "*"
            self.assertEqual(dev_dependencies[pkg], version)
