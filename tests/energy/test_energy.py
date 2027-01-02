"""Tests of the energy settings."""

from __future__ import annotations

import asyncio
import datetime
import logging
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, ClassVar
from unittest import mock

import yaml
from core import AppConfig, AppContext, ProjectStore
from energy.model.config import Config
from energy.model.model import EnergyModel
from energy.registry import COMMANDING
from energy.registry import REGISTRY as LIVE
from energy.result_store import ResultStore
from energy.rule import Rule
from energy.rule_1_calculators.solar_forecast.array_forecast import SolarPlant
from energy.rule_1_calculators.solar_forecast.cloud_forecast import SolarForecast
from energy.rule_3_actors.result_log.result_log import append_line
from energy.sequencer import Sequencer
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

TOPOLOGY = {"grid": {"grid": {"datasource": {"power_in": "sensor.dsmr_power_cons"}}}}
KNOWN = {"calculators": {"measurements", "peak", "forecast"}, "arbitrators": {"log", "limit"}, "actors": {"hass", "relay"}}


def result_of(sequencer: Sequencer, quantity: str) -> Any:
  """Return the stored result of a quantity from the result store in the app state."""
  return sequencer.rules[0].ctx.state["results"].get(quantity)


def with_required(sections: dict[str, Any]) -> dict[str, Any]:
  """Give every rule the keys the settings file must state: `provides` (its instance name), `mode` (on) and `n_ticks` (1) unless it has `n_seconds`."""
  def complete(name: str, raw: Any) -> Any:
    if not isinstance(raw, dict):
      return raw
    timing = {} if "n_seconds" in raw else {"n_ticks": 1}
    return {"provides": name, "mode": "on", **timing, **raw}

  return {
    role: {name: complete(name, raw) for name, raw in rules.items()} if role in ("calculators", "arbitrators", "actors") and isinstance(rules, dict) else rules
    for role, rules in sections.items()
  }


def settings(**sections: Any) -> dict[str, Any]:
  """Return valid base settings with the given sections replaced or added."""
  base: dict[str, Any] = {
    "settings": {"tick_seconds": 5},
    "topology": TOPOLOGY,
    "calculators": {"measurements": {}, "peak": {"input": ["measurements"], "settings": {"slow": 1}}},
    "arbitrators": {"log": {"input": ["peak"]}},
    "actors": {"hass": {"input": ["log"], "n_ticks": 12}},
  }
  base.update(sections)
  return with_required(base)


class ConfigTests(unittest.TestCase):
  """Reading and validating the settings."""

  def test_valid_settings_give_rules_in_running_order(self) -> None:
    config = Config.parse(settings(), KNOWN)
    self.assertEqual(config.tick_seconds, 5.0)
    self.assertEqual([rule_config.name for rule_config in config.rules], ["measurements", "peak", "log", "hass"])
    peak = config.section("calculators")[1]
    self.assertEqual((peak.rule, peak.n_ticks, peak.n_seconds, peak.input, peak.settings), ("peak", 1, None, ("measurements",), {"slow": 1}))
    self.assertEqual(config.section("actors")[0].n_ticks, 12)

  def test_running_order_follows_the_inputs_not_the_yaml_order(self) -> None:
    config = Config.parse(settings(calculators={"peak": {"input": ["measurements"]}, "measurements": {}}), KNOWN)
    self.assertEqual([rule_config.name for rule_config in config.section("calculators")], ["measurements", "peak"])

  def test_rule_defaults_to_the_name_and_allows_several_instances(self) -> None:
    config = Config.parse(settings(calculators={"peak_a": {"rule": "peak"}, "peak_b": {"rule": "peak"}}, arbitrators={}, actors={}), KNOWN)
    self.assertEqual([rule_config.rule for rule_config in config.rules], ["peak", "peak"])

  def test_a_free_timed_calculator_has_no_ticks(self) -> None:
    config = Config.parse(settings(calculators={"forecast": {"n_seconds": 900}}, arbitrators={}, actors={}), KNOWN)
    self.assertEqual((config.rules[0].n_ticks, config.rules[0].n_seconds), (None, 900.0))

  def test_mode_and_one_timing_key_are_required(self) -> None:
    bad = {"settings": {"tick_seconds": 5}, "topology": TOPOLOGY, "calculators": {"measurements": {"provides": "measurements"}}}
    with self.assertRaises(ValueError) as caught:
      Config.parse(bad, KNOWN)
    self.assertIn("calculators.measurements.mode: required", str(caught.exception))
    self.assertIn("calculators.measurements: needs one of n_ticks or n_seconds", str(caught.exception))

  def test_mode_off_skips_the_rule_and_accepts_the_yaml_boolean(self) -> None:
    config = Config.parse(settings(actors={"hass": {"mode": "off"}, "relay": {"mode": True}}), KNOWN)
    self.assertEqual([rule_config.name for rule_config in config.section("actors")], ["relay"])

  def test_a_quantity_listed_twice_in_the_input_is_rejected(self) -> None:
    with self.assertRaisesRegex(ValueError, "input: a quantity is listed twice"):
      Config.parse(settings(calculators={"measurements": {}, "peak": {"input": ["measurements", "measurements"]}}), KNOWN)

  def test_observe_is_only_for_actors(self) -> None:
    config = Config.parse(settings(actors={"hass": {"mode": "observe"}}), KNOWN)
    self.assertTrue(config.section("actors")[0].observe)
    with self.assertRaisesRegex(ValueError, "calculators.peak.mode: must be on or off"):
      Config.parse(settings(calculators={"measurements": {}, "peak": {"mode": "observe", "input": ["measurements"]}}), KNOWN)

  def test_a_switched_off_rule_is_not_checked_against_the_registry(self) -> None:
    config = Config.parse(settings(actors={"gone": {"mode": "off"}}), KNOWN)
    self.assertEqual(config.section("actors"), ())

  def test_missing_sections_are_empty(self) -> None:
    config = Config.parse({"settings": {"tick_seconds": 1}, "topology": TOPOLOGY}, KNOWN)
    self.assertEqual(config.rules, ())

  def test_the_topology_goes_to_the_model(self) -> None:
    model = EnergyModel(Config.parse(settings(), KNOWN).topology)
    model.validate()
    self.assertEqual(list(model.devices), ["grid"])

  def test_datasource_is_not_cumulative_unless_declared(self) -> None:
    model = EnergyModel({"home": {"total": {"datasource": {"power_in": "sensor.p", "energy_in": {"entity": "sensor.e", "cumulative": True}}}}})
    model.validate()
    self.assertEqual(model.devices["total"]["data"], {"power_in": "sensor.p", "energy_in": "sensor.e"})
    self.assertEqual(model.devices["total"]["cumulative"], {"power_in": False, "energy_in": True})

  def test_bad_datasource_cumulative_is_reported(self) -> None:
    model = EnergyModel({"home": {"total": {"datasource": {"energy_in": {"entity": "sensor.e", "cumulative": "yes"}, "power_in": {"entity": "sensor.p", "x": 1}}}}})
    self.assertEqual(len(model.problems), 2)
    self.assertIn("cumulative: must be true or false", model.problems[0])

  def test_unknown_datasource_field_is_reported(self) -> None:
    model = EnergyModel({"home": {"total": {"datasource": {"powr_in": "sensor.p"}}}})
    self.assertEqual(len(model.problems), 1)
    self.assertIn("powr_in: unknown field", model.problems[0])

  def test_every_problem_is_reported_together(self) -> None:
    bad = {
      "settings": {"tick_seconds": 0},
      "extra": 1,
      "calculators": {"nope": {"mode": "on"}, "peak": {"n_ticks": 0, "n_seconds": 5, "x": 1}},
      "arbitrators": {"log": {"mode": "on", "n_seconds": 5, "input": "peak"}},
    }
    with self.assertRaises(ValueError) as caught:
      Config.parse(bad, KNOWN)
    message = str(caught.exception)
    for part in (
      "unknown settings extra",
      "settings.tick_seconds: required",
      "topology: required",
      "calculators.nope.rule: unknown 'nope'; known: forecast, measurements, peak",
      "calculators.peak: unknown keys x",
      "calculators.nope: needs one of n_ticks or n_seconds",
      "calculators.peak.mode: required",
      "calculators.peak: n_ticks and n_seconds exclude each other",
      "calculators.peak.n_ticks: must be a whole number of at least 1",
      "arbitrators.log.n_seconds: only a calculator may run free-timed",
      "arbitrators.log.input: must be a list of quantity names",
      "calculators.peak.provides: required",
    ):
      self.assertIn(part, message)

  def test_invalid_inputs_are_rejected(self) -> None:
    cases = {
      "unknown quantity ghost": {"calculators": {"peak": {"input": ["ghost"]}}},
      "is switched off or invalid": {"calculators": {"measurements": {"mode": "off"}, "peak": {"input": ["measurements"]}}},
      "a calculator cannot read it": {"calculators": {"peak": {"input": ["log"]}}},
      "reads itself": {"calculators": {"peak": {"input": ["peak"]}}},
      "input cycle between": {"calculators": {"peak": {"input": ["measurements"]}, "measurements": {"input": ["peak"]}}},
    }
    for expected, change in cases.items():
      with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
        Config.parse(settings(**change), KNOWN)

  def test_a_reader_names_the_quantity_not_the_producer(self) -> None:
    config = Config.parse(settings(calculators={"meter_v2": {"provides": "measurements"}, "peak": {"input": ["measurements"]}}), KNOWN | {"calculators": {"meter_v2", "peak"}})
    self.assertEqual([rule_config.name for rule_config in config.section("calculators")], ["meter_v2", "peak"])
    self.assertEqual([rule_config.provides for rule_config in config.section("calculators")], ["measurements", "peak"])

  def test_a_quantity_has_one_provider_and_a_clear_error_when_it_is_off(self) -> None:
    with self.assertRaisesRegex(ValueError, "calculators.forecast.provides: peak is already provided by peak"):
      Config.parse(settings(calculators={"peak": {}, "forecast": {"provides": "peak"}}, arbitrators={}, actors={}), KNOWN)
    with self.assertRaisesRegex(ValueError, "measurements is switched off or invalid"):
      Config.parse(
        settings(calculators={"meter": {"provides": "measurements", "mode": "off"}, "peak": {"input": ["measurements"]}}, arbitrators={}, actors={}),
        KNOWN | {"calculators": {"meter", "peak"}},
      )

  def test_a_name_is_unique_over_all_sections(self) -> None:
    with self.assertRaisesRegex(ValueError, "actors.log: name already used in arbitrators"):
      Config.parse(settings(actors={"log": {"rule": "hass"}}), KNOWN)


CALLS: list[tuple[str, int]] = []


class Probe(Rule):
  """Record its runs and store the sum of its inputs plus one."""

  _SETTINGS = frozenset({"fail", "slow", "stop"})

  def _run(self, state: PipelineState) -> None:
    CALLS.append((self.name, self._tick))
    if self._settings.get("fail"):
      raise RuntimeError("boom")
    if stop := self._settings.get("stop"):
      raise PipelineStop("nothing yet", StopType(stop))
    values = [self._read_input(item) for item in self.config.input]
    self._store_result({"sum": 1 + sum(value["sum"] for value in values if value)})


class AsyncProbe(Probe):
  """The same as Probe, as a coroutine."""

  async def _run(self, state: PipelineState) -> None:  # type: ignore[override]
    Probe._run(self, state)


class Command(Probe):
  """An actor that commands a device."""

  commands: ClassVar[bool] = True


REGISTRY = {
  "calculators": {"measurements": Probe, "peak": Probe, "forecast": Probe, "async_peak": AsyncProbe},
  "arbitrators": {"log": Probe, "limit": Probe},
  "actors": {"hass": Probe, "relay": Command},
}


def build(**sections: Any) -> Sequencer:
  """Build a sequencer from the base settings with the given sections replaced."""
  config = Config.parse(settings(**sections), {role: set(names) for role, names in REGISTRY.items()}, {"relay"})
  ctx = AppContext("test", None, AppConfig(), ProjectStore.default("."))  # type: ignore[arg-type]
  return Sequencer.build(config, REGISTRY, ctx, EnergyModel(config.topology), logging.getLogger("test_energy"))


class SequencerTests(unittest.IsolatedAsyncioTestCase):
  """Building the rules and running the phases."""

  def setUp(self) -> None:
    CALLS.clear()

  async def test_a_tick_runs_the_phases_in_order_and_passes_results_on(self) -> None:
    sequencer = build()
    await sequencer.run(12, 100.0)
    self.assertEqual(CALLS, [("measurements", 12), ("peak", 12), ("log", 12), ("hass", 12)])
    self.assertEqual(result_of(sequencer, "hass").value, {"sum": 4})  # type: ignore[union-attr]

  async def test_a_rule_takes_part_only_in_its_ticks(self) -> None:
    sequencer = build()
    await sequencer.run(5, 0.0)
    self.assertEqual([name for name, _ in CALLS], ["measurements", "peak", "log"])

  async def test_an_async_rule_is_awaited(self) -> None:
    sequencer = build(calculators={"async_peak": {}}, arbitrators={}, actors={})
    await sequencer.run(1, 0.0)
    self.assertEqual(CALLS, [("async_peak", 1)])
    self.assertIsNotNone(result_of(sequencer, "async_peak"))

  async def test_a_free_timed_calculator_is_not_run_by_the_tick(self) -> None:
    sequencer = build(calculators={"forecast": {"n_seconds": 900}}, arbitrators={}, actors={})
    await sequencer.run(0, 0.0)
    self.assertEqual(CALLS, [])

  async def test_a_failing_rule_is_counted_and_the_tick_goes_on(self) -> None:
    sequencer = build(calculators={"measurements": {}, "peak": {"input": ["measurements"], "settings": {"fail": True}}})
    with self.assertLogs("test_energy", "ERROR"):
      await sequencer.run(0, 0.0)
    self.assertEqual(sequencer.failures, {"peak": 1})
    self.assertEqual([name for name, _ in CALLS], ["measurements", "peak", "log", "hass"])
    self.assertEqual(result_of(sequencer, "log").value, {"sum": 1})  # type: ignore[union-attr]

  async def test_a_hung_rule_is_cancelled_after_the_timeout_and_the_tick_goes_on(self) -> None:
    sequencer = build(calculators={"measurements": {}, "peak": {"input": ["measurements"]}})
    sequencer.timeout = 0.05

    async def hang(state: PipelineState) -> None:
      await asyncio.sleep(10)

    peak = next(rule for rule in sequencer.rules if rule.name == "peak")
    peak._run = hang  # type: ignore[method-assign]
    with self.assertLogs("test_energy", "ERROR") as logs:
      await sequencer.run(0, 0.0)
    self.assertTrue(any("peak timed out" in line for line in logs.output))
    self.assertEqual(sequencer.failures, {"peak": 1})
    self.assertEqual([name for name, _ in CALLS], ["measurements", "log", "hass"])

  async def test_the_health_link_of_a_rule_follows_its_runs(self) -> None:
    sequencer = build(calculators={"measurements": {}, "peak": {"input": ["measurements"], "settings": {"fail": True}}})
    link = mock.Mock()
    sequencer.link = link
    with self.assertLogs("test_energy", "ERROR"):
      await sequencer.run(0, 0.0)
    link.ok.assert_any_call("energy:measurements")
    link.fail.assert_called_once_with("energy:peak", "RuntimeError: boom")
    self.assertNotIn(mock.call("energy:peak"), link.ok.call_args_list)

  async def test_every_tick_driven_rule_is_expected_on_the_health_link(self) -> None:
    link = mock.Mock()
    sequencer = build()
    Sequencer.__init__(sequencer, sequencer.rules, sequencer.logger, link=link, tick_seconds=5.0)
    link.expect.assert_any_call("energy:measurements", 25.0, group="energy")
    link.expect.assert_any_call("energy:hass", 300.0, group="energy")

  async def test_a_stop_is_handled_by_its_type_and_the_tick_goes_on(self) -> None:
    for stop, level, counted in (("ERROR", "ERROR", 1), ("SOFT", "INFO", 0), ("SILENT", "DEBUG", 0)):
      with self.subTest(stop=stop):
        CALLS.clear()
        sequencer = build(calculators={"measurements": {}, "peak": {"input": ["measurements"], "settings": {"stop": stop}}})
        with self.assertLogs("test_energy", level) as logs:
          await sequencer.run(0, 0.0)
        self.assertTrue(any("peak stopped in tick 0: nothing yet" in line for line in logs.output))
        self.assertEqual(sequencer.failures.get("peak", 0), counted)
        self.assertEqual([name for name, _ in CALLS], ["measurements", "peak", "log", "hass"])

  async def test_every_rule_gets_the_tick_pipeline_with_its_own_name(self) -> None:
    sequencer = build()
    await sequencer.run(0, 0.0)
    pipelines = {id(rule._pipeline) for rule in sequencer.rules}
    self.assertEqual((len(pipelines), sequencer.rules[1]._pipeline.trigger), (1, "hass"))

  async def test_the_results_of_the_tick_show_in_the_pipeline_data(self) -> None:
    sequencer = build()
    await sequencer.run(0, 0.0)
    self.assertEqual(set(sequencer.rules[0]._pipeline.data), {rule.config.provides for rule in sequencer.rules})

  async def test_an_old_result_counts_as_missing(self) -> None:
    sequencer = build(calculators={"measurements": {"n_ticks": 1}, "peak": {"n_ticks": 100, "input": ["measurements"]}}, arbitrators={}, actors={})
    await sequencer.run(0, 0.0)
    peak = sequencer.rules[1]
    peak._tick = 2
    self.assertIsNotNone(peak._read_input("measurements"))
    peak._tick = 3
    self.assertIsNone(peak._read_input("measurements"))

  async def test_max_age_ticks_overrides_the_default_age(self) -> None:
    sequencer = build(calculators={"measurements": {}, "peak": {"input": ["measurements"], "settings": {"max_age_ticks": 10}}}, arbitrators={}, actors={})
    await sequencer.run(0, 0.0)
    peak = sequencer.rules[1]
    peak._tick = 10
    self.assertIsNotNone(peak._read_input("measurements"))

  def test_need_stops_silently_while_an_input_has_no_current_result(self) -> None:
    peak = build().rules[1]
    peak._tick = 0
    with self.assertRaisesRegex(PipelineStop, "no current result of measurements") as caught:
      peak._read_inputs_or_stop("measurements")
    self.assertEqual(caught.exception.stop_type, StopType.SILENT)

  def test_reading_a_rule_that_is_not_an_input_fails(self) -> None:
    peak = build().rules[1]
    with self.assertRaises(LookupError):
      peak._read_input("log")

  def test_build_reports_every_faulty_rule_together(self) -> None:
    with self.assertRaises(ValueError) as caught:
      build(
        calculators={"measurements": {"settings": {"x": 1}}, "peak": {"settings": {"max_age_ticks": 0}}},
        arbitrators={},
        actors={"hass": {"input": ["peak"]}},
      )
    message = str(caught.exception)
    self.assertIn("calculators.measurements.settings: unknown keys x", message)
    self.assertIn("calculators.peak.settings.max_age_ticks: must be a whole number of at least 1", message)

  def test_a_commanding_actor_must_read_an_arbitrator(self) -> None:
    with self.assertRaisesRegex(ValueError, "actors.relay.input: peak is not an arbitrator"):
      build(arbitrators={}, actors={"relay": {"input": ["peak"]}})

  def test_a_commanding_actor_reads_only_the_last_arbitrator(self) -> None:
    arbitrators = {"log": {"input": ["peak"]}, "limit": {"input": ["log"]}}
    with self.assertRaisesRegex(ValueError, "actors.relay.input: log is not the last arbitrator"):
      build(arbitrators=arbitrators, actors={"relay": {"input": ["log"]}})
    build(arbitrators=arbitrators, actors={"relay": {"input": ["limit"]}})


class FakeHass:
  """Home Assistant state cache with settable states."""

  entity_domains = "*"

  def __init__(self, **states: Any) -> None:
    self.states: dict[str, dict[str, Any]] = {name.replace("__", "."): state for name, state in states.items()}
    self.written: dict[str, tuple[Any, dict[str, Any] | None]] = {}
    self.failing: set[str] = set()

  def get_state(self, entity: str) -> dict[str, Any] | None:
    return self.states.get(entity)

  async def set_state(self, entity: str, state: Any, *, attributes: dict[str, Any] | None = None, replace: bool = False) -> None:
    if entity in self.failing:
      raise RuntimeError(f"cannot write {entity}")
    self.written[entity] = (state, attributes)


def project_store() -> ProjectStore:
  """Return a project store with a location, which the solar forecast needs."""
  config = {"engine": {"app_dir": "apps", "integration_dir": "integrations"}, "location": {"latitude": 50.8, "longitude": 4.35, "time_zone": "Europe/Brussels"}}
  return ProjectStore.from_config(".", config, {})


LIVE_RULES = {"measurements": "read_measurements", "prices": "read_prices"}

# The names the rules require, as the shipped controller writes them.
RULE_NAMES: dict[str, dict[str, Any]] = {
  "read_measurements": {"max_age_seconds": 0},
  "read_prices": {"prices_entity": "sensor.ems_prices"},
  "current_tariff": {"grid_device": "grid", "tariff_field": "tariff"},
  "solar_surplus": {"home_device": "total", "grid_device": "grid"},
  "solar_forecast": {"clouds_entity": "mem.clouds_forecast"},
  "aggregate": {"min_samples": 1, "sensors": {"home_base": {"source": "total.power_in", "per": "hour"}}},
  "week_profile": {"file": "", "sensors": {"home_base": {"weeks": 8}}},
  "battery_plan": {"profile_input": "week_profile", "profile_sensor": "home_base", "forecast_input": "solar_forecast", "tariff_input": "current_tariff"},
  "cost": {"grid_device": "grid", "home_device": "total", "file": ""},
  "bill": {"grid_device": "grid", "gas_entity": "", "file": ""},
  "quarterpeak_guard": {"limit_input": "quarterpeak_limit", "peak_input": "quarterpeak_grid", "grid_device": "grid", "mode_entity": "mode"},
  "surplus_loads": {"surplus_input": "solar_surplus", "guard_input": "quarterpeak_guard"},
  "grid_charge": {
    "previous_input": "surplus_loads", "limit_input": "quarterpeak_limit", "peak_input": "quarterpeak_grid", "grid_device": "grid",
    "surplus_input": "solar_surplus", "tariff_input": "current_tariff", "mode_entity": "mode", "policy_entity": "policy",
  },
  "plan_charge": {"previous_input": "grid_charge", "limit_input": "quarterpeak_limit", "peak_input": "quarterpeak_grid", "grid_device": "grid", "plan_input": "battery_plan"},
  "device_commands": {"prefix": "energy_action", "state_entity": "sensor.ems_balance_state"},
  "cost_hass": {"day_entity": "sensor.ems_cost_day", "month_entity": "sensor.ems_cost_month"},
  "bill_hass": {
    "electricity_variable_entity": "sensor.ems_bill_elek_variable", "electricity_all_in_entity": "sensor.ems_bill_elek_all_in",
    "gas_variable_entity": "sensor.ems_bill_gas_variable", "gas_all_in_entity": "sensor.ems_bill_gas_all_in",
  },
}


def with_names(sections: dict[str, Any]) -> dict[str, Any]:
  """Return the sections with the required names filled in where a test leaves them out."""
  result = dict(sections)
  for role, rules in sections.items():
    if not isinstance(rules, dict):
      continue
    result[role] = {
      name: {**raw, "settings": {**RULE_NAMES.get(raw.get("rule", name), {}), **raw.get("settings", {})}}
      if isinstance(raw, dict) and isinstance(raw.get("settings", {}), dict) else raw
      for name, raw in rules.items()
    }
  return result


def calc_sequencer(hass: FakeHass, sections: dict[str, Any], topology: dict[str, Any] | None = None) -> Sequencer:
  """Build the real calculators over a fake state cache; an instance named like a quantity runs the rule that reads it."""
  sections = {**sections, "calculators": {name: ({"rule": LIVE_RULES[name], **raw} if name in LIVE_RULES and isinstance(raw, dict) else raw) for name, raw in sections.get("calculators", {}).items()}}
  sections = with_names(sections)
  topology = topology or {
    "grid": {"grid": {"datasource": {"power_in": "sensor.pow", "energy_in": "sensor.en", "tariff": "sensor.tar", "year_mean": "sensor.ym", "month_peak": "sensor.mp"}}},
    "solar": {"pv1": {"datasource": {"power_out": "sensor.pv1"}}, "pv2": {"datasource": {"power_out": "sensor.pv2"}}},
    "home": {"total": {"datasource": {"power_in": "sensor.home"}}},
  }
  config = Config.parse(
    {
      "topology": topology,
      "settings": {"tick_seconds": 5},
      "entities": {"mode": "input_select.mode", "policy": "input_select.policy", "peak_preset": "input_number.preset"},
      **with_required(sections),
    },
    {role: set(names) for role, names in LIVE.items()},
    COMMANDING,
  )
  ctx = AppContext("test", None, AppConfig(), project_store())  # type: ignore[arg-type]
  ctx.state["hass"] = hass
  return Sequencer.build(config, LIVE, ctx, EnergyModel(config.topology, config.settings), logging.getLogger("test_energy"))


LIMIT_SETTINGS = {"grid_device": "grid", "mode_entity": "mode", "preset_entity": "peak_preset", "peak_floor": 2.5, "guard_margin": 0.2, "enter_ratio": 0.90, "release_ratio": 0.80}
PEAK_SETTINGS = {"peak_device": "grid", "run_entity": "sensor.run", "predict_entity": "sensor.pred", "predict_prev_entity": "sensor.prev"}


class CalculatorTests(unittest.IsolatedAsyncioTestCase):
  """The measurements and quarterpeak_predict calculators."""

  QUARTER = 900 * 1000

  def sections(self, **settings: Any) -> dict[str, Any]:
    return {
      "calculators": {
        "measurements": {"settings": settings},
        "quarterpeak_predict": {"input": ["measurements"], "settings": PEAK_SETTINGS},
      }
    }

  async def test_measurements_store_the_sources_that_have_a_value(self) -> None:
    hass = FakeHass(sensor__pow={"state": "2.5"}, sensor__en={"state": "unavailable"})
    sequencer = calc_sequencer(hass, self.sections())
    await sequencer.run(0, float(self.QUARTER))
    result = result_of(sequencer, "measurements")
    self.assertEqual(result.value["values"], {"grid": {"power_in": 2.5}})  # type: ignore[union-attr,index]
    self.assertEqual(result.value["settings"], {})  # type: ignore[union-attr,index]
    self.assertEqual(result.value["cumulative"]["grid"]["power_in"], False)  # type: ignore[union-attr,index]

  async def test_measurements_publish_which_fields_are_cumulative(self) -> None:
    topology = {"grid": {"grid": {"datasource": {"power_in": "sensor.pow", "energy_in": {"entity": "sensor.en", "cumulative": True}}}}}
    sequencer = calc_sequencer(FakeHass(sensor__pow={"state": "1"}), {"calculators": {"measurements": {}}}, topology)
    await sequencer.run(0, float(self.QUARTER))
    cumulative = result_of(sequencer, "measurements").value["cumulative"]  # type: ignore[union-attr]
    self.assertEqual(cumulative, {"grid": {"power_in": False, "energy_in": True}})

  async def test_measurements_read_each_field_by_its_type(self) -> None:
    topology = {"grid": {"grid": {"datasource": {"power_in": "sensor.pow", "active": "sensor.act", "timestamp": "sensor.ts"}}}}
    hass = FakeHass(sensor__pow={"state": "on"}, sensor__act={"state": "on"}, sensor__ts={"state": "2024-01-01T00:00:00"})
    sequencer = calc_sequencer(hass, {"calculators": {"measurements": {}}}, topology)
    await sequencer.run(0, float(self.QUARTER))
    values = result_of(sequencer, "measurements").value["values"]["grid"]  # type: ignore[union-attr]
    self.assertEqual(values, {"active": 1.0, "timestamp": datetime.datetime(2024, 1, 1, tzinfo=datetime.UTC).timestamp()})
    for text in ("nan", "inf", "abc", ""):
      hass.states["sensor.pow"] = {"state": text}
      await sequencer.run(1, float(self.QUARTER))
      self.assertNotIn("power_in", result_of(sequencer, "measurements").value["values"]["grid"], text)  # type: ignore[union-attr]

  async def test_an_old_value_counts_as_missing(self) -> None:
    old, new = "2020-01-01T00:00:00+00:00", "2020-01-01T00:09:00+00:00"
    hass = FakeHass(sensor__pow={"state": "1", "last_updated": old}, sensor__en={"state": "2", "last_updated": new})
    sequencer = calc_sequencer(hass, self.sections(max_age_seconds=60))
    await sequencer.run(0, datetime.datetime.fromisoformat(new).timestamp() + 5)
    result = result_of(sequencer, "measurements")
    self.assertEqual(result.value["values"], {"grid": {"energy_in": 2.0}})  # type: ignore[union-attr,index]

  async def test_the_peak_is_predicted_from_the_energy_used_in_the_quarter(self) -> None:
    hass = FakeHass(sensor__pow={"state": "6"}, sensor__en={"state": "10.0"})
    sequencer = calc_sequencer(hass, self.sections())
    await sequencer.run(0, float(self.QUARTER))
    hass.states["sensor.en"] = {"state": "10.1"}
    await sequencer.run(1, float(self.QUARTER + 60))
    entry = result_of(sequencer, "quarterpeak_predict").value["peaks"]["grid"]  # type: ignore[union-attr]
    self.assertAlmostEqual(entry["result"].energy_run, 0.1)
    self.assertEqual((entry["result"].predict, entry["duration_left"]), (6.0, 840))
    self.assertEqual((entry["updated"], entry["run"], entry["predict"], entry["predict_prev"]), (True, "sensor.run", "sensor.pred", "sensor.prev"))

  async def test_the_slots_add_up_to_the_quarter_average_so_far(self) -> None:
    hass = FakeHass(sensor__pow={"state": "6"}, sensor__en={"state": "10.0"})
    sequencer = calc_sequencer(hass, self.sections())
    await sequencer.run(0, float(self.QUARTER))
    self.assertEqual(sum(result_of(sequencer, "quarterpeak_predict").value["peaks"]["grid"]["result"].slot_current), 0)  # type: ignore[union-attr]
    for tick, (seconds, energy) in enumerate(((20, 10.05), (40, 10.15), (900 - 1, 10.5)), start=1):
      hass.states["sensor.en"] = {"state": str(energy)}
      await sequencer.run(tick, float(self.QUARTER + seconds))
    result = result_of(sequencer, "quarterpeak_predict").value["peaks"]["grid"]["result"]  # type: ignore[union-attr]
    self.assertAlmostEqual(sum(result.slot_current), 0.5 / 0.25)
    self.assertAlmostEqual(result.slot_current[0], 0.05 / 0.25)
    self.assertAlmostEqual(result.slot_current[1], 0.1 / 0.25)
    self.assertEqual(result.idx, 29)

  async def test_no_reading_gives_no_result_and_later_a_stale_one(self) -> None:
    hass = FakeHass()
    sequencer = calc_sequencer(hass, self.sections())
    await sequencer.run(0, float(self.QUARTER))
    self.assertIsNone(result_of(sequencer, "quarterpeak_predict"))
    hass.states.update({"sensor.pow": {"state": "6"}, "sensor.en": {"state": "10.0"}})
    await sequencer.run(1, float(self.QUARTER + 5))
    del hass.states["sensor.en"]
    await sequencer.run(2, float(self.QUARTER + 10))
    entry = result_of(sequencer, "quarterpeak_predict").value["peaks"]["grid"]  # type: ignore[union-attr]
    self.assertFalse(entry["updated"])

  def test_peak_settings_are_checked(self) -> None:
    hass = FakeHass()
    cases = {
      "settings.peak_device: is required": {},
      "settings.peak_device: ghost is not a device": {**PEAK_SETTINGS, "peak_device": "ghost"},
      "settings.run_entity: required entity": {"peak_device": "grid"},
      "settings: unknown keys x": {**PEAK_SETTINGS, "x": 1},
      "settings.energy_field: nope is not in the datasource": {**PEAK_SETTINGS, "energy_field": "nope"},
    }
    for expected, settings in cases.items():
      sections = {"calculators": {"measurements": {}, "quarterpeak_predict": {"input": ["measurements"], "settings": settings}}}
      with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
        calc_sequencer(hass, sections)

  def full_sections(self) -> dict[str, Any]:
    sections = self.sections()
    sections["calculators"]["quarterpeak_predict"]["settings"] = {**PEAK_SETTINGS, "power_mean_entity": "sensor.mean"}
    sections["actors"] = {"quarterpeak_hass": {"input": ["quarterpeak_predict"]}}
    return sections

  async def test_the_actor_writes_the_sensors(self) -> None:
    hass = FakeHass(sensor__pow={"state": "6"}, sensor__en={"state": "10.0"})
    sequencer = calc_sequencer(hass, self.full_sections())
    await sequencer.run(0, float(self.QUARTER))
    hass.states["sensor.en"] = {"state": "10.1"}
    await sequencer.run(1, float(self.QUARTER + 60))
    self.assertEqual(set(hass.written), {"sensor.run", "sensor.pred", "sensor.prev", "sensor.mean"})
    self.assertEqual((hass.written["sensor.run"][0], hass.written["sensor.mean"][0]), (0.1, 6.0))
    self.assertEqual(hass.written["sensor.pred"], (6.0, {"l": 6.0, "a": 6.0}))
    self.assertEqual(hass.written["sensor.run"][1]["idx"], 2)  # type: ignore[index]

  async def test_a_failed_write_does_not_stop_the_other_writes(self) -> None:
    hass = FakeHass(sensor__pow={"state": "6"}, sensor__en={"state": "10.0"})
    hass.failing.update({"sensor.pred", "sensor.mean"})
    sequencer = calc_sequencer(hass, self.full_sections())
    with self.assertLogs(level="ERROR") as logs:
      await sequencer.run(0, float(self.QUARTER))
    self.assertEqual(sequencer.failures, {"quarterpeak_hass": 1})
    self.assertIn("sensor.run", hass.written)
    self.assertTrue(any("write failed" in line for line in logs.output))

  async def test_one_calculator_per_device_are_merged_by_the_actor(self) -> None:
    hass = FakeHass(sensor__pow={"state": "6"}, sensor__en={"state": "10.0"})
    topology = {"grid": {"grid": {"datasource": {"power_in": "sensor.pow", "energy_in": "sensor.en"}}, "other": {"datasource": {"power_in": "sensor.pow", "energy_in": "sensor.en"}}}}
    outputs = {"run_entity": "sensor.run_", "predict_entity": "sensor.pred_", "predict_prev_entity": "sensor.prev_"}
    peak = {"rule": "quarterpeak_predict", "input": ["measurements"]}
    sections = {
      "calculators": {
        "read_measurements": {"provides": "measurements", "settings": {"max_age_seconds": 0}},
        "peak_a": {**peak, "provides": "quarterpeak_a", "settings": {"peak_device": "grid", **{k: v + "a" for k, v in outputs.items()}}},
        "peak_b": {**peak, "provides": "quarterpeak_b", "settings": {"peak_device": "other", **{k: v + "b" for k, v in outputs.items()}}},
      },
      "actors": {"quarterpeak_hass": {"input": ["quarterpeak_a", "quarterpeak_b"]}},
    }
    config = Config.parse({"settings": {"tick_seconds": 5}, "topology": topology, **with_required(sections)}, {role: set(names) for role, names in LIVE.items()})
    ctx = AppContext("test", None, AppConfig(), ProjectStore.default("."))  # type: ignore[arg-type]
    ctx.state["hass"] = hass
    sequencer = Sequencer.build(config, LIVE, ctx, EnergyModel(config.topology), logging.getLogger("test_energy"))
    await sequencer.run(0, float(self.QUARTER))
    self.assertEqual(set(hass.written), {"sensor.run_a", "sensor.pred_a", "sensor.prev_a", "sensor.run_b", "sensor.pred_b", "sensor.prev_b"})

  def test_the_actor_needs_one_input(self) -> None:
    sections = self.full_sections()
    sections["actors"] = {"quarterpeak_hass": {}}
    with self.assertRaisesRegex(ValueError, "actors.quarterpeak_hass.input: needs at least one input"):
      calc_sequencer(FakeHass(), sections)

  def test_the_controller_settings_file_builds(self) -> None:
    path = Path(__file__).resolve().parents[2] / "project" / "apps" / "a_controller" / "energy_controller.yaml"
    settings_file = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    config = Config.parse(settings_file, {role: set(names) for role, names in LIVE.items()}, COMMANDING)
    ctx = AppContext("test", None, AppConfig(), project_store())  # type: ignore[arg-type]
    model = EnergyModel(config.topology, config.settings)
    Sequencer.build(config, LIVE, ctx, model, logging.getLogger("test_energy"))
    model.validate()

  def test_a_name_without_a_default_must_be_written(self) -> None:
    for rule, key in (("current_tariff", "grid_device"), ("solar_surplus", "home_device"), ("read_prices", "prices_entity")):
      with self.subTest(rule=rule), mock.patch.dict(RULE_NAMES, {rule: {}}):
        with self.assertRaisesRegex(ValueError, f"{rule}.settings.{key}: is required"):
          calc_sequencer(FakeHass(), {"calculators": {"measurements": {}, rule: {"input": [] if rule == "read_prices" else ["measurements"]}}})

  def test_measurement_settings_are_checked(self) -> None:
    with self.assertRaisesRegex(ValueError, "max_age_seconds: is required, a number of at least 0"):
      calc_sequencer(FakeHass(), self.sections(max_age_seconds=-1))
    with mock.patch.dict(RULE_NAMES, {"read_measurements": {}}), self.assertRaisesRegex(ValueError, "max_age_seconds: is required, a number of at least 0"):
      calc_sequencer(FakeHass(), self.sections())


NIGHT = {
  "default": {"name": "normal", "import": 0.32, "export": 0.04},
  "periods": [{"name": "night", "start": "22:00", "end": "06:00", "low": True, "import": 0.21}],
}


class TariffTests(unittest.IsolatedAsyncioTestCase):
  """The tariff calculator."""

  NIGHT_AT = datetime.datetime(2024, 1, 3, 23, 0, tzinfo=datetime.UTC).timestamp()
  DAY_AT = datetime.datetime(2024, 1, 3, 12, 0, tzinfo=datetime.UTC).timestamp()

  def sections(self, **settings: Any) -> dict[str, Any]:
    return {"calculators": {"measurements": {}, "prices": {}, "current_tariff": {"input": ["measurements", "prices"], "settings": settings}}}

  async def tariff(self, hass: FakeHass, at: float, **settings: Any) -> dict[str, Any]:
    sequencer = calc_sequencer(hass, self.sections(**settings))
    await sequencer.run(0, at)
    return result_of(sequencer, "current_tariff").value  # type: ignore[union-attr]

  async def test_the_schedule_gives_prices_and_the_flag_without_a_reading(self) -> None:
    night = await self.tariff(FakeHass(), self.NIGHT_AT, tariff=NIGHT)
    day = await self.tariff(FakeHass(), self.DAY_AT, tariff=NIGHT)
    self.assertEqual((night["import_price"], night["export_price"], night["low"]), (0.21, None, True))
    self.assertEqual((day["import_price"], day["export_price"], day["low"]), (0.32, 0.04, False))

  async def test_the_meter_reading_decides_the_flag_before_the_schedule(self) -> None:
    high = await self.tariff(FakeHass(sensor__tar={"state": "2"}), self.NIGHT_AT, tariff=NIGHT)
    low = await self.tariff(FakeHass(sensor__tar={"state": "1"}), self.DAY_AT, tariff=NIGHT)
    self.assertEqual((high["low"], high["import_price"], low["low"]), (False, 0.21, True))

  async def test_without_a_schedule_no_price_is_known(self) -> None:
    result = await self.tariff(FakeHass(sensor__tar={"state": "1"}), self.DAY_AT)
    self.assertEqual((result["import_price"], result["export_price"], result["low"], result["schedule"]), (None, None, True, None))

  async def test_the_prices_give_the_prices_before_the_schedule(self) -> None:
    hass = FakeHass(sensor__ems_prices={"state": "2", "attributes": BillTests.prices()})
    result = await self.tariff(hass, self.DAY_AT, tariff=NIGHT)
    self.assertEqual((result["import_price"], result["export_price"], result["low"]), (0.1, 0.0, False))

  async def test_without_prices_the_schedule_is_used(self) -> None:
    result = await self.tariff(FakeHass(), self.DAY_AT, tariff=NIGHT)
    self.assertEqual(result["import_price"], 0.32)

  async def test_read_prices_keep_the_version_in_force_and_the_later_ones(self) -> None:
    document = BillTests.prices()
    old, new = {**document["electricity"][0], "from": "2023-01-01"}, {**document["electricity"][0], "from": "2024-02-01"}
    ancient = {**old, "from": "2022-01-01"}
    document["electricity"] = [ancient, old, new]
    sequencer = calc_sequencer(FakeHass(sensor__ems_prices={"state": "2", "attributes": document}), {"calculators": {"prices": {}}})
    await sequencer.run(0, self.DAY_AT)
    result = result_of(sequencer, "prices").value  # type: ignore[union-attr]
    self.assertEqual([version["from"] for version in result["electricity"]], ["2023-01-01", "2024-02-01"])

  async def test_read_prices_store_nothing_without_a_complete_document(self) -> None:
    sequencer = calc_sequencer(FakeHass(sensor__ems_prices={"state": "2", "attributes": {"electricity": []}}), {"calculators": {"prices": {}}})
    await sequencer.run(0, self.DAY_AT)
    self.assertIsNone(result_of(sequencer, "prices"))

  def test_tariff_settings_are_checked(self) -> None:
    cases = {
      "settings.tariff: must be a mapping": {"tariff": "x"},
      "settings.tariff: Invalid tariff: .*not a time HH:MM": {"tariff": {"periods": [{"start": "x", "end": "06:00"}]}},
      "settings.low_value: must be a number": {"low_value": "x"},
      "nope is not in the datasource of device grid": {"tariff_field": "nope"},
      "unknown keys x": {"x": 1},
    }
    for expected, settings in cases.items():
      with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
        calc_sequencer(FakeHass(), self.sections(**settings))


class DerivedTests(unittest.IsolatedAsyncioTestCase):
  """The solar_surplus and quarterpeak_limit calculators and the settings snapshot."""

  def sections(self, **rules: Any) -> dict[str, Any]:
    return {"calculators": {"measurements": {}, **{name: {"input": inputs, **({"settings": settings} if settings else {})} for name, (inputs, settings) in rules.items()}}}

  async def result(self, hass: FakeHass, quantity: str, **rules: Any) -> dict[str, Any] | None:
    sequencer = calc_sequencer(hass, self.sections(**rules))
    await sequencer.run(0, 1000.0)
    found = result_of(sequencer, quantity)
    return None if found is None else found.value

  async def test_the_surplus_is_the_pv_above_the_home_and_never_negative(self) -> None:
    rules = {"solar_surplus": (["measurements"], {})}
    hass = FakeHass(sensor__pv1={"state": "1.5"}, sensor__pv2={"state": "-0.1"}, sensor__home={"state": "0.5"})
    self.assertEqual(await self.result(hass, "solar_surplus", **rules), {"surplus": 1.0, "export": 0.0})
    hass.states["sensor.home"] = {"state": "4"}
    self.assertEqual(await self.result(hass, "solar_surplus", **rules), {"surplus": 0.0, "export": 0.0})

  async def limit(self, mode: str | None, preset: str | None = None, ym: str | None = None, mp: str | None = None) -> dict[str, Any]:
    states: dict[str, Any] = {"sensor__ym": {"state": ym or "0"}, "sensor__mp": {"state": mp or "0"}}
    if mode is not None:
      states["input_select__mode"] = {"state": mode}
    if preset is not None:
      states["input_number__preset"] = {"state": preset}
    return await self.result(FakeHass(**states), "quarterpeak_limit", quarterpeak_limit=(["measurements"], LIMIT_SETTINGS))  # type: ignore[return-value]

  async def test_the_limit_follows_the_balance_mode(self) -> None:
    default = await self.limit("quarter_peak_max_default")
    self.assertEqual((default["limit"], default["guard"]), (2.5, 2.5))
    self.assertEqual((await self.limit(None))["limit"], 2.5)
    preset = await self.limit("quarter_peak_preset", preset="5")
    self.assertEqual((preset["limit"], preset["guard"]), (5.0, 4.8))
    self.assertAlmostEqual(preset["enter"], 4.32)
    self.assertAlmostEqual(preset["release"], 3.84)
    self.assertEqual((await self.limit("quarter_peak_year", ym="4"))["limit"], 4.0)
    self.assertEqual((await self.limit("quarter_peak_year", ym="1"))["limit"], 2.5)
    self.assertEqual((await self.limit("quarter_peak_month", ym="9", mp="4"))["limit"], 4.0)
    self.assertEqual((await self.limit("quarter_peak_month", mp="1"))["limit"], 2.5)

  async def test_measurements_snapshot_the_settings_as_text(self) -> None:
    hass = FakeHass(input_select__mode={"state": " Quarter_Peak_Preset "}, input_number__preset={"state": "unavailable"})
    result = await self.result(hass, "measurements", quarterpeak_limit=(["measurements"], LIMIT_SETTINGS))
    self.assertEqual(result["settings"], {"mode": "quarter_peak_preset"})  # type: ignore[index]

  async def test_an_unreadable_preset_gives_the_default_limit(self) -> None:
    self.assertEqual((await self.limit("quarter_peak_preset", preset="unavailable"))["limit"], 2.5)
    self.assertEqual((await self.limit("quarter_peak_preset", preset="-3"))["limit"], 0.0)
    with self.assertLogs(level="WARNING") as logs:
      self.assertEqual((await self.limit("quarter_peak_preset", preset="abc"))["limit"], 2.5)
    self.assertIn("is no number", logs.output[0])

  async def test_a_missing_peak_reading_falls_back_to_the_floor_with_a_warning(self) -> None:
    with self.assertLogs(level="WARNING") as logs:
      self.assertEqual((await self.limit("quarter_peak_year", ym="unavailable"))["limit"], 2.5)
    self.assertIn("has no reading", logs.output[0])
  def test_derived_settings_are_checked(self) -> None:
    cases = {
      "solar_surplus.settings.home_device: nope is not a device": {"solar_surplus": (["measurements"], {"home_device": "nope"})},
      "quarterpeak_limit.settings.mode_entity: nope is not in the settings": {"quarterpeak_limit": (["measurements"], {**LIMIT_SETTINGS, "mode_entity": "nope"})},
      "quarterpeak_limit.settings.enter_ratio: must be a number of at least 0": {"quarterpeak_limit": (["measurements"], {**LIMIT_SETTINGS, "enter_ratio": "x"})},
      "quarterpeak_limit.input: needs exactly one input": {"quarterpeak_limit": ([], LIMIT_SETTINGS)},
    }
    for expected, rules in cases.items():
      with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
        calc_sequencer(FakeHass(), self.sections(**rules))


PANEL = {
  "panel_tilt": 35.0,
  "panel_azimuth": 180.0,
  "panel_power": 0.4,
  "panel_width": 1.1,
  "panel_height": 1.8,
  "panels_n": 10,
  "panel_temp_coefficient": -0.004,
  "panel_noct": 45.0,
  "panel_temp_rated": 25.0,
  "panel_roof_effect_coeff": 0.01,
}
PLANT = {
  "grid": {"grid": {"datasource": {"power_in": "sensor.pow", "energy_in": "sensor.en"}}},
  "inverter": {"inv": {"datasource": {"power_out": "sensor.inv"}, "settings": {"power_out_max": 4.0, "power_in_max": 4.0}}},
  "solar": {"pv": {"inverter": "inv", "datasource": {"power_out": "sensor.pv"}, "settings": PANEL}},
  "battery": {
    "bat": {
      "inverter": "inv",
      "datasource": {"power_in_out": "sensor.bat", "cap_pct": "sensor.soc"},
      "settings": {"power_out_max": 3.0, "power_in_max": 3.0, "cap_pct_min": 20.0, "cap_pct_max": 100.0},
    }
  },
  "home": {
    "total": {"datasource": {"power_in": "sensor.home"}},
    "car": {"functions": ["consumer", "consumer_ctrl"], "datasource": {"power_in": "sensor.car"}, "settings": {"power_in_min": 1.5, "power_in_max": 7.0}},
  },
}


class ForecastAndGuardTests(unittest.IsolatedAsyncioTestCase):
  """The solar_forecast calculator   and the quarterpeak_guard arbitrator."""

  QUARTER = 900 * 1000
  NOON = datetime.datetime(2024, 6, 21, 10, 0, tzinfo=datetime.UTC).timestamp()

  def forecast(self, **settings: Any) -> Sequencer:
    return calc_sequencer(FakeHass(), {"calculators": {"solar_forecast": {"settings": settings}}}, PLANT)

  async def test_a_cloud_payload_gives_the_expected_power(self) -> None:
    sequencer = self.forecast()
    self.assertEqual(list(sequencer.state_rules()), ["mem.clouds_forecast"])
    sequencer.rules[0].on_event({"start": self.NOON, "step": 3600, "clouds": [0, 100]})
    await sequencer.run(0, self.NOON + 600)
    clear = result_of(sequencer, "solar_forecast").value  # type: ignore[union-attr]
    await sequencer.run(1, self.NOON + 3600 + 600)
    cloudy = result_of(sequencer, "solar_forecast").value  # type: ignore[union-attr]
    self.assertTrue(clear["current"])
    self.assertGreater(clear["expected"], 0.2)
    self.assertLess(cloudy["expected"], clear["expected"])
    self.assertEqual(clear["today"]["start"], self.NOON)
    self.assertEqual(len(clear["today"]["kw"]), 2)
    self.assertEqual(clear["tomorrow"]["kw"], [])

  async def test_a_stale_forecast_gives_no_days(self) -> None:
    sequencer = self.forecast()
    await sequencer.run(0, self.NOON)
    value = result_of(sequencer, "solar_forecast").value  # type: ignore[union-attr]
    self.assertIsNone(value["today"])
    self.assertIsNone(value["tomorrow"])

  async def test_first_tick_reads_the_last_forecast_from_mem(self) -> None:
    sequencer = self.forecast()
    rule = sequencer.rules[0]
    store = types.SimpleNamespace(get_value=lambda tag, max_age=None: {"start": self.NOON, "step": 3600, "clouds": [0, 100]} if tag == "mem.clouds_forecast" else None)
    rule.ctx.state["mem"] = store
    await sequencer.run(0, self.NOON + 600)
    self.assertTrue(result_of(sequencer, "solar_forecast").value["current"])  # type: ignore[union-attr]

  async def test_without_a_payload_nothing_is_expected_and_a_bad_payload_is_logged(self) -> None:
    sequencer = self.forecast()
    await sequencer.run(0, self.NOON)
    self.assertEqual(result_of(sequencer, "solar_forecast").value["expected"], None)  # type: ignore[union-attr]
    with self.assertLogs("test", "WARNING"):
      sequencer.rules[0].on_event({"start": self.NOON, "clouds": [120]})
    await sequencer.run(1, self.NOON)
    self.assertFalse(result_of(sequencer, "solar_forecast").value["current"])  # type: ignore[union-attr]

  def test_forecast_settings_and_plant_are_checked(self) -> None:
    sections = {"calculators": {"solar_forecast": {"settings": {"max_age": 0, "clouds_entity": "clouds"}}}}
    with self.assertRaisesRegex(ValueError, "settings.clouds_entity: must be a mem tag like mem.clouds_forecast; calculators.solar_forecast.settings.max_age: must be a number of seconds above 0"):
      calc_sequencer(FakeHass(), sections, PLANT)
    with self.assertRaisesRegex(ValueError, "the topology has no solar device"):
      calc_sequencer(FakeHass(), {"calculators": {"solar_forecast": {}}}, {"grid": PLANT["grid"]})
    with self.assertRaisesRegex(ValueError, "missing"):
      calc_sequencer(FakeHass(), {"calculators": {"solar_forecast": {}}}, {"solar": {"pv": {"inverter": "inv", "settings": {}}}, "inverter": {"inv": {"settings": {"power_out_max": 4}}}})

  def test_the_cloud_forecast_needs_no_panel_model(self) -> None:
    forecast = SolarForecast(lambda moment: 2.0, lambda cloud: 1 - cloud / 200, max_age=100)
    self.assertFalse(forecast.is_current(0))
    forecast.update({"start": 3600, "step": 3600, "clouds": [0, 100]}, received=3600)
    self.assertEqual([forecast.power_at(m, now=3650) for m in (3600, 7200, 10800)], [2.0, 1.0, None])
    self.assertEqual(forecast.energy(3600, 10800, now=3650), 3.0)
    self.assertIsNone(forecast.power_at(3600, now=3800))

  def test_the_plant_sums_the_arrays_and_limits_them_per_inverter(self) -> None:
    panel = {
      "panel_tilt": 35,
      "panel_azimuth": 180,
      "panel_power": 0.4,
      "panel_width": 1.0,
      "panel_height": 1.7,
      "panels_n": 10,
      "panel_temp_coefficient": -0.004,
      "panel_noct": 45,
      "panel_temp_rated": 25,
      "panel_roof_effect_coeff": 0.01,
    }
    noon = self.NOON + 2 * 3600
    zone = datetime.UTC
    one = SolarPlant.from_devices({"a": {"settings": panel, "inverter": "inv"}}, {"inv": {"settings": {"power_out_max": 100}}}, 50.8, 4.35, zone)
    two = SolarPlant.from_devices({"a": {"settings": panel, "inverter": "inv"}, "b": {"settings": panel, "inverter": "inv"}}, {"inv": {"settings": {"power_out_max": 100}}}, 50.8, 4.35, zone)
    capped = SolarPlant.from_devices({"a": {"settings": panel, "inverter": "inv"}, "b": {"settings": panel, "inverter": "inv"}}, {"inv": {"settings": {"power_out_max": 0.3}}}, 50.8, 4.35, zone)
    self.assertGreater(one.clear_sky(noon), 0.2)
    self.assertAlmostEqual(two.clear_sky(noon), 2 * one.clear_sky(noon))
    self.assertEqual(capped.clear_sky(noon), 0.3)
    with self.assertRaisesRegex(ValueError, "unknown inverter"):
      SolarPlant.from_devices({"a": {"settings": panel, "inverter": "x"}}, {}, 50.8, 4.35, zone)

  def guard(self, **settings: Any) -> Sequencer:
    sections = {
      "calculators": {
        "measurements": {},
        "quarterpeak_limit": {"input": ["measurements"], "settings": LIMIT_SETTINGS},
        "quarterpeak_grid": {"rule": "quarterpeak_predict", "input": ["measurements"], "settings": PEAK_SETTINGS},
      },
      "arbitrators": {"quarterpeak_guard": {"input": ["measurements", "quarterpeak_limit", "quarterpeak_grid"], "settings": settings}},
    }
    return calc_sequencer(self.hass, sections, PLANT)

  async def decide(self, sequencer: Sequencer) -> dict[str, Any]:
    await sequencer.run(0, float(self.QUARTER))
    self.hass.states["sensor.en"] = {"state": "10.1"}
    await sequencer.run(1, float(self.QUARTER + 60))
    return result_of(sequencer, "quarterpeak_guard").value  # type: ignore[union-attr,return-value]

  def setUp(self) -> None:
    self.hass = FakeHass(
      sensor__pow={"state": "6"},
      sensor__en={"state": "10.0"},
      sensor__inv={"state": "2.0"},
      sensor__pv={"state": "1.0"},
      sensor__bat={"state": "1.0"},
      sensor__soc={"state": "50"},
      sensor__car={"state": "7.0"},
      input_select__mode={"state": "quarter_peak_preset"},
      input_number__preset={"state": "2.5"},
    )

  async def test_a_peak_above_the_guard_discharges_the_battery_then_switches_a_load_off(self) -> None:
    decision = await self.decide(self.guard())
    self.assertEqual(decision["reason"], "peak_protect")
    self.assertEqual(decision["actions"], [{"device": "inv", "verb": "discharge", "target": 3.0}, {"device": "car", "verb": "off", "target": 0.0}])
    self.assertEqual((decision["active"], decision["peak"], decision["limit"], decision["load_off_ts"]), (True, 6.0, 2.5, {"car": self.QUARTER + 60}))
    self.assertEqual(decision["hold_until"], self.QUARTER + 60 + 120)

  async def test_a_battery_without_a_level_is_left_out_of_the_discharge_and_warned_once(self) -> None:
    self.hass.states["sensor.soc"] = {"state": "unknown"}
    sequencer = self.guard()
    with self.assertLogs(level="WARNING") as logs:
      decision = await self.decide(sequencer)
      await sequencer.run(2, float(self.QUARTER + 120))
    self.assertEqual([action["device"] for action in decision["actions"]], ["car"])
    self.assertEqual(len([line for line in logs.output if "no level" in line]), 1)

  async def test_max_fast_actions_limits_the_actions(self) -> None:
    decision = await self.decide(self.guard(max_fast_actions=1))
    self.assertEqual([action["device"] for action in decision["actions"]], ["inv"])

  async def test_a_charging_battery_is_stopped_when_it_cannot_discharge(self) -> None:
    self.hass.states["sensor.bat"] = {"state": "-2.0"}
    self.hass.states["sensor.soc"] = {"state": "10"}
    decision = await self.decide(self.guard(max_fast_actions=1))
    self.assertEqual(decision["actions"], [{"device": "inv", "verb": "idle", "target": 0.0}])

  async def test_a_low_peak_does_nothing_and_manual_idle_blocks(self) -> None:
    self.hass.states["sensor.pow"] = {"state": "1"}
    self.assertEqual((await self.decide(self.guard()))["reason"], "below_threshold")
    self.setUp()
    self.hass.states["input_select.mode"] = {"state": "manual_idle"}
    decision = await self.decide(self.guard())
    self.assertEqual((decision["reason"], decision["actions"], decision["active"]), ("manual_idle", [], False))

  async def test_without_a_peak_nothing_is_decided(self) -> None:
    self.hass = FakeHass()
    sequencer = self.guard()
    await sequencer.run(0, float(self.QUARTER))
    self.assertIsNone(result_of(sequencer, "quarterpeak_guard"))

  def test_guard_settings_are_checked(self) -> None:
    cases = {
      "input: quarterpeak_limit is needed": {"arbitrators": {"quarterpeak_guard": {"input": ["measurements", "quarterpeak_grid"]}}},
      "settings.mode_entity: nope is not in the settings": {
        "arbitrators": {"quarterpeak_guard": {"input": ["measurements", "quarterpeak_limit", "quarterpeak_grid"], "settings": {"mode_entity": "nope"}}}
      },
      "settings.max_fast_actions: must be a whole number of at least 1": {
        "arbitrators": {"quarterpeak_guard": {"input": ["measurements", "quarterpeak_limit", "quarterpeak_grid"], "settings": {"max_fast_actions": 1.5}}}
      },
    }
    base = {
      "calculators": {
        "measurements": {},
        "quarterpeak_limit": {"input": ["measurements"], "settings": LIMIT_SETTINGS},
        "quarterpeak_grid": {"rule": "quarterpeak_predict", "input": ["measurements"], "settings": PEAK_SETTINGS},
      }
    }
    for expected, change in cases.items():
      with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
        calc_sequencer(FakeHass(), {**base, **change}, PLANT)

  def test_a_battery_needs_its_inverter_and_limits(self) -> None:
    plant = {**PLANT, "battery": {"bat": {"inverter": "ghost", "settings": {}}}}
    sections = {
      "calculators": {
        "measurements": {},
        "quarterpeak_limit": {"input": ["measurements"], "settings": LIMIT_SETTINGS},
        "quarterpeak_grid": {"rule": "quarterpeak_predict", "input": ["measurements"], "settings": PEAK_SETTINGS},
      }
    }
    sections["arbitrators"] = {"quarterpeak_guard": {"input": ["measurements", "quarterpeak_limit", "quarterpeak_grid"]}}
    with self.assertRaisesRegex(ValueError, "battery bat: inverter 'ghost' is not an inverter"):
      calc_sequencer(FakeHass(), sections, plant)

  def commanded(self, mode: str = "on", **settings: Any) -> tuple[Sequencer, list[tuple[str, dict[str, Any]]]]:
    sections = {
      "calculators": {
        "measurements": {},
        "quarterpeak_limit": {"input": ["measurements"], "settings": LIMIT_SETTINGS},
        "quarterpeak_grid": {"rule": "quarterpeak_predict", "input": ["measurements"], "settings": PEAK_SETTINGS},
      },
      "arbitrators": {"quarterpeak_guard": {"input": ["measurements", "quarterpeak_limit", "quarterpeak_grid"]}},
      "actors": {"device_commands": {"input": ["quarterpeak_guard"], "mode": mode, "settings": settings}},
    }
    sequencer = calc_sequencer(self.hass, sections, PLANT)
    fired: list[tuple[str, dict[str, Any]]] = []
    sequencer.rules[0].ctx.engine = types.SimpleNamespace(fire_event=lambda name, data: fired.append((name, data)))  # type: ignore[assignment]
    return sequencer, fired

  async def test_the_actions_are_fired_once_and_the_state_is_written(self) -> None:
    sequencer, fired = self.commanded(resend=10)
    await sequencer.run(0, float(self.QUARTER))
    self.hass.states["sensor.en"] = {"state": "10.1"}
    await sequencer.run(1, float(self.QUARTER + 60))
    self.assertEqual([name for name, _ in fired], ["energy_action_inv", "energy_action_car"])
    self.assertEqual(fired[0][1], {"device": "inv", "verb": "discharge", "target_kw": 3.0, "loop": "quarterpeak_guard", "reason": "peak_protect", "ts": self.QUARTER + 60})
    written = self.hass.written["sensor.ems_balance_state"]
    assert written[1] is not None
    self.assertEqual((written[0], written[1]["active"], len(written[1]["actions"])), ("quarterpeak_guard:peak_protect", True, 2))
    await sequencer.run(2, float(self.QUARTER + 65))
    self.assertEqual(len(fired), 2)
    await sequencer.run(3, float(self.QUARTER + 72))
    self.assertEqual(len(fired), 4)

  async def test_an_empty_prefix_sends_nothing_and_an_empty_entity_writes_nothing(self) -> None:
    sequencer, fired = self.commanded(prefix="", state_entity="")
    await sequencer.run(0, float(self.QUARTER))
    self.hass.states["sensor.en"] = {"state": "10.1"}
    with self.assertLogs("test", "INFO"):
      await sequencer.run(1, float(self.QUARTER + 60))
    self.assertEqual((fired, self.hass.written.get("sensor.ems_balance_state")), ([], None))

  async def test_an_observing_actor_only_logs_its_events_and_writes(self) -> None:
    sequencer, fired = self.commanded(mode="observe")
    await sequencer.run(0, float(self.QUARTER))
    self.hass.states["sensor.en"] = {"state": "10.1"}
    with self.assertLogs("test", "DEBUG") as logs:
      await sequencer.run(1, float(self.QUARTER + 60))
    self.assertEqual((fired, self.hass.written.get("sensor.ems_balance_state")), ([], None))
    self.assertTrue(any("observe: event energy_action_inv" in line for line in logs.output))
    self.assertTrue(any("observe: set_state" in line for line in logs.output))

  def test_the_command_actor_needs_one_arbitrator_and_valid_settings(self) -> None:
    base = {
      "calculators": {
        "measurements": {},
        "quarterpeak_limit": {"input": ["measurements"], "settings": LIMIT_SETTINGS},
        "quarterpeak_grid": {"rule": "quarterpeak_predict", "input": ["measurements"], "settings": PEAK_SETTINGS},
      }
    }
    base["arbitrators"] = {"quarterpeak_guard": {"input": ["measurements", "quarterpeak_limit", "quarterpeak_grid"]}}
    cases = {
      "needs exactly one input": {"input": []},
      "settings.resend: must be a number": {"input": ["quarterpeak_guard"], "settings": {"resend": -1}},
      "settings.prefix: must be text": {"input": ["quarterpeak_guard"], "settings": {"prefix": 3}},
      "is not an arbitrator": {"input": ["quarterpeak_limit"]},
    }
    for expected, spec in cases.items():
      with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
        calc_sequencer(FakeHass(), {**base, "actors": {"device_commands": spec}}, PLANT)


LOAD_PLANT = {
  **PLANT,
  "grid": {"grid": {"datasource": {"power_in": "sensor.pow", "power_out": "sensor.exp", "energy_in": "sensor.en"}}},
  "home": {
    "total": {"datasource": {"power_in": "sensor.home"}},
    "car": {"functions": ["consumer", "consumer_ctrl", "consumer_surplus"], "datasource": {"power_in": "sensor.car"}, "settings": {"power_in_min": 1.5, "power_in_max": 7.0, "priority": 0}},
    "heater": {"functions": ["consumer", "consumer_ctrl", "consumer_surplus"], "datasource": {"power_in": "sensor.heater"}, "settings": {"power_in_max": 2.0, "priority": 1}},
  },
}


class SurplusLoadsTests(unittest.IsolatedAsyncioTestCase):
  """The surplus_loads arbitrator   behind the quarterpeak_guard arbitrator."""

  QUARTER = 900 * 1000

  def setUp(self) -> None:
    self.hass = FakeHass(
      sensor__pow={"state": "1"},
      sensor__exp={"state": "5.0"},
      sensor__en={"state": "10.0"},
      sensor__inv={"state": "2.0"},
      sensor__pv={"state": "6.0"},
      sensor__bat={"state": "0.0"},
      sensor__soc={"state": "100"},
      sensor__home={"state": "1.0"},
      sensor__car={"state": "0.0"},
      sensor__heater={"state": "0.0"},
      input_select__mode={"state": "quarter_peak_preset"},
      input_number__preset={"state": "2.5"},
    )

  def build(self, plant: dict[str, Any] | None = None, **settings: Any) -> Sequencer:
    sections = {
      "calculators": {
        "measurements": {},
        "solar_surplus": {"input": ["measurements"]},
        "quarterpeak_limit": {"input": ["measurements"], "settings": LIMIT_SETTINGS},
        "quarterpeak_grid": {"rule": "quarterpeak_predict", "input": ["measurements"], "settings": PEAK_SETTINGS},
      },
      "arbitrators": {
        "quarterpeak_guard": {"input": ["measurements", "quarterpeak_limit", "quarterpeak_grid"]},
        "surplus_loads": {"input": ["measurements", "solar_surplus", "quarterpeak_guard"], "settings": settings},
      },
    }
    return calc_sequencer(self.hass, sections, plant or LOAD_PLANT)

  async def decide(self, sequencer: Sequencer, ticks: int = 1) -> dict[str, Any]:
    await sequencer.run(0, float(self.QUARTER))
    self.hass.states["sensor.en"] = {"state": "10.1"}
    for tick in range(1, ticks):
      await sequencer.run(tick, float(self.QUARTER + 60 + 5 * tick))
    return result_of(sequencer, "surplus_loads").value  # type: ignore[union-attr,return-value]

  async def test_the_surplus_switches_the_loads_on_in_priority_order(self) -> None:
    decision = await self.decide(self.build())
    self.assertEqual((decision["reason"], decision["actions"]), ("surplus_on", [{"device": "car", "verb": "on", "target": 4.9}]))

  async def test_the_batteries_charge_first_so_the_loads_get_the_export(self) -> None:
    self.hass.states["sensor.exp"] = {"state": "2.0"}
    decision = await self.decide(self.build())
    self.assertEqual(decision["actions"], [{"device": "car", "verb": "on", "target": 1.9}])

  async def test_a_running_modulated_load_follows_the_surplus(self) -> None:
    self.hass.states["sensor.car"] = {"state": "3.0"}
    self.hass.states["sensor.home"] = {"state": "4.0"}
    self.hass.states["sensor.exp"] = {"state": "1.0"}
    self.hass.states["sensor.pv"] = {"state": "5.0"}
    decision = await self.decide(self.build())
    self.assertEqual((decision["reason"], decision["actions"]), ("surplus_set", [{"device": "car", "verb": "set", "target": 4.0}]))

  async def test_a_switched_load_stays_off_until_its_minimum_time_has_passed(self) -> None:
    sequencer = self.build()
    first = await self.decide(sequencer)
    self.assertEqual([action["device"] for action in first["actions"]], ["car"])
    for tick, at, expected in ((1, 80, ["heater"]), (2, 85, []), (3, 300, ["car"])):
      await sequencer.run(tick, float(self.QUARTER + at))
      decision = result_of(sequencer, "surplus_loads").value  # type: ignore[union-attr]
      self.assertEqual([action["device"] for action in decision["actions"]], expected)

  async def test_the_guard_decides_while_it_is_active_or_blocked(self) -> None:
    self.hass.states["sensor.pow"] = {"state": "6"}
    decision = await self.decide(self.build(), ticks=2)
    self.assertEqual(decision["reason"], "peak_protect")
    self.assertEqual([action["device"] for action in decision["actions"]], ["inv"])
    self.setUp()
    self.hass.states["input_select.mode"] = {"state": "manual_idle"}
    decision = await self.decide(self.build())
    self.assertEqual((decision["reason"], decision["actions"]), ("manual_idle", []))

  async def test_without_loads_or_without_the_guard_result_nothing_is_decided(self) -> None:
    plant = {**LOAD_PLANT, "home": {"total": LOAD_PLANT["home"]["total"]}}
    self.assertEqual((await self.decide(self.build(plant)))["reason"], "no_loads")
    self.hass = FakeHass()
    sequencer = self.build()
    await sequencer.run(0, float(self.QUARTER))
    self.assertIsNone(result_of(sequencer, "surplus_loads"))

  def test_settings_and_devices_are_checked(self) -> None:
    sections = {
      "calculators": {
        "measurements": {},
        "solar_surplus": {"input": ["measurements"]},
        "quarterpeak_limit": {"input": ["measurements"], "settings": LIMIT_SETTINGS},
        "quarterpeak_grid": {"rule": "quarterpeak_predict", "input": ["measurements"], "settings": PEAK_SETTINGS},
      },
      "arbitrators": {"quarterpeak_guard": {"input": ["measurements", "quarterpeak_limit", "quarterpeak_grid"]}},
    }
    cases = {
      "input: quarterpeak_guard is needed": ({"input": ["measurements", "solar_surplus"]}, LOAD_PLANT),
      "settings.charge_min: must be a number of at least 0": ({"input": ["measurements", "solar_surplus", "quarterpeak_guard"], "settings": {"charge_min": -1}}, LOAD_PLANT),
      "load heater.settings.power_in_max: must be a number": (
        {"input": ["measurements", "solar_surplus", "quarterpeak_guard"]},
        {**LOAD_PLANT, "home": {**LOAD_PLANT["home"], "heater": {"functions": ["consumer_ctrl", "consumer_surplus"], "settings": {}}}},
      ),
    }
    for expected, (spec, plant) in cases.items():
      with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
        calc_sequencer(FakeHass(), {**sections, "arbitrators": {**sections["arbitrators"], "surplus_loads": spec}}, plant)


CHARGE_PLANT = {**PLANT, "grid": {"grid": {"datasource": {"power_in": "sensor.pow", "energy_in": "sensor.en", "tariff": "sensor.tar"}}}}


class ChargeTests(unittest.IsolatedAsyncioTestCase):
  """The grid_charge and plan_charge arbitrators behind the quarterpeak_guard and surplus_loads arbitrators."""

  QUARTER = 900 * 1000

  def setUp(self) -> None:
    self.hass = FakeHass(
      sensor__pow={"state": "1"},
      sensor__en={"state": "10.0"},
      sensor__inv={"state": "2.0"},
      sensor__pv={"state": "6.0"},
      sensor__bat={"state": "0.0"},
      sensor__soc={"state": "50"},
      sensor__home={"state": "1.0"},
      sensor__tar={"state": "2"},
      input_select__mode={"state": "quarter_peak_preset"},
      input_select__policy={"state": "tariff_first"},
      input_number__preset={"state": "2.5"},
    )

  def build(self, plan_target: dict[str, Any] | None = None, **settings: Any) -> Sequencer:
    measured = ["measurements", "quarterpeak_limit", "quarterpeak_grid"]
    sections = {
      "calculators": {
        "measurements": {},
        "solar_surplus": {"input": ["measurements"]},
        "current_tariff": {"input": ["measurements"]},
        "quarterpeak_limit": {"input": ["measurements"], "settings": LIMIT_SETTINGS},
        "quarterpeak_grid": {"rule": "quarterpeak_predict", "input": ["measurements"], "settings": PEAK_SETTINGS},
        "battery_plan": {"input": ["measurements", "week_profile", "solar_forecast", "current_tariff"]},
        "aggregate": {"input": ["measurements"]},
        "week_profile": {"input": ["aggregate"]},
        "solar_forecast": {},
      },
      "arbitrators": {
        "quarterpeak_guard": {"input": measured},
        "surplus_loads": {"input": ["measurements", "solar_surplus", "quarterpeak_guard"]},
        "grid_charge": {"input": [*measured, "solar_surplus", "current_tariff", "surplus_loads"], "settings": settings},
        "plan_charge": {"input": [*measured, "battery_plan", "grid_charge"], "settings": {"previous_input": "grid_charge"}},
      },
    }
    sequencer = calc_sequencer(self.hass, sections, CHARGE_PLANT)
    if plan_target is not None:
      rule = next(rule for rule in sequencer.rules if rule.name == "battery_plan")
      rule.__class__ = type("Planned", (rule.__class__,), {"_run": lambda self, state: self._store_result({"plan": None, "target": plan_target})})
    return sequencer

  async def decide(self, sequencer: Sequencer, name: str = "plan_charge", ticks: int = 1) -> dict[str, Any]:
    await sequencer.run(0, float(self.QUARTER))
    self.hass.states["sensor.en"] = {"state": "10.1"}
    for tick in range(1, ticks):
      await sequencer.run(tick, float(self.QUARTER + 60 + 5 * tick))
    return result_of(sequencer, name).value  # type: ignore[union-attr,return-value]

  async def test_the_solar_surplus_charges_the_battery(self) -> None:
    decision = await self.decide(self.build())
    self.assertEqual((decision["reason"], decision["actions"]), ("charge_solar", [{"device": "inv", "verb": "charge", "target": 3.0}]))

  async def test_the_low_tariff_charges_only_in_the_night_boost_mode(self) -> None:
    self.hass.states["sensor.tar"] = {"state": "1"}
    self.assertEqual((await self.decide(self.build()))["reason"], "charge_solar")
    self.setUp()
    self.hass.states["sensor.tar"] = {"state": "1"}
    self.hass.states["input_select.mode"] = {"state": "night_tariff_boost"}
    self.assertEqual((await self.decide(self.build()))["reason"], "charge_tariff")
    self.setUp()
    self.hass.states["sensor.tar"] = {"state": "1"}
    self.hass.states["input_select.mode"] = {"state": "night_tariff_boost"}
    self.hass.states["input_select.policy"] = {"state": "solar_first"}
    self.assertEqual((await self.decide(self.build()))["reason"], "charge_solar")

  async def test_a_full_battery_that_still_charges_is_stopped(self) -> None:
    self.hass.states["sensor.soc"] = {"state": "100"}
    self.hass.states["sensor.bat"] = {"state": "-1.0"}
    decision = await self.decide(self.build())
    self.assertEqual((decision["reason"], decision["actions"]), ("stop_charge", [{"device": "inv", "verb": "idle", "target": 0.0}]))

  async def test_the_plan_charges_when_nothing_else_does(self) -> None:
    self.hass.states["sensor.pv"] = {"state": "0.0"}
    self.assertEqual((await self.decide(self.build({"mode": "auto", "kw": 0.0})))["reason"], "no_loads")
    self.setUp()
    self.hass.states["sensor.pv"] = {"state": "0.0"}
    decision = await self.decide(self.build({"mode": "charge", "kw": 0.5}))
    self.assertEqual((decision["reason"], decision["actions"]), ("charge_plan", [{"device": "inv", "verb": "charge", "target": 0.5}]))

  async def test_the_plan_leaves_a_device_that_already_has_an_action(self) -> None:
    decision = await self.decide(self.build({"mode": "charge", "kw": 0.5}))
    self.assertEqual((decision["reason"], decision["actions"]), ("charge_solar", [{"device": "inv", "verb": "charge", "target": 3.0}]))

  async def test_protection_passes_through(self) -> None:
    self.hass.states["sensor.pow"] = {"state": "6"}
    decision = await self.decide(self.build({"mode": "charge", "kw": 0.5}), ticks=2)
    self.assertEqual(decision["reason"], "peak_protect")
    self.assertNotIn("charge", [action["verb"] for action in decision["actions"]])

  def test_the_plan_target_is_the_slot_that_covers_now(self) -> None:
    from energy.rule_1_calculators.battery_plan.battery_plan import BatteryPlan
    from energy.rule_1_calculators.battery_plan.plan import Plan, PlannedSlot

    plan = Plan((PlannedSlot(3600, 1.0, 1.0, 1.5), PlannedSlot(7200, 1.0, 1.0, 0.0)), None, (3600,))
    self.assertEqual(BatteryPlan._target(plan, 3700), {"mode": "charge", "kw": 1.5})
    self.assertEqual(BatteryPlan._target(plan, 7300), {"mode": "auto", "kw": 0.0})
    self.assertIsNone(BatteryPlan._target(plan, 100))
    self.assertIsNone(BatteryPlan._target(None, 3700))

  def test_settings_and_settings_are_checked(self) -> None:
    for expected, settings in (("settings.policy_entity: nope is not in the settings", {"policy_entity": "nope"}), ("settings.charge_min: must be a number of at least 0", {"charge_min": -1})):
      with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
        self.build(None, **settings)


if __name__ == "__main__":
  unittest.main()


class CostTests(unittest.IsolatedAsyncioTestCase):
  """The cost calculator and the cost_hass actor."""

  AT = datetime.datetime(2024, 1, 3, 12, 0, tzinfo=datetime.UTC).timestamp()
  TOPOLOGY = {
    "grid": {"grid": {"datasource": {"power_in": "sensor.pow", "power_out": "sensor.out", "tariff": "sensor.tar"}}},
    "solar": {"pv1": {"datasource": {"power_out": "sensor.pv1"}}},
    "home": {"total": {"datasource": {"power_in": "sensor.home"}}},
  }

  def build(self, hass: FakeHass, **settings: Any) -> Sequencer:
    sections = {
      "calculators": {"measurements": {}, "current_tariff": {"input": ["measurements"], "settings": {"tariff": NIGHT}}, "cost": {"input": ["measurements", "current_tariff"], "settings": settings}},
      "actors": {"cost_hass": {"input": ["cost"]}},
    }
    return calc_sequencer(hass, sections, self.TOPOLOGY)

  async def test_the_import_cost_is_counted_and_published(self) -> None:
    hass = FakeHass(sensor__pow={"state": "3.6"}, sensor__out={"state": "0"}, sensor__pv1={"state": "0"}, sensor__home={"state": "3.6"})
    sequencer = self.build(hass)
    await sequencer.run(0, self.AT)
    await sequencer.run(1, self.AT + 60)
    state, attributes = hass.written["sensor.ems_cost_day"]
    self.assertEqual(state, 0.019)
    self.assertEqual((attributes or {})["import_kwh"], 0.06)
    self.assertEqual(hass.written["sensor.ems_cost_month"][0], 0.019)

  async def test_a_gap_longer_than_max_gap_is_not_counted(self) -> None:
    hass = FakeHass(sensor__pow={"state": "3.6"}, sensor__out={"state": "0"}, sensor__pv1={"state": "0"}, sensor__home={"state": "3.6"})
    sequencer = self.build(hass)
    await sequencer.run(0, self.AT)
    await sequencer.run(1, self.AT + 3600)
    self.assertEqual(hass.written["sensor.ems_cost_day"][0], 0.0)

  async def test_a_solar_device_without_a_reading_is_warned_once(self) -> None:
    hass = FakeHass(sensor__pow={"state": "3.6"}, sensor__out={"state": "0"}, sensor__home={"state": "3.6"})
    sequencer = self.build(hass)
    with self.assertLogs(level="WARNING") as logs:
      await sequencer.run(0, self.AT)
      await sequencer.run(1, self.AT + 60)
    self.assertEqual(len([line for line in logs.output if "no power_out reading" in line]), 1)
    self.assertIn("sensor.ems_cost_day", hass.written)

  async def test_a_missing_grid_reading_is_warned_once(self) -> None:
    hass = FakeHass(sensor__pow={"state": "3.6"}, sensor__pv1={"state": "0"}, sensor__home={"state": "3.6"})
    sequencer = self.build(hass)
    with self.assertLogs(level="WARNING") as logs:
      await sequencer.run(0, self.AT)
      await sequencer.run(1, self.AT + 60)
    self.assertEqual(len([line for line in logs.output if "no reading of ['grid power_out']" in line]), 1)

  def test_the_file_must_stay_inside_the_project_root(self) -> None:
    with self.assertRaisesRegex(ValueError, "escapes the project root"):
      self.build(FakeHass(), file="../outside.json")

class BillTests(unittest.IsolatedAsyncioTestCase):
  """The bill calculator and the bill_hass actor."""

  AT = datetime.datetime(2024, 1, 3, 12, 0, tzinfo=datetime.UTC).timestamp()
  TOPOLOGY = {"grid": {"grid": {"datasource": {"power_in": "sensor.pow", "power_out": "sensor.out"}}}}

  @staticmethod
  def prices() -> dict[str, Any]:
    supplier = dict.fromkeys(
      ("one_time_discount", "fixed_fee_year", "import_single", "import_day", "import_night", "green_option", "export_single", "export_day", "export_night"), 0
    )
    network = dict.fromkeys(("distribution_single", "distribution_day", "distribution_night", "transport", "meter_reading_year", "capacity_tariff_year"), 0)
    levies = dict.fromkeys(("green_chp", "taxes", "energy_contribution", "energy_fund_month", "federal_excise", "vat"), 0)
    electricity = {"from": "2024-01-01", "supplier": {**supplier, "import_single": 10, "fixed_fee_year": 365}, "network": network, "levies": levies}
    gas = {
      "from": "2024-01-01", "supplier": {"one_time_discount": 0, "fixed_fee_year": 0, "energy": 5},
      "network": {"transport": 0, "distribution": 0, "distribution_year": 0, "meter_rental_year": 0}, "levies": {**levies, "vat": 0},
    }
    calendar = {day: [{"start": "", "end": ""} for _ in range(4)] for day in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
    return {"electricity": [electricity], "gas": [gas], "calendar": calendar, "usage": {"capacity_kw": 0, "gas_kwh_per_m3": 10}}

  def build(self, hass: FakeHass, **settings: Any) -> Sequencer:
    sections = {
      "calculators": {"measurements": {}, "prices": {}, "bill": {"input": ["measurements", "prices"], "settings": {"gas_entity": "sensor.gas", **settings}}},
      "actors": {"bill_hass": {"input": ["bill"]}},
    }
    return calc_sequencer(hass, sections, self.TOPOLOGY)

  def hass(self, prices: bool = True) -> FakeHass:
    hass = FakeHass(sensor__pow={"state": "3.6"}, sensor__out={"state": "0"}, sensor__gas={"state": "100.0"})
    if prices:
      hass.states["sensor.ems_prices"] = {"state": "2", "attributes": self.prices()}
    return hass

  async def test_electricity_and_gas_cost_are_counted_without_and_with_the_fixed_costs(self) -> None:
    hass = self.hass()
    sequencer = self.build(hass)
    await sequencer.run(0, self.AT)
    hass.states["sensor.gas"] = {"state": "100.1"}
    await sequencer.run(1, self.AT + 60)
    state, attributes = hass.written["sensor.ems_bill_elek_variable"]
    self.assertEqual((state, (attributes or {})["import_kwh"]), (0.006, 0.06))
    fraction = (13 * 60 + 1) / 1440
    self.assertAlmostEqual(hass.written["sensor.ems_bill_elek_all_in"][0], 0.006 + fraction, places=3)
    self.assertEqual(hass.written["sensor.ems_bill_gas_variable"][0], 0.05)
    self.assertEqual(hass.written["sensor.ems_bill_gas_all_in"][0], 0.05)

  async def test_a_gas_meter_that_goes_back_is_logged(self) -> None:
    hass = self.hass()
    sequencer = self.build(hass)
    await sequencer.run(0, self.AT)
    hass.states["sensor.gas"] = {"state": "50.0"}
    with self.assertLogs(level="WARNING") as logs:
      await sequencer.run(1, self.AT + 60)
    self.assertIn("gas meter went back", logs.output[0])

  async def test_energy_without_prices_is_counted_as_unpriced(self) -> None:
    hass = self.hass(prices=False)
    sequencer = self.build(hass)
    await sequencer.run(0, self.AT)
    await sequencer.run(1, self.AT + 60)
    state, attributes = hass.written["sensor.ems_bill_elek_variable"]
    self.assertEqual((state, (attributes or {})["unpriced_kwh"]), (0.0, 0.06))

  async def test_the_totals_start_again_on_a_new_day(self) -> None:
    hass = self.hass()
    sequencer = self.build(hass)
    await sequencer.run(0, self.AT)
    await sequencer.run(1, self.AT + 60)
    await sequencer.run(2, self.AT + 86400)
    await sequencer.run(3, self.AT + 86460)
    state, attributes = hass.written["sensor.ems_bill_elek_variable"]
    self.assertEqual((state, (attributes or {})["day"]), (0.006, "2024-01-04"))

  def test_the_file_must_stay_inside_the_project_root(self) -> None:
    with self.assertRaisesRegex(ValueError, "escapes the project root"):
      self.build(FakeHass(), file="../outside.json")


class ResultLogTests(unittest.TestCase):
  """The result_log actor."""

  def build(self, **settings: Any) -> Sequencer:
    sections = {"calculators": {"measurements": {}}, "actors": {"result_log": {"input": ["measurements"], "settings": settings}}}
    return calc_sequencer(FakeHass(), sections)

  def test_the_file_is_required_and_must_stay_inside_the_project_root(self) -> None:
    with self.assertRaisesRegex(ValueError, "file: required text"):
      self.build()
    with self.assertRaisesRegex(ValueError, "escapes the project root"):
      self.build(file="../outside.jsonl")

  def test_max_mb_must_be_a_number_above_zero(self) -> None:
    with self.assertRaisesRegex(ValueError, "max_mb: must be a number above 0"):
      self.build(file="log.jsonl", max_mb=0)

  def test_levels_are_checked(self) -> None:
    with self.assertRaisesRegex(ValueError, "levels: must map an input name"):
      self.build(file="log.jsonl", levels={"measurements": "loud"})
    with self.assertRaisesRegex(ValueError, "levels: must map an input name"):
      self.build(file="log.jsonl", levels={"other": "debug"})

  def test_report_follows_the_rule_snapshot_and_its_level(self) -> None:
    store = ResultStore()
    store.put("rule", {"a": 1}, 1, 1.0, 2)
    self.assertEqual(store.report("rule", "info"), {"a": 1})
    store.add_reporter("rule", lambda level: {"level": level})
    self.assertEqual(store.report("rule", "debug"), {"level": "debug"})
    self.assertIsNone(store.report("missing", "info"))

  def test_append_line_rotates_to_one_old_file(self) -> None:
    with tempfile.TemporaryDirectory() as folder:
      path = Path(folder) / "sub" / "log.jsonl"
      for number in range(5):
        append_line(path, f"line{number}", 10)
      self.assertEqual(path.read_text(encoding="utf-8").splitlines(), ["line4"])
      self.assertEqual(path.with_name("log.jsonl.1").read_text(encoding="utf-8").splitlines(), ["line3"])
