"""Core package tests.

Verify the core package imports successfully and exposes its expected version metadata.
"""

import unittest

import core


class PackageTests(unittest.TestCase):
  """Verify the core package public import metadata."""

  def test_package_imports(self) -> None:
    """Verify importing core exposes version 0.1.0."""
    self.assertEqual(core.__version__, "0.1.0")


if __name__ == "__main__":
  unittest.main()
