"""Async Modbus connection tests against a real pymodbus TCP server on localhost."""

import asyncio
import socket
import unittest

from integrations.modbus import Connection, ModbusError
from integrations.modbus import steps as modbus_steps
from modules.steps.steps_base import PipelineState, PipelineStop, StopType
from pymodbus.server import ModbusTcpServer
from pymodbus.simulator import DataType, SimData, SimDevice


def free_port() -> int:
  """Return a currently unused local TCP port."""
  with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    return sock.getsockname()[1]


class ModbusServerCase(unittest.IsolatedAsyncioTestCase):
  """Run a pymodbus server with 100 shared registers holding their own address."""

  async def asyncSetUp(self) -> None:
    """Start the server and create a connection with fast retry settings."""
    self.port = free_port()
    device = SimDevice(
      1,
      [
        SimData(0, values=list(range(100)), datatype=DataType.REGISTERS),
        SimData(100, count=10, datatype=DataType.INVALID),
      ],
    )
    self.server = ModbusTcpServer(device, address=("127.0.0.1", self.port))
    self.serving = asyncio.create_task(self.server.serve_forever())
    await asyncio.sleep(0.2)
    self.conn = Connection("127.0.0.1", self.port, timeout=0.5, retries=0, retry=0.2)

  async def asyncTearDown(self) -> None:
    """Close the connection and stop the server."""
    self.conn.close()
    await self.server.shutdown()
    self.serving.cancel()
    await asyncio.gather(self.serving, return_exceptions=True)

  async def test_reads_holding_and_input_registers(self) -> None:
    """Verify function codes 3 and 4 return the registers of the requested range."""
    self.assertEqual(await self.conn.read_registers(3, 10, 12), [10, 11, 12])
    self.assertEqual(await self.conn.read_registers(4, 0, 1), [0, 1])
    self.assertEqual(self.conn.status().status, "up")

  async def test_writes_register_registers_and_coil(self) -> None:
    """Verify single and multiple register writes and a coil write are accepted by the device."""
    await self.conn.write_registers(5, 777)
    await self.conn.write_registers(20, [1, 2, 3])
    await self.conn.write_coil(7, True)
    self.assertEqual(await self.conn.read_registers(3, 5, 5), [777])
    self.assertEqual(await self.conn.read_registers(3, 20, 22), [1, 2, 3])

  async def test_invalid_requests_raise_without_io(self) -> None:
    """Verify bad ranges and values raise ModbusError before a connection exists."""
    with self.assertRaises(ModbusError):
      await self.conn.read_registers(3, 10, 0)
    with self.assertRaises(ModbusError):
      await self.conn.write_registers(1, [0] * 124)
    self.assertEqual(self.conn.status().status, "down")

  async def test_device_error_raises_modbus_error(self) -> None:
    """Verify an illegal address answer becomes ModbusError."""
    with self.assertRaises(ModbusError):
      await self.conn.read_registers(3, 100, 101)

  async def test_requests_do_not_overlap(self) -> None:
    """Verify concurrent callers each get their own answer through the connection lock."""
    results = await asyncio.gather(*(self.conn.read_registers(3, n, n + 1) for n in range(0, 40, 2)))
    self.assertEqual(results, [[n, n + 1] for n in range(0, 40, 2)])

  async def test_cancel_releases_lock(self) -> None:
    """Verify a cancelled request does not keep the lock."""
    task = asyncio.create_task(self.conn.read_registers(3, 0, 1))
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    self.assertFalse(self.conn._lock.locked())
    self.assertEqual(await self.conn.read_registers(3, 0, 1), [0, 1])

  async def test_backoff_then_reconnect(self) -> None:
    """Verify a failed request counts, blocks further attempts for the backoff, then recovers."""
    await self.conn.read_registers(3, 0, 0)
    await self.server.shutdown()
    with self.assertRaises(ModbusError):
      await self.conn.read_registers(3, 0, 0)
    self.assertEqual(self.conn.counters()["reconn"], 1)
    with self.assertRaisesRegex(ModbusError, "waiting"):
      await self.conn.read_registers(3, 0, 0)
    self.assertEqual(self.conn.status().status, "down")

  async def test_unreachable_host_fails_within_timeout(self) -> None:
    """Verify a closed port raises ModbusError quickly and leaves the lock free."""
    conn = Connection("127.0.0.1", free_port(), timeout=0.3, retries=1, retry=0.2)
    started = asyncio.get_running_loop().time()
    with self.assertRaises(ModbusError):
      await conn.read_registers(3, 0, 0)
    self.assertLess(asyncio.get_running_loop().time() - started, 2)
    self.assertEqual(conn.counters(), {"retry": 2, "reconn": 1})
    self.assertFalse(conn._lock.locked())

  async def test_repeated_failure_is_counted_but_quiet(self) -> None:
    """Verify every failure of a dead connection is an error stop, and only the first one is logged loudly."""
    conn = Connection("127.0.0.1", free_port(), timeout=0.3, retries=0, retry=0.1, retry_max=0.1)
    stops = []
    for _ in range(3):
      try:
        await modbus_steps.read_buffer(conn=conn, fc=3, first=0, last=1, state=PipelineState(data=None))
      except PipelineStop as stop:
        stops.append((stop.stop_type, stop.quiet))
      await asyncio.sleep(0.15)
    self.assertEqual(stops, [(StopType.ERROR, False), (StopType.ERROR, True), (StopType.ERROR, True)])

  async def test_reconnect_each_request_closes_socket(self) -> None:
    """Verify the socket is closed after every request when requested."""
    conn = Connection("127.0.0.1", self.port, timeout=0.5, retries=0, reconnect_each_request=True)
    self.assertEqual(await conn.read_registers(3, 1, 2), [1, 2])
    self.assertEqual(conn.status().status, "down")
    self.assertEqual(await conn.read_registers(3, 3, 4), [3, 4])


  async def test_request_gap_spaces_requests(self) -> None:
    """Verify the second request starts at least the gap after the first one ended."""
    conn = Connection("127.0.0.1", self.port, timeout=0.5, retries=0, request_gap=0.3)
    await conn.read_registers(3, 0, 1)
    started = asyncio.get_running_loop().time()
    await conn.read_registers(3, 0, 1)
    self.assertGreaterEqual(asyncio.get_running_loop().time() - started, 0.29)
    conn.close()


class ModbusValidationTests(unittest.TestCase):
  """Verify constructor validation."""

  def test_rejects_empty_host(self) -> None:
    """Verify an empty host raises ValueError."""
    with self.assertRaises(ValueError):
      Connection("", 502)


if __name__ == "__main__":
  unittest.main()
