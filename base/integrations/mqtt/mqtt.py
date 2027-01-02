"""MQTT: asynchronous MQTT integration.

The client maintains one reconnecting subscription loop, filters messages, and forwards accepted payloads to the engine.

Public API:

  - ``MqttClient``: the single reconnecting client that publishes accepted messages to the engine.

    - ``add_topic(name, *, topic, min_interval=0, accept=None)``: register a named subscription with optional validation and rate limiting
    - ``delete_topic(name)``: remove a named subscription; the broker subscription ends with its last registration
    - ``start()``: start the background reconnecting task
    - ``stop()``: stop the task and wait for completion
  - ``TrigMqtt``: a trigger that fires when a message arrives on a topic filter; it subscribes the filter on creation and removes it on cancel.
  - ``publish(client, topic, payload, *, retain=False, qos=0)``: publish a payload to a topic.
  - ``start_from_config(engine, store)``: create, register and start MQTT from the project configuration.

Settings:

  - ``client_user``, ``client_password``: the broker credentials (default empty).
  - ``client_id``: the MQTT client ID (default ``hassapps``).
  - ``retry``, ``retry_max``, ``retry_stable``: reconnect backoff in seconds (defaults 5.0, 60.0 and 30.0).
  - ``keep_alive``: keep-alive in seconds (default 30).
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio
import itertools
import re
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

import aiomqtt

# OWN MODULES
from core.backoff import Backoff
from core.engine import Engine
from core.project_store import ProjectStore
from core.triggers import TrigEvent
from core.utils_time import now_monotonic

# =============================================================================
# GLOBALS
# =============================================================================

Accept = Callable[[str, bytes], bool]
_TRIGGER_IDS = itertools.count(1)


@dataclass
# =============================================================================
# TYPES AND LOGICAL SECTIONS
# =============================================================================

class _Topic:
  """Subscription metadata and rate-limiting state.

  Attributes:
    name (str): Event name suffix.
    topic (str): MQTT topic filter.
    min_interval (float): Minimum seconds between accepted messages.
    accept (Accept | None): Optional predicate for the topic and raw payload.
  """

  name: str
  topic: str
  min_interval: float
  accept: Accept | None = None
  next_allowed: float = 0.0
  lock: asyncio.Lock | None = None


class MqttClient:
  """Single reconnecting MQTT client that publishes accepted messages to the engine."""

  def __init__(
    self,
    engine: Engine,
    host: str,
    port: int = 1883,
    *,
    user: str = "",
    password: str = "",
    client_id: str = "hassapps",
    retry: float = 5.0,
    retry_max: float = 60.0,
    retry_stable: float = 30.0,
    keep_alive: int = 30,
  ) -> None:
    """Initialize and validate this integration object.

    Args:
      engine: Runtime engine receiving events and health updates.
      host: Broker or server hostname.
      port: TCP port from 1 through 65535.
      user: Optional broker username.
      password: Optional broker password.
      client_id: MQTT client identifier.
      retry: Initial reconnect backoff in seconds.
      retry_max: Maximum reconnect backoff in seconds.
      retry_stable: Healthy duration before backoff reset, in seconds.
      keep_alive: MQTT keep-alive interval in seconds.

    Raises:
      ValueError: The host, port or keep-alive is invalid, or the retry values are negative or not ordered.
    """
    host = host.strip()
    host = re.sub(r"^[a-z]+://", "", host, flags=re.IGNORECASE).rstrip("/")
    if not host or port < 1 or port > 65535 or keep_alive <= 0:
      raise ValueError("MQTT requires valid host and port")
    if retry < 0 or retry_max < retry or retry_stable < 0:
      raise ValueError("MQTT retry values must be non-negative and ordered")
    self.engine = engine
    self.host = host
    self.port = port
    self.user = user
    self.password = password
    self.client_id = client_id
    self.retry = retry
    self.retry_max = retry_max
    self.retry_stable = retry_stable
    self.keep_alive = keep_alive
    self.connected = False
    self.running = False
    self.topics: dict[str, _Topic] = {}
    self._task: asyncio.Task[None] | None = None
    self._client: Any = None
    self._calls: set[asyncio.Task[Any]] = set()
    self.engine.link.expect("mqtt")

  def add_topic(
    self,
    name: str,
    *,
    topic: str,
    min_interval: float = 0,
    accept: Accept | None = None,
  ) -> None:
    """Register a named MQTT subscription with optional validation and rate limiting.

    Args:
      name: Unique device or subscription name.
      topic: MQTT topic or filter.
      min_interval: Minimum seconds between accepted messages; 0 accepts every message.
      accept: Optional predicate for the topic and raw payload; it runs in the receive loop, so keep it cheap.

    Raises:
      ValueError: The topic is empty, ``min_interval`` is negative, or the name is already registered.
    """
    if not topic or min_interval < 0:
      raise ValueError(f"MQTT topic {name} has invalid topic or min_interval")
    if name in self.topics:
      raise ValueError(f"MQTT topic {name} already registered")
    subscribed = self._is_subscribed(topic)
    self.topics[name] = _Topic(name, topic, min_interval, accept, lock=asyncio.Lock())
    if self.connected and self._client is not None and not subscribed:
      self._spawn(self._client.subscribe(topic), f"subscribe {topic} for {name}")

  def delete_topic(self, name: str) -> None:
    """Remove a named MQTT subscription; the broker subscription ends with its last registration.

    Args:
      name: Unique device or subscription name.
    """
    topic = self.topics.pop(name, None)
    if topic is not None and self.connected and self._client is not None and not self._is_subscribed(topic.topic):
      self._spawn(self._client.unsubscribe(topic.topic), f"unsubscribe {topic.topic} for {name}")

  def _spawn(self, call: Coroutine[Any, Any, Any], what: str) -> None:
    """Run a broker call in the background and log a failure instead of losing it.

    Args:
      call: Coroutine of the broker call.
      what: Short description for the log, for example ``subscribe topic``.
    """
    task = asyncio.create_task(call)
    self._calls.add(task)
    task.add_done_callback(lambda done: self._call_done(done, what))

  def _call_done(self, task: asyncio.Task[Any], what: str) -> None:
    """Drop a finished broker call and log its failure.

    Args:
      task: Finished task.
      what: Short description for the log.
    """
    self._calls.discard(task)
    if not task.cancelled() and task.exception() is not None:
      self.engine.integration_logger("mqtt").error("MQTT %s failed: %s", what, task.exception())

  def _is_subscribed(self, topic: str) -> bool:
    """Return whether a registration uses a filter.

    Args:
      topic: MQTT topic filter.

    Returns:
      bool: True when a registration uses the filter.
    """
    return any(registered.topic == topic for registered in self.topics.values())

  def start(self) -> None:
    """Start the background reconnecting MQTT task."""
    if self.running:
      raise RuntimeError("MQTT client already started")
    self.running = True
    self._task = asyncio.create_task(self._run())

  async def stop(self) -> None:
    """Stop the MQTT task and wait for completion."""
    self.running = False
    task, self._task = self._task, None
    if task is not None:
      # The receive loop never ends by itself, so cancel it; leaving the context manager closes the connection.
      task.cancel()
      try:
        await task
      except asyncio.CancelledError:
        pass

  async def _run(self) -> None:
    """Maintain the broker connection, subscriptions, health status, and reconnect backoff."""
    backoff = Backoff(self.retry, self.retry_max, self.retry_stable)
    while self.running:
      started = now_monotonic()
      try:
        kwargs: dict[str, Any] = {"hostname": self.host, "port": self.port, "identifier": self.client_id, "keepalive": self.keep_alive}
        if self.user:
          kwargs["username"] = self.user
          kwargs["password"] = self.password
        async with aiomqtt.Client(**kwargs) as client:
          self._client = client
          for filter_ in {topic.topic for topic in self.topics.values()}:
            await client.subscribe(filter_)
          self.connected = True
          self.engine.link.ok("mqtt")
          async for message in client.messages:
            await self._on_message(str(message.topic), bytes(message.payload))
      except asyncio.CancelledError:
        raise
      except Exception as error:  # pylint: disable=broad-exception-caught
        self.engine.integration_logger("mqtt").warning("MQTT connection failed: %s", error)
      finally:
        self.connected = False
        self._client = None
        if self.running:
          self.engine.link.fail("mqtt", "connection lost")
      if self.running:
        self.engine.link.reconnect("mqtt")
        await backoff.wait(now_monotonic() - started)

  async def _on_message(self, topic: str, payload: bytes) -> None:
    """Dispatch one MQTT message to matching subscriptions that accept it and whose minimum interval has elapsed.

    The validation runs before the interval check, so a rejected message does not use up the interval. The payload is decoded only for
    messages that pass.

    Args:
      topic: MQTT topic or filter.
      payload: Message payload bytes.
    """
    text: str | None = None
    for registered in tuple(self.topics.values()):
      if not _topic_matches(registered.topic, topic):
        continue
      try:
        if registered.accept is not None and not registered.accept(topic, payload):
          continue
        assert registered.lock is not None
        async with registered.lock:
          now = now_monotonic()
          if now < registered.next_allowed:
            continue
          registered.next_allowed = now + registered.min_interval
        if text is None:
          text = payload.decode("utf-8", errors="replace")
        self.engine.fire_event(f"mqtt_{registered.name}", {"topic": topic, "payload": text})
        self.engine.link.ok("mqtt")
      except Exception as error:  # pylint: disable=broad-exception-caught
        self.engine.integration_logger("mqtt").warning("MQTT message handling failed for %s: %s", topic, error)


@dataclass(frozen=True)
class TrigMqtt(TrigEvent):
  """Fire when a message arrives on an MQTT topic filter.

  Registering the trigger subscribes the filter; cancelling it removes the subscription. Create one instance per registration: the event
  name is generated and the callback receives ``{"topic": ..., "payload": ...}``.

  Attributes:
    name (str): Generated event name.
    topic (str): MQTT topic filter; ``+`` and a terminal ``#`` are allowed.
    min_interval (float): Minimum seconds between two accepted messages; unrelated to the repeat period ``interval`` of ``TrigEvery``.
    accept (Accept | None): Optional predicate for the topic and raw payload bytes; a message it rejects is dropped without using the
      minimum interval. It runs in the MQTT receive loop, so keep it cheap, for example a length check.
  """

  name: str = field(init=False, default="")
  topic: str = ""
  min_interval: float = 0
  accept: Accept | None = None

  def __post_init__(self) -> None:
    """Generate the event name and validate the filter and minimum interval.

    Raises:
      ValueError: The filter is empty or the minimum interval is negative.
    """
    if not self.topic or self.min_interval < 0:
      raise ValueError("TrigMqtt requires a topic and a non-negative min_interval")
    object.__setattr__(self, "name", f"mqtt_trig{next(_TRIGGER_IDS)}")

  def _client(self, app: Any) -> MqttClient | None:
    """Return the started MQTT client of the engine.

    Args:
      app: App that owns the trigger.

    Returns:
      MqttClient | None: The client, or None when MQTT is not started.
    """
    return app.ctx.engine.integrations.get("mqtt")

  def on_create(self, app: Any) -> None:
    """Subscribe the filter.

    Args:
      app: App that registers the trigger.

    Raises:
      RuntimeError: MQTT is not configured.
    """
    client = self._client(app)
    if client is None:
      raise RuntimeError("MQTT integration is not configured")
    client.add_topic(self.name.removeprefix("mqtt_"), topic=self.topic, min_interval=self.min_interval, accept=self.accept)

  def on_cancel(self, app: Any) -> None:
    """Remove the subscription; ignored when MQTT already stopped.

    Args:
      app: App that owns the trigger.
    """
    client = self._client(app)
    if client is not None:
      client.delete_topic(self.name.removeprefix("mqtt_"))


def _topic_matches(filter_: str, topic: str) -> bool:
  """Check whether an MQTT topic matches a filter containing `+` and terminal `#`.

  Args:
    filter_: MQTT subscription filter.
    topic: MQTT topic or filter.

  Returns:
    bool: True when the topic matches the filter.
  """
  filter_parts = filter_.split("/")
  topic_parts = topic.split("/")
  for index, part in enumerate(filter_parts):
    if part == "#":
      return index == len(filter_parts) - 1
    if index >= len(topic_parts) or (part != "+" and part != topic_parts[index]):
      return False
  return len(filter_parts) == len(topic_parts)


async def publish(client: MqttClient, topic: str, payload: str | bytes, *, retain: bool = False, qos: int = 0) -> None:
  """Publish device state and integration-specific attributes.

  Args:
    client: Client used for the operation.
    topic: MQTT topic or filter.
    payload: Message payload bytes.
    retain: Whether the broker retains the message.
    qos: MQTT quality-of-service level.

  Raises:
    ValueError: The topic is empty or holds a wildcard, or ``qos`` is not 0, 1 or 2.
    RuntimeError: MQTT is not connected.
  """
  if not topic or "+" in topic or "#" in topic:
    raise ValueError("MQTT publish topic must not contain wildcards")
  if qos not in (0, 1, 2):
    raise ValueError("MQTT qos must be 0, 1, or 2")
  if not client.connected or client._client is None:
    raise RuntimeError("MQTT is not connected")
  await client._client.publish(topic, payload, qos=qos, retain=retain)
  client.engine.link.ok("mqtt")


def start_from_config(engine: Engine, store: ProjectStore) -> MqttClient:
  """Create, register, and start MQTT from project configuration.

  Args:
    engine: Runtime engine receiving events and health updates.
    store: Project configuration and resolved secrets.

  Returns:
    MqttClient: The started client.

  Raises:
    ValueError: The ``integrations.mqtt`` section or one of its required keys is missing, or a value is invalid.
    RuntimeError: The MQTT integration is already started.
  """
  config = store.config.get("integrations", {}).get("mqtt")
  if not isinstance(config, dict):
    raise ValueError("Missing required configuration: [integrations.mqtt]")
  for key in ("client_host", "client_port", "retry", "retry_max", "retry_stable"):
    if key not in config:
      raise ValueError(f"Missing required configuration: [integrations.mqtt].{key}")
  client = MqttClient(
    engine,
    str(config["client_host"]),
    int(config["client_port"]),
    user=str(config.get("client_user", "")),
    password=str(config.get("client_password", "")),
    client_id=str(config.get("client_id", "hassapps")),
    retry=float(config.get("retry", 5.0)),
    retry_max=float(config.get("retry_max", 60.0)),
    retry_stable=float(config.get("retry_stable", 30.0)),
    keep_alive=int(config.get("keep_alive", 30)),
  )
  if "mqtt" in engine.integrations:
    raise RuntimeError("MQTT integration already started")
  engine.integrations["mqtt"] = client
  client.start()
  return client
