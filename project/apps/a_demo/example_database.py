"""Database example: keep a history of the electricity month peaks and report the latest two records.

One trigger fires when ``sensor.dsmr_elek_quart_month`` changes. The DSMR app publishes the month peaks as attributes of that sensor. The change
appends one record to the ``peak_history`` table: the newest month, its peak and the mean of the latest 12 months. Records are never updated or
removed, so each one is a persistent entry. A timer reads the last two records back and logs them.

Needs a ``main`` connection under ``integrations.database.connections`` in ``project.yaml``, for example
``{main: {backend: sqlite, path: db_sqlite/hassapps.db}}``.

Public API:

  - ``AppExampleDatabase``: stores and reports the peak records:

    - ``on_store(data)``: append a record with the newest month peak and the mean of the latest 12 months
    - ``on_report(data)``: log the last two stored records

Settings:

  - ``database``: the name of the database connection (default ``main``).
  - ``sensor``: the sensor that carries the month peaks (default ``sensor.dsmr_elek_quart_month``).
  - ``min_interval``: seconds between two accepted changes of the sensor (default 60).
  - ``report.offset`` and ``report.interval``: the offset and the interval in seconds of the report timer (defaults 15 and 60).

Events:

  - ``sensor.dsmr_elek_quart_month`` (the ``sensor`` setting), listened to: the ``peaks`` attribute of ``new_state`` holds the month peaks.
    Each peak has the keys ``m`` (month), ``t`` (time) and ``v`` (value).

Behavior:

  - The ``peak_history`` table is created on first use. A record holds the logged time, the month, the peak time, the peak and ``mean12``.
  - ``mean12`` is the mean of the latest 12 months, and None when fewer than 12 months are known.
  - A state change without month peaks, or with malformed ones, stops the pipeline with an error and stores nothing.
  - The report logs a message when no record is stored yet.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import time
from typing import Any

# OWN MODULES
from core import App, AppConfig, TrigEvery, TrigState
from integrations.database import Database, DatabaseManager
from integrations.database.steps import read_data, write_data
from modules.steps import steps_base
from modules.steps.steps_base import PipelineState, PipelineStop, StopType

# =============================================================================
# GLOBALS
# =============================================================================
MEAN_MONTHS = 12

CREATE_TABLE = (
  "CREATE TABLE IF NOT EXISTS peak_history "
  "(id INTEGER PRIMARY KEY AUTOINCREMENT, logged INTEGER NOT NULL, month INTEGER NOT NULL, peak_time INTEGER NOT NULL, peak REAL NOT NULL, mean12 REAL)"
)
INSERT_RECORD = "INSERT INTO peak_history (logged, month, peak_time, peak, mean12) VALUES (?, ?, ?, ?, ?)"
SELECT_LAST = "SELECT id, logged, month, peak, mean12 FROM peak_history ORDER BY id DESC LIMIT 2"


# =============================================================================
# APP CLASS
# =============================================================================
class AppExampleDatabase(App):
  """Append month peak records to a database and read the latest ones back."""

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Configuration and initialization
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  @classmethod
  def app_config(cls) -> AppConfig:
    """Return static logging and application settings.

    Returns:
      AppConfig: Configuration with the database connection, the peak sensor, the minimum seconds between records and the report timer.
    """
    return AppConfig(
      log_file="/applog/example_database.log",
      log_level="INFO",
      settings={
        "database": "main",
        "sensor": "sensor.dsmr_elek_quart_month",
        "min_interval": 60,
        "report": {"offset": 15, "interval": 60},
      },
    )

  def initialize(self) -> None:
    """Register the sensor trigger and the report timer."""
    settings = self.ctx.config.settings
    self.add_handle("store", TrigState(settings["sensor"], min_interval=settings["min_interval"]), AppExampleDatabase.on_store)
    self.add_handle("report", TrigEvery(settings["report"]["offset"], settings["report"]["interval"]), AppExampleDatabase.on_report)

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Trigger handlers
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def on_store(self, data: dict[str, Any]) -> None:
    """Append a record with the newest month peak and the mean of the latest 12 months.

    Args:
      data (dict[str, Any]): State-change payload; its ``new_state`` holds the sensor attributes with the month peaks.
    """
    database = DatabaseManager.get_database(self, self.ctx.config.settings["database"])
    state = PipelineState.init_pipeline(self, data, trigger="peak_store")

    # Build the statement parameters from the sensor attributes.
    with steps_base.section(state, log=True):
      self._peak_record(state)
    if state.stop != StopType.OK:
      return

    # Append the record.
    async with steps_base.asection(state, log=True):
      await self._ensure_table(database)
      await write_data(database=database, sql=INSERT_RECORD, state=state)
    if state.stop == StopType.OK:
      _, month, _, peak, mean = state.data
      self.logger.info("Month peak stored; month=%d peak=%.3f mean12=%s", month, peak, mean)

  async def on_report(self, _: dict[str, Any]) -> None:  # pylint: disable=unused-argument
    """Log the last two stored records.

    Args:
      _ (dict[str, Any]): Timer payload, unused.
    """
    database = DatabaseManager.get_database(self, self.ctx.config.settings["database"])
    state = PipelineState.init_pipeline(self, None, trigger="peak_report")

    # Read the last two records.
    async with steps_base.asection(state, log=True):
      await self._ensure_table(database)
      await read_data(database=database, sql=SELECT_LAST, state=state)
    if state.stop != StopType.OK:
      return

    for row in state.data:
      self.logger.info("Peak record; id=%d logged=%d month=%d peak=%.3f mean12=%s", row["id"], row["logged"], row["month"], row["peak"], row["mean12"])
    if not state.data:
      self.logger.info("No peak records stored yet")

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Custom pipeline steps
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  def _peak_record(self, state: PipelineState) -> None:
    """Replace the state-change payload with the parameters of one history record.

    Args:
      state (PipelineState): State whose data is the payload; its ``new_state`` holds the sensor attributes with the month peaks. The data becomes
        a tuple of logged time, month, peak time, peak and the mean of the latest 12 months; the mean is None below 12 months.

    Raises:
      PipelineStop: The payload holds no month peaks or they are malformed.
    """
    peaks = ((state.data.get("new_state") or {}).get("attributes") or {}).get("peaks")
    if not peaks:
      raise PipelineStop("no month peaks in the state change", StopType.ERROR)
    try:
      latest = sorted(peaks, key=lambda peak: peak["m"])[-MEAN_MONTHS:]
      newest = latest[-1]
      mean = round(sum(peak["v"] for peak in latest) / MEAN_MONTHS, 3) if len(latest) == MEAN_MONTHS else None
      state.data = (int(time.time()), newest["m"], int(newest["t"]), newest["v"], mean)
    except (KeyError, TypeError, ValueError) as error:
      raise PipelineStop(f"malformed month peaks: {error!r}", StopType.ERROR) from error

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  async def _ensure_table(self, database: Database) -> None:
    """Create the history table on first use; later calls skip the statement.

    Args:
      database (Database): Connection that holds the table.

    Raises:
      DatabaseError: The statement failed; the next call tries again.
    """
    if not self.ctx.state.get("table_ready"):
      await database.execute(CREATE_TABLE)
      self.ctx.state["table_ready"] = True
