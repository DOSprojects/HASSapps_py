"""Energy controller application.

Publishes energy telemetry and quarter-hour peak predictions from Home Assistant entities.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

import time
from typing import Any

from core import App, AppConfig, TrigEvery, TrigState
from modules.energy import COMMANDS, EnergyModel, Settings, apply, command_for_entity, read_number, snapshot

# =============================================================================
# GLOBALS
# =============================================================================
ENERGY_TOPOLOGY: dict[str, Any] = {
  "grid": {
    "grid": {
      "datasource": {
        "power_in": "sensor.dsmr_power_cons",
        "power_out": "sensor.dsmr_power_prod",
        "energy_in": "sensor.dsmr_elek_cons",
        "energy_out": "sensor.dsmr_elek_prod",
        "tariff": "sensor.dsmr_elek_sw_tariff",
      },
      "qpeak": {
        "tstamp": "sensor.dsmr_tstamp",
        "energy": "energy_in",
        "power": "power_in",
        "predict": "sensor.ems_quart_grid_predict",
        "predict_prev": "sensor.ems_quart_grid_predict_prev",
        "run": "sensor.ems_quart_grid_run",
      },
    },
  },
  "inverter": {"solis": {"datasource": {"power_out": "sensor.solis_power_out", "power_in": "sensor.solis_power_in"}}},
  "solar": {
    "pv_achter": {"datasource": {"power_out": "sensor.pv1_power"}},
    "pv_zij": {"datasource": {"power_out": "sensor.pv2_power"}},
  },
  "battery": {
    "battery_1": {"datasource": {"power_in_out": "sensor.dsmr_power_bat_1", "cap_pct": "sensor.battery_soc_1"}},
    "battery_2": {"datasource": {"power_in_out": "sensor.dsmr_power_bat_2", "cap_pct": "sensor.battery_soc_2"}},
  },
  "home": {
    "total": {
      "datasource": {"power_in": "sensor.solis_home_power", "energy_in": "sensor.solis_home_energy_d"},
      "qpeak": {
        "tstamp": "time",
        "energy": "energy_in",
        "power": "power_in",
        "predict": "sensor.ems_quart_home_predict",
        "predict_prev": "sensor.ems_quart_home_predict_prev",
        "run": "sensor.ems_quart_home_run",
      },
    },
    "car": {"datasource": {"power_out": "sensor.ev_charger_power", "active": "binary_sensor.ev_connected"}},
    "washer": {"datasource": {"power_out": "sensor.washer_power", "active": "binary_sensor.washer_running"}},
  },
}


# =============================================================================
# APP CLASS
# =============================================================================
class AppEnergyController(App):
  """Publish energy telemetry and quarter-hour peak predictions."""

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      log_file="/applog/energy_controller.log",
      log_level="INFO",
      commands={"balance_state": "sensor.ems_balance_state"},
      settings={"topology": ENERGY_TOPOLOGY, "interval": 60, "offset": 1},
    )

  def initialize(self) -> None:
    """Register triggers and initialize per-application state and integrations."""
    self.ctx.state["settings"] = Settings()
    self.ctx.state["model"] = EnergyModel(self.ctx.config.settings["topology"])
    self.ctx.state["telemetry"] = {}
    for command in COMMANDS:
      self.add_handle(f"setting_{command.key}", TrigState(command.entity_id), on_energy_setting)
    settings = self.ctx.config.settings
    self.add_handle("quarter_peak", TrigEvery(settings["offset"], settings["interval"]), on_energy_quarter_peak)
    hass = _hass(self)
    for command in COMMANDS:
      state = hass.get_state(command.entity_id)
      if state is not None:
        _apply_setting(self, command.key, state.get("state"))


# =============================================================================
# CALLBACKS
# =============================================================================
def on_energy_setting(app: AppEnergyController, data: dict[str, Any]) -> None:
  """Handle the energy setting trigger and update application state or Home Assistant entities.

  Args:
  app (App): Application receiving the callback.
  data (dict[str, Any]): Trigger payload; fields depend on the event source.
  """
  command = command_for_entity(data.get("entity", ""))
  if command is not None:
    _apply_setting(app, command.key, data.get("new"))


def on_energy_quarter_peak(app: AppEnergyController, _: dict[str, Any]) -> None:
  """Handle the energy quarter peak trigger and update application state or Home Assistant entities.

  Args:
  app (App): Application receiving the callback.
  data (dict[str, Any]): Trigger payload; fields depend on the event source.
  """
  model: EnergyModel = app.ctx.state["model"]
  hass = _hass(app)
  values = snapshot(model.sensors, model.formulas, lambda entity: read_number(hass, entity))
  resolved = {key: values.get(key) for key in [*model.sensors, *model.formulas] if key in values}
  app.ctx.state["telemetry"] = model.telemetry(resolved)
  now = int(time.time())
  for device_id, peak in model.peaks.items():
    if peak.update(now, resolved):
      _publish_quarter_peak(hass, device_id, peak)


# =============================================================================
# HELPERS
# =============================================================================
def _apply_setting(app: AppEnergyController, key: str, raw: Any) -> None:
  """Validate and apply one energy setting value.

  Args:
    app (AppEnergyController): Application whose settings are updated.
    key (str): Settings attribute to update.
    raw (Any): Raw Home Assistant state value.
  """
  try:
    apply(app.ctx.state["settings"], key, raw)
    app.logger.info("Energy setting updated; key=%s value=%s", key, getattr(app.ctx.state["settings"], key))
  except (TypeError, ValueError) as error:
    app.logger.warning("Invalid energy setting ignored; key=%s raw=%s reason=%s", key, raw, error)


def _publish_quarter_peak(hass: Any, device_id: str, peak: Any) -> None:
  """Publish calculated quarter-hour peak sensors for one device.

  Args:
    hass (Any): Home Assistant client used to write states.
    device_id (str): Device identifier used in entity names.
    peak (Any): Peak model containing calculated values.
  """
  hass.set_state(f"sensor.ems_quart_{device_id}_pwr_mean", round(peak.power_mean, 2))
  hass.set_state(
    peak.out_run,
    round(peak.energy_run, 2),
    attributes={"idx": peak.idx, "ac": [round(value, 2) for value in peak.power_history_mean], "ap": [round(value, 2) for value in peak.power_history_pred]},
  )
  hass.set_state(
    peak.out_predict,
    round(peak.power_pred_pwr, 2),
    attributes={"l": round(peak.power_pred_lin, 2), "a": round(peak.power_pred_alt, 2)},
  )
  hass.set_state(
    peak.out_predict_prev,
    round(peak.power_prev_pred_pwr, 2),
    attributes={"l": round(peak.power_prev_pred_lin, 2), "a": round(peak.power_prev_pred_alt, 2)},
  )


def _hass(app: AppEnergyController) -> Any:
  """Return the configured Home Assistant client.

  Args:
  app (App): Application whose state contains the client.

  Returns:
  Any: Configured Home Assistant client.

  Raises:
  RuntimeError: If Home Assistant is not configured.
  """
  hass = app.ctx.state.get("hass")
  if hass is None:
    raise RuntimeError("Home Assistant integration is not configured")
  return hass
