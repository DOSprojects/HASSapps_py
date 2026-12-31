"""MQTT steps: pipeline steps that publish to the MQTT broker.

Steps for pipelines that publish to the MQTT broker. Receiving needs no step: a message starts the handler of its topic.

Public API:

  - ``write_data(*, client, topic, state, retain=False, qos=0, timeout=10, stop_type=StopType.ERROR)``: publish the pipeline data to a topic
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import asyncio

# THIRD PARTY
import aiomqtt
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

# OWN MODULES
from .mqtt import MqttClient, publish


# =============================================================================
# PIPELINE STEPS
# =============================================================================
async def write_data(
  *,
  client: MqttClient,
  topic: str,
  state: PipelineState,
  retain: bool = False,
  qos: int = 0,
  timeout: float = 10,  # noqa: ASYNC109
  stop_type: StopType = StopType.ERROR,
) -> None:
  """Publish the pipeline data to a topic.

  The data is text or bytes; a number or bool is sent as its text. The step fails when the client is not connected.

  Args:
    client: Connected MQTT client.
    topic: Topic to publish to; wildcards are not allowed.
    state: Pipeline state whose data is published.
    retain: Ask the broker to keep the message.
    qos: Quality of service, 0, 1 or 2.
    timeout: Seconds to wait for the publish.
    stop_type: Stop type when the data cannot be published or the publish fails.

  Raises:
    PipelineStop: When the data type is invalid, the publish is rejected, fails or times out.
  """
  data = state.data
  if isinstance(data, str | bytes):
    payload = data
  elif isinstance(data, int | float | bool):
    payload = str(data)
  else:
    raise PipelineStop(f"write_data needs text, bytes, a number or a bool, got {data!r}", stop_type)
  try:
    await asyncio.wait_for(publish(client, topic, payload, retain=retain, qos=qos), timeout)
  except (RuntimeError, ValueError, OSError, TimeoutError, aiomqtt.MqttError) as error:
    raise PipelineStop(f"MQTT publish to {topic} failed: {error}", stop_type) from error
