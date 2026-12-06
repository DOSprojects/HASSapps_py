"""Open-Meteo weather and air-quality application.

Polls the Open-Meteo weather and air-quality services for the project location and publishes the readings to the ``sensor.ometeo_*`` and
``sensor.oairq_*`` entities. A reading that is missing or ``null`` in the answer leaves its sensor unchanged.
"""

# =============================================================================
# IMPORTS
# =============================================================================
from __future__ import annotations

from datetime import datetime
from typing import Any

from core import App, AppConfig, TrigEvery
from integrations.hass.steps import set_sensor, set_sensor_attr, set_timestamp
from integrations.http_call.steps import fetch_http
from modules.steps import steps_base, steps_buffer, steps_conversion, steps_meteo
from modules.steps.steps_base import PipelineState, StopType

# =============================================================================
# GLOBALS
# =============================================================================
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
WEATHER_INTERVAL = 661
AIR_INTERVAL = 662
WEATHER_FIELDS = (
  "temperature_2m,relative_humidity_2m,dew_point_2m,apparent_temperature,precipitation_probability,precipitation,weather_code,pressure_msl,"
  "surface_pressure,cloud_cover,visibility,evapotranspiration,et0_fao_evapotranspiration,wind_speed_10m,wind_direction_10m,wind_gusts_10m,"
  "soil_temperature_0cm,soil_moisture_0_to_1cm,uv_index,uv_index_clear_sky,cape,freezing_level_height,shortwave_radiation,direct_radiation,"
  "diffuse_radiation,direct_normal_irradiance,global_tilted_irradiance,terrestrial_radiation"
)
AIR_FIELDS = (
  "european_aqi,european_aqi_pm10,european_aqi_pm2_5,european_aqi_nitrogen_dioxide,european_aqi_sulphur_dioxide,european_aqi_ozone,pm10,pm2_5,"
  "carbon_monoxide,carbon_dioxide,nitrogen_dioxide,sulphur_dioxide,ammonia,ozone,aerosol_optical_depth,dust,alder_pollen,birch_pollen,"
  "grass_pollen,mugwort_pollen"
)


# =============================================================================
# APP CLASS
# =============================================================================
class AppOpenMeteo(App):
  """Fetch and publish Open-Meteo weather and air-quality measurements."""

  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    ``panel`` is the solar panel orientation in degrees, used for the tilted irradiance. ``http`` holds the settings of the HTTP calls.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      log_file="/applog/openmeteo.log",
      log_level="INFO",
      settings={
        "panel": {"tilt": 47, "azimuth": 60},
        "http": {"timeout": 8, "retries": 1, "retry_delay": 2, "fail_after": 3, "retry": 5, "retry_max": 120},
      },
    )

  def initialize(self) -> None:
    """Build the weather and air-quality queries from the project location and register both timers."""
    location = self.ctx.store.config["location"]
    panel = self.ctx.config.settings["panel"]
    where = {"latitude": location["latitude"], "longitude": location["longitude"]}
    self.ctx.state["weather_query"] = {**where, "tilt": panel["tilt"], "azimuth": panel["azimuth"], "current": WEATHER_FIELDS, "hourly": "cloud_cover"}
    self.ctx.state["air_query"] = {**where, "current": AIR_FIELDS}
    self.ctx.engine.link_expect("http:api.open-meteo.com", 5 * WEATHER_INTERVAL)
    self.ctx.engine.link_expect("http:air-quality-api.open-meteo.com", 5 * AIR_INTERVAL)
    self.add_handle("weather", TrigEvery(0, WEATHER_INTERVAL), on_weather)
    self.add_handle("air", TrigEvery(1, AIR_INTERVAL), on_air)


# =============================================================================
# HELPERS
# =============================================================================
async def _fetch(app: AppOpenMeteo, trigger: str, url: str, query: dict[str, Any]) -> PipelineState | None:
  """Fetch one service into a new pipeline state.

  Args:
    app (AppOpenMeteo): Application whose context holds the settings and the Home Assistant client.
    trigger (str): Name of the run, used in log messages.
    url (str): Service URL.
    query (dict[str, Any]): Query parameters of the request.

  Returns:
    PipelineState | None: State with the answer in ``data`` and the current values in ``buffer``, or ``None`` when the request failed.
  """
  state = PipelineState.from_data(None, trigger=trigger, context=app.ctx.state)
  state.logger = app.ctx.logger
  async with steps_base.asection(state, log=True):
    await fetch_http(state=state, url=url, query=query, accept=lambda payload: isinstance(payload, dict), **app.ctx.config.settings["http"])
  if state.stop != StopType.OK:
    return None
  state.state["payload"] = state.data
  state.buffer = state.data.get("current", {})
  return state


def _step_cloud(state: PipelineState) -> None:
  """Turn the cloud cover in ``data`` into a sensor payload with the hourly cloud cover of today and tomorrow as attributes.

  Args:
    state (PipelineState): State whose data is the current cloud cover and whose ``payload`` variable is the weather answer.
  """
  hourly = state.state["payload"].get("hourly") or {}
  times = [text for text in hourly.get("time", []) if isinstance(text, str) and "T" in text]
  # the first two dates of the answer are today and tomorrow
  dates = list(dict.fromkeys(text.split("T", 1)[0] for text in times))[:2]
  attr: dict[str, list[Any]] = {"today": [None] * 24, "tomorrow": [None] * 24}
  for text, cloud in zip(hourly.get("time", []), hourly.get("cloud_cover", []), strict=False):
    if not isinstance(text, str) or "T" not in text:
      continue
    date, clock = text.split("T", 1)
    if len(clock) < 5 or not clock[:2].isdigit() or int(clock[:2]) > 23:
      continue
    if len(dates) >= 1 and date == dates[0]:
      attr["today"][int(clock[:2])] = cloud
    elif len(dates) >= 2 and date == dates[1]:
      attr["tomorrow"][int(clock[:2])] = cloud
  state.data = {"state": state.data, "attr": attr}


def _publish_timestamp(app: AppOpenMeteo, trigger: str) -> None:
  """Publish the time of the fetch and the seconds since the previous one.

  Args:
    app (AppOpenMeteo): Application whose context holds the Home Assistant client and the time zone.
    trigger (str): Name of the run, used in log messages.
  """
  state = PipelineState.from_data(app.ctx.store.local_time.now().isoformat(), trigger=trigger, context=app.ctx.state)
  state.logger = app.ctx.logger
  with steps_base.section(state, log=True):
    set_timestamp(state, prefix="sensor.ometeo")


# =============================================================================
# CALLBACKS
# =============================================================================
async def on_weather(app: AppOpenMeteo, _: dict[str, Any]) -> None:
  """Fetch the current weather and publish every field, the cloud cover with its forecast, and the wind direction as degrees and text.

  Args:
    app (AppOpenMeteo): Application receiving the periodic callback.
    _ (dict[str, Any]): Timer payload, unused by this callback.
  """
  state = await _fetch(app, "openmeteo_weather", WEATHER_URL, app.ctx.state["weather_query"])
  if state is None:
    return
  _publish_timestamp(app, "openmeteo_weather_timestamp")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="temperature_2m", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_temp")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="relative_humidity_2m", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_humidity")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="dew_point_2m", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_dewpoint")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="apparent_temperature", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_tempf")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="precipitation_probability", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_precipitation_prob")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="precipitation", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_precipitation")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="weather_code", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_wid")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="pressure_msl", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_pressure")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="visibility", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_visibility")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="evapotranspiration", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_evapotransp")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="et0_fao_evapotranspiration", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_evapotransp_et0")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="wind_speed_10m", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_windspeed")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="wind_gusts_10m", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_windgust")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="soil_temperature_0cm", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_temperature_soil0")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="soil_moisture_0_to_1cm", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_moisture_soil01")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="uv_index", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_uvi")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="cape", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_cape")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="freezing_level_height", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_height_freeze")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="shortwave_radiation", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_shortwave_radiation")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="direct_radiation", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_direct_radiation")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="diffuse_radiation", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_diffuse_radiation")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="direct_normal_irradiance", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_direct_normal_irradiance")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="global_tilted_irradiance", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_global_tilted_irradiance")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="terrestrial_radiation", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_terrestrial_radiation")
  # cloud cover with the hourly forecast of today and tomorrow
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="cloud_cover", stop_type=StopType.SILENT)
    _step_cloud(state)
    set_sensor_attr(state, entity_id="sensor.ometeo_clouds")
  # wind direction in degrees and as compass point
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="wind_direction_10m", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.ometeo_winddirection")
    steps_meteo.to_compass(state)
    set_sensor(state, entity_id="sensor.ometeo_windcardinal")


async def on_air(app: AppOpenMeteo, _: dict[str, Any]) -> None:
  """Fetch the current air quality and publish every field.

  Args:
    app (AppOpenMeteo): Application receiving the periodic callback.
    _ (dict[str, Any]): Timer payload, unused by this callback.
  """
  state = await _fetch(app, "openmeteo_air", AIR_URL, app.ctx.state["air_query"])
  if state is None:
    return
  _publish_timestamp(app, "openmeteo_air_timestamp")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="european_aqi", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_quality")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="european_aqi_pm10", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_quality_pm10")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="european_aqi_pm2_5", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_quality_pm2_5")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="european_aqi_nitrogen_dioxide", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_quality_no2")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="european_aqi_sulphur_dioxide", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_quality_so2")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="european_aqi_ozone", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_quality_o3")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="pm10", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_pm10")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="pm2_5", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_pm2_5")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="carbon_monoxide", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_co")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="carbon_dioxide", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_co2")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="nitrogen_dioxide", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_no2")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="sulphur_dioxide", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_so2")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="ammonia", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_nh3")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="ozone", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_o3")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="aerosol_optical_depth", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_od_aerosol")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="dust", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_dust")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="alder_pollen", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_p_els")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="birch_pollen", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_p_berk")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="grass_pollen", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_p_gras")
  with steps_base.section(state, log=True):
    steps_buffer.dict_get(state, key="mugwort_pollen", stop_type=StopType.SILENT)
    set_sensor(state, entity_id="sensor.oairq_p_bijvoet")
