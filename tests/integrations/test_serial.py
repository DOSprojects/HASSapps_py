"""Tests for the serial integration, with the port replaced by fakes."""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

# OWN MODULES
from core import Engine, ProjectStore
from integrations.serial import SerialConnection, SerialError, SerialManager, read_line, write_bytes
from integrations.serial import serial as serial_module
from integrations.serial import start_from_config as start_serial
from modules.steps.steps_base import PipelineState, PipelineStop


# =============================================================================
# FAKES
# =============================================================================
class FakeWriter:
  """Records writes; can fail on drain to simulate a lost port."""

  def __init__(self, fail_drain: bool = False) -> None:
    self.written: list[bytes] = []
    self.fail_drain = fail_drain
    self.closed = False

  def write(self, data: bytes) -> None:
    self.written.append(data)

  async def drain(self) -> None:
    if self.fail_drain:
      raise OSError("port unplugged")

  def close(self) -> None:
    self.closed = True

  async def wait_closed(self) -> None:
    return None


def _reader(data: bytes) -> asyncio.StreamReader:
  reader = asyncio.StreamReader()
  reader.feed_data(data)
  return reader


def _engine() -> Engine:
  return cast(Engine, SimpleNamespace(integrations={}))


# =============================================================================
# SERIAL TESTS
# =============================================================================
class SerialTests(unittest.IsolatedAsyncioTestCase):
  async def test_read_line_returns_the_line_with_its_newline(self):
    connection = SerialConnection("sensor", "COM1", 9600, 1)
    with mock.patch.object(serial_module.serial_asyncio, "open_serial_connection", return_value=(_reader(b"22.5\r\nrest"), FakeWriter())):
      self.assertEqual(await connection.read_line(timeout=1), b"22.5\r\n")

  async def test_failed_write_closes_the_port_and_the_next_call_reopens_it(self):
    first = FakeWriter(fail_drain=True)
    second = FakeWriter()
    opener = mock.AsyncMock(side_effect=[(_reader(b""), first), (_reader(b""), second)])
    connection = SerialConnection("relay", "COM1", 9600, 1)
    with mock.patch.object(serial_module.serial_asyncio, "open_serial_connection", opener):
      with self.assertRaises(SerialError):
        await connection.write(b"ON\n", timeout=1)
      self.assertTrue(first.closed)
      await connection.write(b"OFF\n", timeout=1)
    self.assertEqual(second.written, [b"OFF\n"])
    self.assertEqual(opener.await_count, 2)

  async def test_steps_turn_serial_errors_into_pipeline_stops(self):
    connection = SerialConnection("sensor", "COM1", 9600, 1)
    with mock.patch.object(serial_module.serial_asyncio, "open_serial_connection", side_effect=OSError("no device")):
      with self.assertRaises(PipelineStop):
        await read_line(connection=connection, state=PipelineState(data=None), timeout=1)
      with self.assertRaises(PipelineStop):
        await write_bytes(connection=connection, state=PipelineState(data=b"x"), timeout=1)

  async def test_read_line_step_strips_the_line_ending(self):
    connection = SerialConnection("sensor", "COM1", 9600, 1)
    state = PipelineState(data=None)
    with mock.patch.object(serial_module.serial_asyncio, "open_serial_connection", return_value=(_reader(b"ready\r\n"), FakeWriter())):
      await read_line(connection=connection, state=state, timeout=1)
    self.assertEqual(state.data, "ready")

  def test_config_without_port_is_rejected(self):
    with self.assertRaises(ValueError):
      start_serial(_engine(), cast(ProjectStore, SimpleNamespace(config={"integrations": {"serial": {"connections": {"bad": {"baudrate": 9600}}}}})))

  def test_get_serial_returns_the_named_connection_or_fails_explicitly(self):
    connection = SerialConnection("meter", "COM1", 9600, 1)

    def app(integrations: dict) -> Any:
      return SimpleNamespace(ctx=SimpleNamespace(engine=SimpleNamespace(integrations=integrations)))

    started = app({"serial": SerialManager({"meter": connection})})
    self.assertIs(SerialManager.get_serial(started, "meter"), connection)
    with self.assertRaises(KeyError):
      SerialManager.get_serial(started, "other")
    with self.assertRaises(RuntimeError):
      SerialManager.get_serial(app({}), "meter")
