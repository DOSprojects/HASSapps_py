"""PWS: personal weather station HTTP application.

Processes personal weather station payloads and publishes converted measurements to Home Assistant.

Public API:

  - ``AppPws``: converts and publishes one station payload:

    - ``on_pws(data)``: convert the payload and publish its measurements

Settings:

  - ``average_points``: the number of readings in the rolling mean of wind speed and gust (default 10).
  - ``endpoint``: the HTTP listener: ``path`` (default ``api/hassapps_py/pwsdata``), ``method`` (``POST``), ``min_interval`` (60 seconds) and ``expect_every`` (300 seconds).

Events:

  - The ``pws`` endpoint, listened to: the payload keys used are ``dateutc``, ``tempinf``, ``humidityin``, ``tempf``, ``humidity``, ``baromrelin``, ``baromabsin``,
    ``winddir``, ``windspeedmph``, ``windgustmph``, ``maxdailygust``, ``rainratein``, ``eventrainin``, ``hourlyrainin``, ``dailyrainin``, ``weeklyrainin``,
    ``monthlyrainin``, ``yearlyrainin``, ``totalrainin``, ``solarradiation``, ``uv``, ``vpd`` and ``wh65batt``.
  - ``sensor.pws_*``, written: the timestamp, the indoor and outdoor temperature, humidity and dewpoint, the pressure, the wind (direction, compass point, speed,
    mean speed, chill, gust, mean gust, daily gust), the rain (rate, event, hour, day, week, month, year, total), the solar radiation, the UV index, the vapor pressure
    deficit and the battery.

Behavior:

  - The imperial units of the station are converted: Fahrenheit to Celsius, inch of mercury and vapor pressure to hPa (factor 33.8639), mph to km/h and inch to mm.
  - The dewpoint and the wind chill are computed from the converted temperature, humidity and wind; a missing input gives no value.
  - A measurement that is missing or fails is logged and does not stop the others.
  - The battery value is converted to ``90 - value * 100``.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from typing import Any

# OWN MODULES
from core import App, AppConfig
from integrations.http_listen import TrigHttpListen
from modules.steps import steps_base, steps_buffer, steps_conversion, steps_entities, steps_meteo, steps_stat

# =============================================================================
# GLOBALS
# =============================================================================


# =============================================================================
# APP CLASS
# =============================================================================
class AppPws(App):
  """Process personal weather station HTTP payloads into Home Assistant states."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  wind_mean: steps_stat.RollingAverage
  gust_mean: steps_stat.RollingAverage

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      log_file="/applog/pws.log",
      log_level="INFO",
      settings={"average_points": 10, "endpoint": {"path": "api/hassapps_py/pwsdata", "method": "POST", "min_interval": 60, "expect_every": 300}},
    )

  def initialize(self) -> None:
    """Register triggers and initialize per-application state and integrations."""
    points = int(self.ctx.config.settings.get("average_points", 10))
    self.wind_mean = steps_stat.rolling_average(size=points, digits=1)
    self.gust_mean = steps_stat.rolling_average(size=points, digits=1)
    self.add_handle("pws", TrigHttpListen(endpoint="pws", **self.ctx.config.settings["endpoint"]), AppPws.on_pws)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def on_pws(self, data: dict[str, Any]) -> None:
    """Convert the personal weather station payload and publish its measurements.

    Args:
      data (dict[str, Any]): HTTP request payload from the ``pws`` endpoint.
    """
    state = steps_base.PipelineState.init_pipeline(self, data, trigger="pws")
    state.logger.debug("pws payload: %s", data)
    steps_buffer.init_buffer(state)
    # TIMESTAMP
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="dateutc")
      steps_conversion.timestr_to_tstamp(state, pattern="%Y-%m-%d %H:%M:%S")
      steps_conversion.tstamp_to_timestr(state)
      steps_entities.set_timestamp(state, prefix="sensor.pws")
    # INDOOR TEMPERATURE, HUMIDITY, AND DEWPOINT
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="tempinf")
      steps_conversion.float_o_scale(state, offset1=-32, scale=1 / 1.8, offset2=0, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_in_temp")
    t_in = state.data if state.stop == steps_base.StopType.OK else None
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="humidityin")
      steps_conversion.to_int(state)
      steps_entities.set_sensor(state, entity_id="sensor.pws_in_humidity")
    h_in = state.data if state.stop == steps_base.StopType.OK else None
    with steps_base.section(state, log=True):
      steps_base.apply_function(state, steps_meteo.dewpoint, t_in, h_in)
      steps_entities.set_sensor(state, entity_id="sensor.pws_in_dewpoint")
    # OUTDOOR TEMPERATURE, HUMIDITY, AND DEWPOINT
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="tempf")
      steps_conversion.float_o_scale(state, offset1=-32, scale=1 / 1.8, offset2=0, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_temp")
    t_out = state.data if state.stop == steps_base.StopType.OK else None
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="humidity")
      steps_conversion.to_int(state)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_humidity")
    h_out = state.data if state.stop == steps_base.StopType.OK else None
    with steps_base.section(state, log=True):
      steps_base.apply_function(state, steps_meteo.dewpoint, t_out, h_out)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_dewpoint")
    # BAROMETRIC PRESSURE
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="baromrelin")
      steps_conversion.float_scale(state, scale=33.8639, digits=0)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_pressure")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="baromabsin")
      steps_conversion.float_scale(state, scale=33.8639, digits=0)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_pressure_a")
    # WIND DIRECTION, SPEED, GUST, AND CHILL
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="winddir")
      steps_conversion.to_int(state)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_winddirection")
    direction = state.data if state.stop == steps_base.StopType.OK else None
    with steps_base.section(state, log=True):
      steps_base.apply_function(state, steps_meteo.compass_point, direction)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_windcardinal")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="windspeedmph")
      steps_conversion.float_scale(state, scale=1 / 0.62150404, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_windspeed")
    wind = state.data if state.stop == steps_base.StopType.OK else None
    with steps_base.section(state, log=True):
      state.data = wind
      self.wind_mean(state)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_windspeed_mean")
    with steps_base.section(state, log=True):
      steps_base.apply_function(state, steps_meteo.windchill, t_out, wind)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_windchill")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="windgustmph")
      steps_conversion.float_scale(state, scale=1 / 0.62150404, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_windgust")
    gust = state.data if state.stop == steps_base.StopType.OK else None
    with steps_base.section(state, log=True):
      state.data = gust
      self.gust_mean(state)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_windgust_mean")
    # RAIN AND PRECIPITATION
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="maxdailygust")
      steps_conversion.float_scale(state, scale=25.4, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_windgust_d")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="rainratein")
      steps_conversion.float_scale(state, scale=25.4, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_rain")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="eventrainin")
      steps_conversion.float_scale(state, scale=25.4, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_rain_evt")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="hourlyrainin")
      steps_conversion.float_scale(state, scale=25.4, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_rain_h")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="dailyrainin")
      steps_conversion.float_scale(state, scale=25.4, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_rain_d")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="weeklyrainin")
      steps_conversion.float_scale(state, scale=25.4, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_rain_w")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="monthlyrainin")
      steps_conversion.float_scale(state, scale=25.4, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_rain_m")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="yearlyrainin")
      steps_conversion.float_scale(state, scale=25.4, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_rain_y")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="totalrainin")
      steps_conversion.float_scale(state, scale=25.4, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_rain_t")
    # SOLAR RADIATION, UV INDEX, VAPOR PRESSURE DEFICIT, AND BATTERY
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="solarradiation")
      steps_conversion.to_float(state, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_solrad")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="uv")
      steps_conversion.to_int(state)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_uvi")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="vpd")
      steps_conversion.float_scale(state, scale=33.8639, digits=1)
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_vpd")
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="wh65batt")
      steps_conversion.to_int(state)
      state.data = 90 - state.data * 100
      steps_entities.set_sensor(state, entity_id="sensor.pws_out_batt")
