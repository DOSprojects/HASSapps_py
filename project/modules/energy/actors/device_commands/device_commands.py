"""Actor ``device_commands``: carry out the actions of the last arbitrator.

Its one input is an arbitrator whose result has ``actions``, ``reason``, ``peak``, ``limit`` and ``active`` (for example ``peak_guard``). For every
action it fires the event ``<prefix>_<device>`` with the payload ``{device, verb, target_kw, loop, reason, ts}``; the device apps listen to it.
An action equal to the last one sent for its device is sent again only after ``resend`` seconds. It also writes the decision to the state
entity, ``<arbitrator>:<reason>`` with the actions as attributes.

Options: ``prefix`` (default ``energy_action``; empty sends no event, the actions are only logged), ``resend`` (seconds, default 900) and
``entity`` (default ``sensor.ems_balance_state``; empty writes no state)."""

from __future__ import annotations

from typing import Any, ClassVar

# OWN MODULES
from core import AppContext

from ...config import RuleConfig
from ...model import EnergyModel
from ...rule import PipelineState, Rule
from ...store import ResultStore


class DeviceCommands(Rule):
  """Send the actions of the last arbitrator to the devices.

  Attributes:
    _OPTIONS: Option keys the rule accepts.
    commands: True because this actor commands devices.
    _prefix: Event name prefix.
    _resend: Minimum interval before repeating an action.
    _entity: Decision state entity, or empty when disabled.
    _sent: Last sent action and timestamp by device.

  """

  _OPTIONS: ClassVar[frozenset[str]] = frozenset({"prefix", "resend", "entity"})
  commands: ClassVar[bool] = True

  def __init__(self, config: RuleConfig, tick_seconds: float, model: EnergyModel, ctx: AppContext, store: ResultStore) -> None:
    """Create the rule.

    Args:
      config: The configuration of this rule.
      tick_seconds: Period of the base tick.
      model: The shared topology model.
      ctx: Context of the controller app.
      store: The shared result store.

    Raises:
      ValueError: The rule does not have exactly one input, or an option is invalid."""
    super().__init__(config, tick_seconds, model, ctx, store)
    if len(self.config.input) != 1:
      raise ValueError(f"actors.{self.name}.input: needs exactly one input, the last arbitrator")
    prefix = self._options.get("prefix", "energy_action")
    resend = self._options.get("resend", 900)
    entity = self._options.get("entity", "sensor.ems_balance_state")
    problems = [
      f"actors.{self.name}.options.{key}: must be text" for key, value in (("prefix", prefix), ("entity", entity)) if not isinstance(value, str)
    ]
    if isinstance(resend, bool) or not isinstance(resend, (int, float)) or resend < 0:
      problems.append(f"actors.{self.name}.options.resend: must be a number of seconds of at least 0")
    if problems:
      raise ValueError("; ".join(problems))
    self._prefix, self._resend, self._entity = prefix.strip(), float(resend), entity.strip()
    self._sent: dict[str, tuple[str, float, float]] = {}

  async def _run(self, state: PipelineState) -> None:
    """Send the actions the throttle lets through, then write the decision state.

    Args:
      state: Run state of the tick, shared with the other rules.

    Raises:
      PipelineStop: The decision has no current result.
      BaseException: Writing the decision state fails."""
    (decision,) = self._read_inputs_or_stop(self.config.input[0])
    for action in decision["actions"]:
      self._send(decision, action)
    if self._entity:
      attributes = {
        "actions": [{"device": a["device"], "verb": a["verb"], "target_kw": round(a["target"], 3)} for a in decision["actions"]],
        "peak": round(decision["peak"], 3),
        "limit": None if decision["limit"] is None else round(decision["limit"], 3),
        "active": decision["active"],
        "ts": int(self._at),
      }
      if self.config.observe:
        self._logger.info("%s: observe: set_state %s %s %s", self.name, self._entity, f"{self.config.input[0]}:{decision['reason']}", attributes)
      else:
        await self.ctx.state["hass"].set_state(self._entity, f"{self.config.input[0]}:{decision['reason']}", attributes=attributes)

  def _send(self, decision: dict[str, Any], action: dict[str, Any]) -> None:
    """Fire the event of one action, unless it repeats the last one sent within ``resend`` seconds.

    Args:
      decision: Arbitrator decision containing the reason and input name.
      action: Device action to send."""
    device, target = action["device"], round(action["target"], 3)
    previous = self._sent.get(device)
    if previous and previous[:2] == (action["verb"], target) and self._at - previous[2] < self._resend:
      return
    payload = {"device": device, "verb": action["verb"], "target_kw": target, "loop": self.config.input[0], "reason": decision["reason"], "ts": int(self._at)}
    self._sent[device] = (action["verb"], target, self._at)
    if not self._prefix:
      self._logger.info("%s: not sent: %s", self.name, payload)
    elif self.config.observe:
      self._logger.info("%s: observe: event %s_%s %s", self.name, self._prefix, device, payload)
    else:
      self.ctx.engine.fire_event(f"{self._prefix}_{device}", payload)
