"""Actor ``device_commands``: carry out the actions of the last arbitrator.

Its one input is an arbitrator whose result has ``actions``, ``reason``, ``peak``, ``limit`` and ``active`` (for example ``peak_guard``). For every
action it fires the event ``<prefix>_<device>`` with the payload ``{device, verb, target_kw, loop, reason, ts}``; the device apps listen to it.
An action equal to the last one sent for its device is sent again only after ``resend`` seconds. It also writes the decision to the state
entity, ``<arbitrator>:<reason>`` with the actions as attributes.

Options: ``prefix`` (default ``energy_action``; empty sends no event, the actions are only logged), ``resend`` (seconds, default 900) and
``entity`` (default ``sensor.ems_balance_state``; empty writes no state)."""

from __future__ import annotations

from typing import Any

from ...rule import Rule


class DeviceCommands(Rule):
  """Send the actions of the last arbitrator to the devices."""

  OPTIONS = frozenset({"prefix", "resend", "entity"})
  commands = True

  def __init__(self, *args: Any, **kwargs: Any) -> None:
    """Create the rule.

    Raises:
      ValueError: The rule does not have exactly one input, or an option is invalid."""
    super().__init__(*args, **kwargs)
    if len(self.spec.input) != 1:
      raise ValueError(f"actors.{self.name}.input: needs exactly one input, the last arbitrator")
    prefix, resend, entity = self.options.get("prefix", "energy_action"), self.options.get("resend", 900), self.options.get("entity", "sensor.ems_balance_state")
    problems = [
      f"actors.{self.name}.options.{key}: must be text" for key, value in (("prefix", prefix), ("entity", entity)) if not isinstance(value, str)
    ]
    if isinstance(resend, bool) or not isinstance(resend, (int, float)) or resend < 0:
      problems.append(f"actors.{self.name}.options.resend: must be a number of seconds of at least 0")
    if problems:
      raise ValueError("; ".join(problems))
    self.prefix, self.resend, self.entity = prefix.strip(), float(resend), entity.strip()
    self.sent: dict[str, tuple[str, float, float]] = {}

  async def on_tick(self, data: dict[str, Any]) -> None:
    """Send the actions the throttle lets through, then write the decision state."""
    decision = self.read(self.spec.input[0])
    if decision is None:
      return
    for action in decision["actions"]:
      self._send(decision, action)
    if self.entity:
      attributes = {
        "actions": [{"device": a["device"], "verb": a["verb"], "target_kw": round(a["target"], 3)} for a in decision["actions"]],
        "peak": round(decision["peak"], 3),
        "limit": None if decision["limit"] is None else round(decision["limit"], 3),
        "active": decision["active"],
        "ts": int(self.at),
      }
      await self.hass.set_state(self.entity, f"{self.spec.input[0]}:{decision['reason']}", attributes=attributes)

  def _send(self, decision: dict[str, Any], action: dict[str, Any]) -> None:
    """Fire the event of one action, unless it repeats the last one sent within ``resend`` seconds."""
    device, target = action["device"], round(action["target"], 3)
    previous = self.sent.get(device)
    if previous and previous[:2] == (action["verb"], target) and self.at - previous[2] < self.resend:
      return
    payload = {"device": device, "verb": action["verb"], "target_kw": target, "loop": self.spec.input[0], "reason": decision["reason"], "ts": int(self.at)}
    self.sent[device] = (action["verb"], target, self.at)
    if self.prefix:
      self.ctx.engine.fire_event(f"{self.prefix}_{device}", payload)
    else:
      self.logger.info("%s: not sent: %s", self.name, payload)
