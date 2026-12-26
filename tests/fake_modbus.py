"""Fake Modbus TCP device for tests.

Holding and input registers live in ``regs``; writes land in ``regs`` and ``writes``. ``behavior`` is ``ok``, ``drop`` (close without answer),
``silent`` (no answer), ``exception`` (device exception) or ``stale`` (an extra answer with another transaction identifier first).
"""

import logging
import socket
import struct
import threading
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from core.utils_time import LocalTime


class FakeModbus:
  """Serve Modbus TCP requests on a local port from a register dictionary."""

  def __init__(self, regs: dict[int, int] | None = None) -> None:
    """Start listening on an ephemeral local port.

    Args:
      regs (dict[int, int] | None): Initial register values by address; missing registers read as zero.
    """
    self.regs: dict[int, int] = regs if regs is not None else {}
    self.behavior = "ok"
    self.writes: list[tuple[int, list[int]]] = []
    self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    self._server.bind(("127.0.0.1", 0))
    self._server.listen()
    self.port: int = self._server.getsockname()[1]
    self._clients: list[socket.socket] = []
    self._thread = threading.Thread(target=self._accept, daemon=True)
    self._thread.start()

  def close(self) -> None:
    """Stop accepting and close every client socket."""
    self._server.close()
    for client in self._clients:
      try:
        client.shutdown(socket.SHUT_RDWR)
      except OSError:
        pass
      client.close()

  def _accept(self) -> None:
    """Accept clients until the server socket is closed."""
    while True:
      try:
        client, _ = self._server.accept()
      except OSError:
        return
      self._clients.append(client)
      threading.Thread(target=self._serve, args=(client,), daemon=True).start()

  @staticmethod
  def _read(client: socket.socket, size: int) -> bytes:
    """Read exactly ``size`` bytes or return what arrived before the connection closed.

    Args:
      client (socket.socket): Client socket.
      size (int): Number of bytes wanted.

    Returns:
      bytes: The bytes read.
    """
    data = b""
    while len(data) < size:
      chunk = client.recv(size - len(data))
      if not chunk:
        break
      data += chunk
    return data

  def _serve(self, client: socket.socket) -> None:
    """Answer the requests of one client.

    Args:
      client (socket.socket): Connected client socket.
    """
    try:
      while True:
        head = self._read(client, 7)
        if len(head) != 7:
          return
        length = (head[4] << 8) | head[5]
        pdu = self._read(client, length - 1)
        mode = self.behavior
        if mode == "drop":
          client.close()
          return
        if mode == "silent":
          continue
        response = self._response(pdu, mode)
        if mode == "stale":
          client.sendall(bytes([head[0] ^ 0x80, head[1], 0, 0]) + struct.pack(">H", len(response) + 1) + head[6:7] + response)
        client.sendall(head[:4] + struct.pack(">H", len(response) + 1) + head[6:7] + response)
    except OSError:
      return

  def _response(self, pdu: bytes, mode: str) -> bytes:
    """Build the response PDU of a request and apply writes.

    Args:
      pdu (bytes): Request PDU.
      mode (str): Behavior mode.

    Returns:
      bytes: Response PDU.
    """
    function = pdu[0]
    if mode == "exception":
      return bytes([function | 0x80, 2])
    address, count = struct.unpack(">HH", pdu[1:5])
    if function in (3, 4):
      values = [self.regs.get(address + index, 0) for index in range(count)]
      return bytes([function, 2 * count]) + b"".join(value.to_bytes(2, "big") for value in values)
    if function == 6:
      self.regs[address] = count
      self.writes.append((address, [count]))
      return pdu
    values = [(pdu[6 + 2 * index] << 8) | pdu[7 + 2 * index] for index in range(count)]
    for index, value in enumerate(values):
      self.regs[address + index] = value
    self.writes.append((address, values))
    return bytes([16]) + pdu[1:5]


class FakeHass:
  """Record the states published by an application."""
  entity_domains = "*"

  def __init__(self) -> None:
    """Start without states."""
    self.states: dict[str, Any] = {}

  def set_state(self, entity: str, value: Any, **_: Any) -> None:
    """Record one entity state.

    Args:
      entity (str): Home Assistant entity identifier.
      value (Any): State value.
    """
    self.states[entity] = value


def load_app_module(name: str) -> ModuleType:
  """Load a Modbus application module from the project apps directory.

  Args:
    name (str): Application module name without its ``.py`` suffix.

  Returns:
    ModuleType: Loaded module.
  """
  path = Path(__file__).parents[1] / "project" / "apps" / "a_modbus" / f"{name}.py"
  spec = spec_from_file_location(name, path)
  assert spec and spec.loader
  module = module_from_spec(spec)
  spec.loader.exec_module(module)
  return module


def make_app(module: ModuleType, app_class: str, conn: Any, hass: FakeHass) -> Any:
  """Create an application with a minimal context, a Modbus connection and a fake Home Assistant client.

  Args:
    module (ModuleType): Module that defines the application class.
    app_class (str): Name of the application class.
    conn (Any): Modbus connection to place in the application state.
    hass (FakeHass): Fake Home Assistant client.

  Returns:
    Any: Application instance.
  """
  cls = getattr(module, app_class)
  context = SimpleNamespace(
    name=app_class,
    config=cls.app_config(),
    store=SimpleNamespace(local_time=LocalTime(ZoneInfo("Europe/Brussels"))),
    state={"modbus": conn, "hass": hass},
    logger=logging.getLogger(f"test.{app_class}"),
  )
  return cls(context)
