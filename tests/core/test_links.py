"""Integration link tracking tests.

Verify link retry, reconnect, failure, and recovery transitions in the engine snapshot.
"""

import unittest

from core import Engine, ProjectStore


class LinkTests(unittest.TestCase):
  """Verify integration link lifecycle status reporting."""

  def test_link_lifecycle_is_reported(self) -> None:
    """Verify link failure, retry, reconnect, and recovery counters and statuses are reported."""
    engine = Engine(ProjectStore.default("."))
    engine.link_expect("hass")
    engine.link_retry("hass")
    engine.link_reconnect("hass")
    engine.link_fail("hass", "offline")
    row = engine.link_snapshot()[0]
    self.assertEqual(row["status"], "fail")
    self.assertEqual(row["retry"], 1)
    self.assertEqual(row["reconnect"], 1)
    engine.link_ok("hass")
    self.assertEqual(engine.link_snapshot()[0]["status"], "ok")

  def test_link_without_recent_success_is_stale(self) -> None:
    """Verify an ok link reports stale after expect_every seconds without a success, and ok again after a new success."""
    engine = Engine(ProjectStore.default("."))
    engine.link_expect("poll", 60)
    engine.link_expect("quiet")
    engine.link_ok("poll")
    engine.link_ok("quiet")
    link = engine.links.links["poll"]
    link.last_ok -= 120
    link = engine.links.links["quiet"]
    link.last_ok -= 120
    rows = {row["name"]: row for row in engine.link_snapshot()}
    self.assertEqual(rows["poll"]["status"], "stale")
    self.assertEqual(rows["quiet"]["status"], "ok")
    engine.link_ok("poll")
    self.assertEqual(engine.link_snapshot()[0]["status"], "ok")
