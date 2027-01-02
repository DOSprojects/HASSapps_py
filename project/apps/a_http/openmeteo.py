"""Open-Meteo: weather and air-quality application.

Polls the Open-Meteo weather and air-quality services for the project location and publishes the readings to the ``sensor.ometeo_*`` and
``sensor.oairq_*`` entities. A reading that is missing or ``null`` in the answer leaves its sensor unchanged.

Public API:

  - ``AppOpenMeteo``: fetches and publishes the measurements:

    - ``on_weather(data)``: fetch the current weather and publish every field, the cloud cover with its forecast and the wind direction
    - ``on_air(data)``: fetch the current air quality and publish every field

Settings:

  - ``panel``: the solar panel orientation in degrees, ``tilt`` and ``azimuth`` (defaults 47 and 60), used for the tilted irradiance.
  - ``cloud_tag``: the ``mem`` tag that receives the hourly cloud forecast for other apps; an empty tag stores none (default ``mem.clouds_forecast``).
  - ``http``: the settings of the HTTP calls (defaults ``timeout`` 8, ``retries`` 1, ``retry_delay`` 2, ``fail_after`` 3, ``retry`` 5, ``retry_max`` 120).
  - ``location``: ``latitude`` and ``longitude`` are read from the project configuration; a missing key fails at start.

Events:

  - ``sensor.ometeo_*``, written: the weather readings, the timestamp sensors, ``sensor.ometeo_clouds`` (the cloud cover, with the attributes ``today`` and ``tomorrow``
    holding 24 hourly values), ``sensor.ometeo_winddirection`` (degrees) and ``sensor.ometeo_windcardinal`` (compass point).
  - ``sensor.oairq_*``, written: the air-quality readings and the timestamp sensors.
  - ``mem.clouds_forecast`` (the ``cloud_tag`` setting), written: the payload is ``{start, step, clouds}``.

Behavior:

  - The weather is fetched every 600 seconds with offset 5, the air quality every 600 seconds with offset 15.
  - The queries request the published readings, plus the cloud cover and the wind direction of the weather answer.
  - A failed request publishes nothing; the health report expects each service every 3000 seconds (``http:api.open-meteo.com``, ``http:air-quality-api.open-meteo.com``).
  - A reading that fails is logged and does not stop the other readings.
  - The forecast is in GMT and each hour is the mean of the hour that ends at its label, so the first slot ``start`` is one hour before the first label. Hours from the
    first missing value on are dropped, and nothing is stored when no complete first hour exists.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

# OWN MODULES
from core import App, AppConfig, TrigEvery
from core.utils import is_number
from integrations.http_call.steps import fetch_http
from modules.steps import steps_base, steps_buffer, steps_entities, steps_meteo
from modules.steps.steps_base import PipelineState, StopType

# =============================================================================
# GLOBALS
# =============================================================================
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
Sensor = tuple[str, str]
"""Published reading: key in the answer and entity ID."""

WEATHER_SENSORS: tuple[Sensor, ...] = (
  ("temperature_2m", "sensor.ometeo_temp"),
  ("relative_humidity_2m", "sensor.ometeo_humidity"),
  ("dew_point_2m", "sensor.ometeo_dewpoint"),
  ("apparent_temperature", "sensor.ometeo_tempf"),
  ("precipitation_probability", "sensor.ometeo_precipitation_prob"),
  ("precipitation", "sensor.ometeo_precipitation"),
  ("weather_code", "sensor.ometeo_wid"),
  ("pressure_msl", "sensor.ometeo_pressure"),
  ("visibility", "sensor.ometeo_visibility"),
  ("evapotranspiration", "sensor.ometeo_evapotransp"),
  ("et0_fao_evapotranspiration", "sensor.ometeo_evapotransp_et0"),
  ("wind_speed_10m", "sensor.ometeo_windspeed"),
  ("wind_gusts_10m", "sensor.ometeo_windgust"),
  ("soil_temperature_0cm", "sensor.ometeo_temperature_soil0"),
  ("soil_moisture_0_to_1cm", "sensor.ometeo_moisture_soil01"),
  ("uv_index", "sensor.ometeo_uvi"),
  ("cape", "sensor.ometeo_cape"),
  ("freezing_level_height", "sensor.ometeo_height_freeze"),
  ("shortwave_radiation", "sensor.ometeo_shortwave_radiation"),
  ("direct_radiation", "sensor.ometeo_direct_radiation"),
  ("diffuse_radiation", "sensor.ometeo_diffuse_radiation"),
  ("direct_normal_irradiance", "sensor.ometeo_direct_normal_irradiance"),
  ("global_tilted_irradiance", "sensor.ometeo_global_tilted_irradiance"),
  ("terrestrial_radiation", "sensor.ometeo_terrestrial_radiation"),
)
"""Weather readings and their sensors."""

AIR_SENSORS: tuple[Sensor, ...] = (
  ("european_aqi", "sensor.oairq_quality"),
  ("european_aqi_pm10", "sensor.oairq_quality_pm10"),
  ("european_aqi_pm2_5", "sensor.oairq_quality_pm2_5"),
  ("european_aqi_nitrogen_dioxide", "sensor.oairq_quality_no2"),
  ("european_aqi_sulphur_dioxide", "sensor.oairq_quality_so2"),
  ("european_aqi_ozone", "sensor.oairq_quality_o3"),
  ("pm10", "sensor.oairq_pm10"),
  ("pm2_5", "sensor.oairq_pm2_5"),
  ("carbon_monoxide", "sensor.oairq_co"),
  ("carbon_dioxide", "sensor.oairq_co2"),
  ("nitrogen_dioxide", "sensor.oairq_no2"),
  ("sulphur_dioxide", "sensor.oairq_so2"),
  ("ammonia", "sensor.oairq_nh3"),
  ("ozone", "sensor.oairq_o3"),
  ("aerosol_optical_depth", "sensor.oairq_od_aerosol"),
  ("dust", "sensor.oairq_dust"),
  ("alder_pollen", "sensor.oairq_p_els"),
  ("birch_pollen", "sensor.oairq_p_berk"),
  ("grass_pollen", "sensor.oairq_p_gras"),
  ("mugwort_pollen", "sensor.oairq_p_bijvoet"),
)
"""Air-quality readings published as plain sensors."""


# =============================================================================
# APP CLASS
# =============================================================================
class AppOpenMeteo(App):
  """Fetch and publish Open-Meteo weather and air-quality measurements."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    ``panel`` is the solar panel orientation in degrees, used for the tilted irradiance. ``cloud_tag`` is the ``mem`` tag that receives the hourly cloud
        forecast for other apps; an empty tag stores none. ``http`` holds the settings of the HTTP calls.

    Returns:
      AppConfig: Configuration used when creating the application.
    """
    return AppConfig(
      log_file="/applog/openmeteo.log",
      log_level="INFO",
      settings={
        "panel": {"tilt": 47, "azimuth": 60},
        "cloud_tag": "mem.clouds_forecast",
        "http": {"timeout": 8, "retries": 1, "retry_delay": 2, "fail_after": 3, "retry": 5, "retry_max": 120},
      },
    )

  def initialize(self) -> None:
    """Build the weather and air-quality queries from the project location and register both timers.

    The queries request the published readings, plus the cloud cover and wind direction of the weather answer.
    """
    location = self.ctx.store.config["location"]
    panel = self.ctx.config.settings["panel"]
    where = {"latitude": location["latitude"], "longitude": location["longitude"]}
    weather_keys = [key for key, _ in WEATHER_SENSORS] + ["cloud_cover", "wind_direction_10m"]
    air_keys = [key for key, _ in AIR_SENSORS]
    self.ctx.state["weather_query"] = {**where, "tilt": panel["tilt"], "azimuth": panel["azimuth"], "current": ",".join(weather_keys), "hourly": "cloud_cover"}
    self.ctx.state["air_query"] = {**where, "current": ",".join(air_keys)}
    self.ctx.link.expect("http:api.open-meteo.com", 5 * 600)
    self.ctx.link.expect("http:air-quality-api.open-meteo.com", 5 * 600)
    self.add_handle("weather", TrigEvery(5, 600), AppOpenMeteo.on_weather)
    self.add_handle("air", TrigEvery(15, 600), AppOpenMeteo.on_air)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def on_weather(self, _: dict[str, Any]) -> None:
    """Fetch the current weather and publish every field, the cloud cover with its forecast, and the wind direction as degrees and text.

    The hourly cloud forecast is also stored in the ``mem`` tag ``cloud_tag``.

    Args:
      _: Timer payload, unused by this callback.
    """
    state = await self._fetch("openmeteo_weather", WEATHER_URL, self.ctx.state["weather_query"])
    if state is None:
      return
    self._publish_timestamp("openmeteo_weather_timestamp")
    self._publish(state, WEATHER_SENSORS)
    self._store_clouds(state.state["payload"].get("hourly"))
    # cloud cover with the hourly forecast of today and tomorrow
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="cloud_cover", stop_type=StopType.SILENT)
      AppOpenMeteo._step_cloud(state)
      steps_entities.set_sensor_attr(state, entity_id="sensor.ometeo_clouds")
    # wind direction in degrees and as compass point
    with steps_base.section(state, log=True):
      steps_buffer.dict_get(state, key="wind_direction_10m", stop_type=StopType.SILENT)
      steps_entities.set_sensor(state, entity_id="sensor.ometeo_winddirection")
      steps_meteo.to_compass(state)
      steps_entities.set_sensor(state, entity_id="sensor.ometeo_windcardinal")

  async def on_air(self, _: dict[str, Any]) -> None:
    """Fetch the current air quality and publish every field.

    Args:
      _: Timer payload, unused by this callback.
    """
    state = await self._fetch("openmeteo_air", AIR_URL, self.ctx.state["air_query"])
    if state is None:
      return
    self._publish_timestamp("openmeteo_air_timestamp")
    self._publish(state, AIR_SENSORS)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local steps
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _store_clouds(self, hourly: Any) -> None:
    """Store the hourly cloud cover in ``mem`` as ``{start, step, clouds}``, unless the tag setting is empty or the answer holds no usable hours.

    The answer is in GMT, and each hour is the mean of the hour that ends at its label, so the first slot starts one hour before the first label.
    Hours from the first missing value on are dropped. Nothing is stored when no complete first hour exists.

    Args:
      hourly: ``hourly`` part of the answer with ``time`` labels and ``cloud_cover`` percentages.
    """
    tag = self.ctx.config.settings["cloud_tag"]
    if not tag:
      return
    labels, clouds = (hourly.get("time"), hourly.get("cloud_cover")) if isinstance(hourly, dict) else (None, None)
    stamps: list[int] = []
    values: list[float] = []
    truncated = ""
    if isinstance(labels, list) and isinstance(clouds, list):
      for index, (label, cloud) in enumerate(zip(labels, clouds, strict=False)):
        try:
          stamp = int(datetime.strptime(label, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC).timestamp())
        except (TypeError, ValueError):
          truncated = f"bad time label {label!r} at index {index}"
          break
        if not is_number(cloud):
          truncated = f"cloud cover {cloud!r} at index {index} is no number"
          break
        if stamps and stamp - stamps[-1] != 3600:
          truncated = f"gap in the time labels at index {index} ({label!r})"
          break
        stamps.append(stamp)
        values.append(cloud)
    if stamps and truncated:
      self.logger.warning("Open-Meteo hourly clouds cut to %d hours: %s", len(stamps), truncated)
    if not stamps:
      self.logger.warning("Open-Meteo answer has no usable hourly clouds; forecast not stored")
      return
    forecast = PipelineState.init_pipeline(self, {"start": stamps[0] - 3600, "step": 3600, "clouds": values}, trigger="openmeteo_clouds")
    with steps_base.section(forecast, log=True):
      steps_entities.set_state(forecast, entity_id=tag)

  @staticmethod
  def _publish(state: PipelineState, sensors: tuple[Sensor, ...]) -> None:
    """Publish each reading from the buffer; a missing or failing reading is logged and does not stop the others.

    Args:
      state: State of the run with the current values in ``buffer``.
      sensors: Readings to publish.
    """
    for key, entity in sensors:
      with steps_base.section(state, log=True):
        steps_buffer.dict_get(state, key=key, stop_type=StopType.SILENT)
        steps_entities.set_sensor(state, entity_id=entity)

  @staticmethod
  def _step_cloud(state: PipelineState) -> None:
    """Turn the cloud cover in ``data`` into a sensor payload with the hourly cloud cover of today and tomorrow as attributes.

    Args:
      state: State whose data is the current cloud cover and whose ``payload`` variable is the weather answer.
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

  async def _fetch(self, trigger: str, url: str, query: dict[str, Any]) -> PipelineState | None:
    """Fetch one service into a new pipeline state.

    Args:
      trigger: Name of the run, used in log messages.
      url: Service URL.
      query: Query parameters of the request.

    Returns:
      PipelineState | None: State with the answer in ``data`` and the current values in ``buffer``, or ``None`` when the request failed.
    """
    state = PipelineState.init_pipeline(self, None, trigger=trigger)
    async with steps_base.asection(state, log=True):
      await fetch_http(state=state, url=url, query=query, accept=lambda payload: isinstance(payload, dict), **self.ctx.config.settings["http"])
    if state.stop != StopType.OK:
      return None
    state.state["payload"] = state.data
    state.logger.debug("%s payload: %s", trigger, state.data)
    state.buffer = state.data.get("current", {})
    return state

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _publish_timestamp(self, trigger: str) -> None:
    """Publish the time of the fetch and the seconds since the previous one.

    Args:
      trigger: Name of the run, used in log messages.
    """
    state = PipelineState.init_pipeline(self, self.ctx.store.local_time.now().isoformat(), trigger=trigger)
    with steps_base.section(state, log=True):
      steps_entities.set_timestamp(state, prefix="sensor.ometeo")
