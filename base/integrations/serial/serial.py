"""Serial: open named serial ports and give applications asynchronous byte and line I/O.

The integration creates the connections under ``integrations.serial.connections``. A port opens on first use, not
at startup, so a missing device does not stop the runtime. A failed operation closes the port; the next call opens it again.

Public API:

  - ``SerialError``: a port could not be opened, written or read.
  - ``SerialConnection``: one serial port with lazy opening and one operation at a time.

    - ``write(data, *, timeout)``: write bytes and wait until they are handed to the port
    - ``read_line(*, timeout)``: read up to and including the next newline
    - ``close()``: close the port if it is open
  - ``SerialManager``: holds the configured connections by name.

    - ``get_serial(app, name)``: the configured connection for an application
    - ``stop()``: close every open port
  - ``start_from_config(engine, store)``: create the connections under ``integrations.serial.connections``.

Settings:

  - ``port``: the device, required.
  - ``baudrate``: the speed (default 9600).
  - ``bytesize``: 5, 6, 7 or 8 (default 8).
  - ``parity``: ``N``, ``E``, ``O``, ``M`` or ``S`` (default ``N``).
  - ``stopbits``: 1, 1.5 or 2 (default 1).
  - ``open_timeout``: seconds allowed to open the port (default 5.0).

Behavior:

  - A port opens on first use, so a missing device does not stop the runtime.
  - A failed operation closes the port; the next call opens it again.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

# THIRD PARTY
import serial_asyncio

# OWN MODULES
from core import Engine, ProjectStore

# =============================================================================
# GLOBALS
# =============================================================================
DEFAULT_BAUDRATE = 9600
DEFAULT_BYTESIZE = 8
DEFAULT_PARITY = "N"
DEFAULT_STOPBITS = 1
DEFAULT_OPEN_TIMEOUT = 5.0
BYTESIZES = (5, 6, 7, 8)
PARITIES = ("N", "E", "O", "M", "S")
STOPBITS = (1, 1.5, 2)
_LOGGER = logging.getLogger(__name__)


# =============================================================================
# TYPES
# =============================================================================
class SerialError(Exception):
  """A serial port could not be opened, written or read."""


# =============================================================================
# CONNECTION
# =============================================================================
class SerialConnection:
  """One serial port with lazy opening and one operation at a time.

  Attributes:
    name (str): Connection name from the configuration.
    port (str): Device path.
    baudrate (int): Line speed in bits per second.
    open_timeout (float): Seconds to wait for the port to open.
    bytesize (int): Data bits per character, 5 to 8.
    parity (str): ``N`` none, ``E`` even, ``O`` odd, ``M`` mark or ``S`` space.
    stopbits (float): Stop bits: 1, 1.5 or 2.
  """

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Class initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  def __init__(
    self,
    name: str,
    port: str,
    baudrate: int,
    open_timeout: float,
    *,
    bytesize: int = DEFAULT_BYTESIZE,
    parity: str = DEFAULT_PARITY,
    stopbits: float = DEFAULT_STOPBITS,
    engine: Engine | None = None,
  ) -> None:
    """Create a serial connection without opening the port.

    Args:
      name (str): Connection name from the configuration, used in errors.
      port (str): Device path, for example ``COM3`` or ``/dev/ttyUSB0``.
      baudrate (int): Line speed in bits per second.
      open_timeout (float): Seconds to wait for the port to open.
      bytesize (int): Data bits per character, 5 to 8.
      parity (str): ``N``, ``E``, ``O``, ``M`` or ``S``.
      stopbits (float): 1, 1.5 or 2.
      engine (Engine | None): Engine that receives the health of the link `serial:<name>`; no reporting when omitted.
    """
    self.name = name
    self._engine = engine
    self.port = port
    self.baudrate = baudrate
    self.open_timeout = open_timeout
    self.bytesize = bytesize
    self.parity = parity
    self.stopbits = stopbits
    self._lock = asyncio.Lock()
    self._reader: asyncio.StreamReader | None = None
    self._writer: asyncio.StreamWriter | None = None

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  async def write(self, data: bytes, *, timeout: float) -> None:  # noqa: ASYNC109
    """Write bytes and wait until they are handed to the port.

    Args:
      data (bytes): Bytes to send.
      timeout (float): Seconds to wait for the port and the write to finish.

    Raises:
      SerialError: The port cannot be opened, or the write fails or times out.
    """
    async with self._lock:
      try:
        _, writer = await self._ensure_open(timeout)
        writer.write(data)
        await asyncio.wait_for(writer.drain(), timeout)
        self._report("ok")
      except (OSError, TimeoutError) as error:
        await self._close_port()
        self._report("fail", str(error) or type(error).__name__)
        raise SerialError(f"write to {self.name} failed: {error or type(error).__name__}") from error

  async def read_line(self, *, timeout: float) -> bytes:  # noqa: ASYNC109
    """Read up to and including the next newline.

    Args:
      timeout (float): Seconds to wait for a full line.

    Returns:
      bytes: The line including its newline.

    Raises:
      SerialError: The port cannot be opened, the line is missing or too long, or the read times out.
    """
    async with self._lock:
      try:
        reader, _ = await self._ensure_open(timeout)
        line = await asyncio.wait_for(reader.readuntil(b"\n"), timeout)
        self._report("ok")
        return line
      except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as error:
        await self._close_port()
        self._report("fail", str(error) or type(error).__name__)
        raise SerialError(f"read from {self.name} failed: {error or type(error).__name__}") from error

  async def close(self) -> None:
    """Close the port if it is open."""
    async with self._lock:
      await self._close_port()

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  async def _ensure_open(self, timeout: float) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:  # noqa: ASYNC109
    """Open the port when needed.

    Args:
      timeout (float): Caller timeout; the open waits for the smaller of this and ``open_timeout``.

    Returns:
      tuple[asyncio.StreamReader, asyncio.StreamWriter]: Reader and writer of the open port.
    """
    if self._reader is None or self._writer is None:
      self._reader, self._writer = await asyncio.wait_for(
        serial_asyncio.open_serial_connection(
          url=self.port, baudrate=self.baudrate, bytesize=self.bytesize, parity=self.parity, stopbits=self.stopbits
        ),
        min(timeout, self.open_timeout),
      )
      _LOGGER.info("serial connection %s opened on %s", self.name, self.port)
    return self._reader, self._writer

  def _report(self, event: str, message: str = "") -> None:
    """Report `ok` or `fail` for the health link `serial:<name>`."""
    if self._engine is not None:
      self._engine.link_event(f"serial:{self.name}", event, message[:300])

  async def _close_port(self) -> None:
    """Close the writer and forget the streams; errors while closing are logged, not raised."""
    writer = self._writer
    self._reader = None
    self._writer = None
    if writer is None:
      return
    try:
      writer.close()
      await writer.wait_closed()
    except OSError as error:
      _LOGGER.warning("serial connection %s did not close cleanly: %s", self.name, error)


# =============================================================================
# MANAGER
# =============================================================================
class SerialManager:
  """Hold the configured serial connections by name.

  Attributes:
    connections (dict[str, SerialConnection]): Connections keyed by the configured name.
  """

  def __init__(self, connections: dict[str, SerialConnection]) -> None:
    """Keep the connections for lookup and shutdown.

    Args:
      connections (dict[str, SerialConnection]): Connections keyed by the configured name.
    """
    self.connections = connections

  async def stop(self) -> None:
    """Close every open port."""
    for connection in self.connections.values():
      await connection.close()

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  @classmethod
  def get_serial(cls, app: Any, name: str) -> SerialConnection:
    """Return a configured serial connection for an application.

    Args:
      app (Any): Application whose engine holds the started serial integration.
      name (str): Connection name from ``integrations.serial.connections``.

    Returns:
      SerialConnection: The configured connection.

    Raises:
      RuntimeError: The serial integration did not start.
      KeyError: No connection with this name is configured.
    """
    manager = app.ctx.engine.integrations.get("serial")
    if manager is None:
      raise RuntimeError("serial integration is not started")
    return manager.connections[name]


# =============================================================================
# START
# =============================================================================
def start_from_config(engine: Engine, store: ProjectStore) -> None:
  """Create the connections under ``integrations.serial.connections``; ports open on first use.

  Args:
    engine (Engine): Engine that receives the connection manager.
    store (ProjectStore): Project configuration with the optional ``connections`` mapping.

  Raises:
    ValueError: A connection is not a mapping, has no ``port``, has a non-positive ``baudrate`` or ``open_timeout``, or an invalid ``bytesize``,
      ``parity`` or ``stopbits``.
  """
  config = store.config.get("integrations", {}).get("serial") or {}
  connections = config.get("connections") or {}
  opened: dict[str, SerialConnection] = {}
  for name, options in connections.items():
    if not isinstance(options, Mapping):
      raise ValueError(f"serial connection {name} must be a mapping")
    port = options.get("port")
    if not port:
      raise ValueError(f"serial connection {name} needs a port")
    baudrate = int(options.get("baudrate", DEFAULT_BAUDRATE))
    open_timeout = float(options.get("open_timeout", DEFAULT_OPEN_TIMEOUT))
    if baudrate <= 0 or open_timeout <= 0:
      raise ValueError(f"serial connection {name} needs a positive baudrate and open_timeout")
    bytesize = int(options.get("bytesize", DEFAULT_BYTESIZE))
    parity = str(options.get("parity", DEFAULT_PARITY)).upper()
    stopbits = float(options.get("stopbits", DEFAULT_STOPBITS))
    if bytesize not in BYTESIZES or parity not in PARITIES or stopbits not in STOPBITS:
      raise ValueError(f"serial connection {name} needs bytesize 5-8, parity N/E/O/M/S and stopbits 1, 1.5 or 2")
    opened[name] = SerialConnection(name, str(port), baudrate, open_timeout, bytesize=bytesize, parity=parity, stopbits=stopbits, engine=engine)
    engine.link_expect(f"serial:{name}")
  engine.integrations["serial"] = SerialManager(opened)
