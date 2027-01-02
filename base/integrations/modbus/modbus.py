"""Modbus: async Modbus TCP client.

The client wraps ``pymodbus``. One lock per connection serializes requests, so a caller awaits its own answer. The wrapper adds bounded
retries, bounded reconnect backoff, and counters for link-health reporting.

Public API:

  - ``ModbusError``: a transport, protocol or device failure of a Modbus operation.
  - ``Status``: a snapshot of the connection health, with ``retry()`` (failed request attempts) and ``reconn()`` (reconnect cycles).
  - ``Connection``: a lazy async Modbus TCP connection with bounded retries and failure backoff.

    - ``close()``: close the active connection and release its socket
    - ``status()``: the connection status and retry counters
    - ``counters()``: the retry and reconnect totals
    - ``read_registers(function, first, last)``: read a validated range of registers
    - ``write_registers(address, values)``: write one or more holding registers
    - ``write_coil(address, value)``: write one coil value
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

# OWN MODULES
from core.utils_time import now_monotonic

# THIRD PARTY
from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException

_LOGGER = logging.getLogger("hassapps.modbus")

# =============================================================================
# TYPES AND LOGICAL SECTIONS
# =============================================================================


class ModbusError(RuntimeError):
  """Transport, protocol, or device failure reported by a Modbus operation.

  Attributes:
    repeated (bool): True when the previous request of the connection had failed too, so callers can log it once.
  """

  repeated: bool = False


@dataclass(frozen=True)
class Status:
  """Snapshot of Modbus connection health.

  Attributes:
    status (str): `up` when connected, otherwise `down`.
    n_retries (int): Failed request attempts.
    n_reconnect (int): Reconnect cycles.
  """

  status: str
  n_retries: int
  n_reconnect: int

  @property
  def retry(self) -> int:
    """Return the number of failed request attempts.

    Returns:
      int: Failed request attempts.
    """
    return self.n_retries

  @property
  def reconn(self) -> int:
    """Return the number of reconnect cycles.

    Returns:
      int: Reconnect cycles.
    """
    return self.n_reconnect


class Connection:
  """Lazy async Modbus TCP connection with bounded retries and failure backoff."""

  def __init__(
    self,
    host: str,
    port: int = 502,
    *,
    device_id: int = 1,
    timeout: float = 2,
    retries: int = 2,
    retry: float = 10,
    retry_max: float = 120,
    retry_stable: float = 0,
    retry_delay: float = 0,
    fail_after: int = 1,
    reconnect_each_request: bool = False,
    request_gap: float = 0,
  ) -> None:
    """Initialize and validate this integration object.

    Args:
      host: Modbus server hostname.
      port: TCP port from 1 through 65535.
      device_id: Modbus unit identifier from 0 through 255.
      timeout: Timeout of one request attempt in seconds.
      retries: Number of additional request attempts.
      retry: Initial reconnect backoff in seconds.
      retry_max: Maximum reconnect backoff in seconds.
      retry_stable: Healthy duration before backoff reset, in seconds.
      retry_delay: Delay between attempts in seconds.
      fail_after: Failures before backoff starts.
      reconnect_each_request: Close the socket after each request.
      request_gap: Minimum pause between the end of one request and the start of the next, in seconds.

    Raises:
      ValueError: The host, port, device, retry or backoff settings are invalid.
    """
    if not host or not 0 < port < 65536:
      raise ValueError("Modbus requires valid host and port")
    if not 0 <= device_id <= 255 or timeout <= 0 or retries < 0:
      raise ValueError("Invalid Modbus device or retry settings")
    if retry <= 0 or retry_max < retry or retry_delay < 0 or retry_stable < 0 or fail_after < 1 or request_gap < 0:
      raise ValueError("Invalid Modbus backoff settings")
    self.host = host
    self.port = port
    self.device_id = device_id
    self.timeout = timeout
    self.retries = retries
    self.retry = retry
    self.retry_max = retry_max
    self.retry_stable = retry_stable
    self.retry_delay = retry_delay
    self.fail_after = fail_after
    self.reconnect_each_request = reconnect_each_request
    self.request_gap = request_gap
    self.failing = False
    self._down = False
    self._last_end = 0.0
    self._client: AsyncModbusTcpClient | None = None
    self._lock = asyncio.Lock()
    self._retry_at = 0.0
    self._fails = 0
    self._backoff = retry
    self._up_since = 0.0
    self._n_retries = 0
    self._n_reconnect = 0

  def close(self) -> None:
    """Close the active connection and release its socket."""
    self._drop()

  def status(self) -> Status:
    """Return connection status and retry counters.

    Returns:
      Status: Snapshot of the connection health.
    """
    up = self._client is not None and self._client.connected
    return Status("up" if up else "down", self._n_retries, self._n_reconnect)

  def counters(self) -> dict[str, int]:
    """Return retry and reconnect totals.

    Returns:
      dict[str, int]: Totals under the keys ``retry`` and ``reconn``.
    """
    return {"retry": self._n_retries, "reconn": self._n_reconnect}

  async def read_registers(self, function: int, first: int, last: int) -> list[int]:
    """Read a validated range of Modbus registers.

    Args:
      function: Modbus function code, 3 (holding) or 4 (input).
      first: First register address.
      last: Inclusive last register address.

    Returns:
      list[int]: The register values in address order.

    Raises:
      ModbusError: On an invalid range, a transport failure, or a device error.
    """
    count = last - first + 1
    if function not in (3, 4) or not 1 <= count <= 125 or not 0 <= first <= 0xFFFF:
      raise ModbusError("invalid register range or function code")

    async def operation(client: AsyncModbusTcpClient) -> Any:
      """Read the register range with the holding or input function.

      Args:
        client: Connected Modbus client.

      Returns:
        Any: The response of the client.
      """
      read = client.read_holding_registers if function == 3 else client.read_input_registers
      return await read(first, count=count, device_id=self.device_id)

    response = await self._request(operation)
    registers = list(response.registers)
    if len(registers) != count:
      raise ModbusError("answer has the wrong length")
    return registers

  async def write_registers(self, address: int, values: int | list[int]) -> None:
    """Write one or more holding registers.

    Args:
      address: Modbus address.
      values: Register word or words to write.

    Raises:
      ModbusError: On invalid values, a transport failure, or a device error.
    """
    words = [values] if isinstance(values, int) else list(values)
    if not 0 <= address <= 0xFFFF or not 1 <= len(words) <= 123 or any(not 0 <= value <= 0xFFFF for value in words):
      raise ModbusError("invalid register write")

    async def operation(client: AsyncModbusTcpClient) -> Any:
      """Write one register or a block of registers.

      Args:
        client: Connected Modbus client.

      Returns:
        Any: The response of the client.
      """
      if len(words) == 1:
        return await client.write_register(address, words[0], device_id=self.device_id)
      return await client.write_registers(address, words, device_id=self.device_id)

    await self._request(operation)

  async def write_coil(self, address: int, value: bool) -> None:
    """Write one coil value.

    Args:
      address: Modbus address.
      value: Output state to apply.

    Raises:
      ModbusError: On an invalid address, a transport failure, or a device error.
    """
    if not 0 <= address <= 0xFFFF:
      raise ModbusError("invalid coil address")

    async def operation(client: AsyncModbusTcpClient) -> Any:
      """Write one coil.

      Args:
        client: Connected Modbus client.

      Returns:
        Any: The response of the client.
      """
      return await client.write_coil(address, value, device_id=self.device_id)

    await self._request(operation)

  async def _request(self, operation: Callable[[AsyncModbusTcpClient], Awaitable[Any]]) -> Any:
    """Run one operation with retries, recovery, and failure backoff.

    The lock is held for the whole request and is released on failure and cancellation.

    Args:
      operation: Coroutine function that sends one request with the connected client.

    Returns:
      Any: The response of the operation.

    Raises:
      ModbusError: Waiting for the connection timed out, a retry is still pending, or every attempt failed.
    """
    wait = (self.timeout * 2 + self.retry_delay) * (self.retries + 1)
    try:
      async with asyncio.timeout(wait):
        await self._lock.acquire()
    except TimeoutError as error:
      raise ModbusError("timed out waiting for the connection") from error
    try:
      if now_monotonic() < self._retry_at:
        raise ModbusError("waiting before the next connection attempt")
      pause = self._last_end + self.request_gap - now_monotonic()
      if pause > 0:
        await asyncio.sleep(pause)
      last: ModbusError | None = None
      for attempt in range(self.retries + 1):
        try:
          response = await self._attempt(operation)
        except ModbusError as error:
          last = error
          self._n_retries += 1
          self._drop()
          if attempt < self.retries and self.retry_delay:
            await asyncio.sleep(self.retry_delay)
          continue
        self._fails = 0
        if self._down:
          self._down = False
          _LOGGER.info("Modbus %s:%d is reachable again", self.host, self.port)
        if self.retry_stable == 0 or now_monotonic() - self._up_since >= self.retry_stable:
          self._backoff = self.retry
          self._up_since = 0
        if self.reconnect_each_request:
          self._drop()
        return response
      self._n_reconnect += 1
      self._fails += 1
      if not self._down:
        self._down = True
        _LOGGER.warning("Modbus %s:%d unreachable: %s; later failures are not logged until it recovers", self.host, self.port, last)
      if self._fails >= self.fail_after and not self.reconnect_each_request:
        self._retry_at = now_monotonic() + self._backoff
        self._backoff = min(self.retry_max, self._backoff * 2)
      raise last or ModbusError("Modbus request failed")
    except asyncio.CancelledError:
      self._drop()
      raise
    finally:
      self._last_end = now_monotonic()
      self._lock.release()

  async def _attempt(self, operation: Callable[[AsyncModbusTcpClient], Awaitable[Any]]) -> Any:
    """Connect on demand, send one request, and validate the answer.

    Args:
      operation: Coroutine function that sends one request with the connected client.

    Returns:
      Any: The validated response of the operation.

    Raises:
      ModbusError: The connection failed, the request timed out or failed, or the device answered with an error.
    """
    try:
      async with asyncio.timeout(self.timeout * 2):
        client = self._client
        if client is None:
          client = self._client = AsyncModbusTcpClient(
            self.host,
            port=self.port,
            timeout=self.timeout,
            retries=0,
            reconnect_delay=0,
          )
        if not client.connected:
          await client.connect()
        if not client.connected:
          raise ModbusError("Modbus connection failed")
        response = await operation(client)
    except TimeoutError as error:
      raise ModbusError("Modbus request timed out") from error
    except (ModbusException, OSError) as error:
      raise ModbusError(f"Modbus request failed: {error}") from error
    if response.isError():
      raise ModbusError(f"device error: {response}")
    return response

  def _drop(self) -> None:
    """Close and clear the active client."""
    client, self._client = self._client, None
    if client is not None:
      client.close()


# =============================================================================
# GLOBALS
# =============================================================================
