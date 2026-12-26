"""InfluxDB: the InfluxDB 2 timeseries backend.

Registers the ``influxdb`` backend for ``integrations.timeseries``. Points are sent as line protocol to ``/api/v2/write``; queries are Flux text
sent to ``/api/v2/query`` and returned as annotated CSV, whose values stay strings.

Public API:

  - ``InfluxDbBackend``: one InfluxDB 2 connection using a long-lived ``httpx`` client.

    - ``create(name, options, project_root)``: create the client of one connection
    - ``write(points)``: send the points in one write request with nanosecond precision
    - ``query(query, *, limit)``: run Flux text
    - ``close()``: close the HTTP client
    - ``encode_points(points)``: encode points as line protocol
    - ``parse_csv(text, name, limit)``: parse Flux annotated CSV from all tables into dictionaries
  - ``start_from_config(engine, store)``: register the ``influxdb`` backend for ``integrations.timeseries``.

Settings:

  - ``url``, ``token``, ``org`` and ``bucket``: required. The token is never logged.
  - ``timeout``: seconds allowed per request; must be positive (default 5).
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

# THIRD PARTY
import httpx

# OWN MODULES
from core import Engine, ProjectStore

from integrations.timeseries import FieldValue, Point, TimeseriesBackend, TimeseriesError, TimeseriesManager

# =============================================================================
# GLOBALS
# =============================================================================
MEASUREMENT_ESCAPES = ", "
KEY_ESCAPES = ",= "


# =============================================================================
# CONNECTION IMPLEMENTATION
# =============================================================================
class InfluxDbBackend(TimeseriesBackend):
  """One InfluxDB 2 connection using a long-lived ``httpx`` client.

  Attributes:
    name (str): Connection name from the configuration.
  """

  def __init__(self, name: str, *, url: str, token: str, org: str, bucket: str, timeout: float, transport: httpx.AsyncBaseTransport | None = None) -> None:
    """Create the HTTP client; prefer ``create`` for configuration options.

    Args:
      name (str): Connection name from the configuration.
      url (str): Server base URL without a trailing slash.
      token (str): API token sent as the authorization header; never logged.
      org (str): Organization name.
      bucket (str): Bucket that receives the points.
      timeout (float): Request timeout in seconds.
      transport (httpx.AsyncBaseTransport | None): Replacement transport, for tests.
    """
    self.name = name
    self._url = url
    self._org = org
    self._bucket = bucket
    self._client = httpx.AsyncClient(headers={"Authorization": f"Token {token}"}, timeout=timeout, transport=transport)

  @classmethod
  def create(cls, name: str, options: Mapping[str, Any], project_root: Path) -> InfluxDbBackend:
    """Create the client of one InfluxDB connection.

    Args:
      name (str): Connection name, used in error messages.
      options (Mapping[str, Any]): ``url``, ``token``, ``org`` and ``bucket`` (required) and optional ``timeout`` in seconds. The token is never logged.
      project_root (Path): Project root; not used.

    Returns:
      InfluxDbBackend: The connection.

    Raises:
      ValueError: A required setting is missing, the URL is not http or https, or ``timeout`` is not positive.
    """
    url = str(cls._required(name, options, "url")).rstrip("/")
    if not url.startswith(("http://", "https://")):
      raise ValueError(f"timeseries connection {name} url must start with http:// or https://")
    timeout = float(options.get("timeout", 5))
    if timeout <= 0:
      raise ValueError(f"timeseries connection {name} timeout must be positive")
    return cls(
      name,
      url=url,
      token=str(cls._required(name, options, "token")),
      org=str(cls._required(name, options, "org")),
      bucket=str(cls._required(name, options, "bucket")),
      timeout=timeout,
    )

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Public methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  async def write(self, points: Sequence[Point]) -> None:
    """Send the points in one write request with nanosecond precision.

    Args:
      points (Sequence[Point]): Points to store.

    Raises:
      TimeseriesError: The request failed or the server answered with an error status.
    """
    try:
      response = await self._client.post(
        f"{self._url}/api/v2/write",
        params={"org": self._org, "bucket": self._bucket, "precision": "ns"},
        content=self.encode_points(points).encode(),
        headers={"Content-Type": "text/plain; charset=utf-8"},
      )
      response.raise_for_status()
    except httpx.HTTPError as error:
      raise TimeseriesError(f"{self.name}: write failed: {self._describe(error)}") from error

  async def query(self, query: str, *, limit: int) -> list[dict[str, str]]:
    """Run Flux text.

    Args:
      query (str): Flux query.
      limit (int): Maximum number of rows to return.

    Returns:
      list[dict[str, str]]: Rows as column-name dictionaries with string values.

    Raises:
      TimeseriesError: The request failed, the server answered with an error status, or there are more than ``limit`` rows.
    """
    try:
      response = await self._client.post(
        f"{self._url}/api/v2/query",
        params={"org": self._org},
        content=query.encode(),
        headers={"Content-Type": "application/vnd.flux", "Accept": "application/csv"},
      )
      response.raise_for_status()
    except httpx.HTTPError as error:
      raise TimeseriesError(f"{self.name}: query failed: {self._describe(error)}") from error
    return self.parse_csv(response.text, self.name, limit)

  async def close(self) -> None:
    """Close the HTTP client."""
    await self._client.aclose()

  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -
  # Local helper methods
  # - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - - -

  @staticmethod
  def _required(name: str, options: Mapping[str, Any], key: str) -> Any:
    """Return a required setting.

    Args:
      name (str): Connection name, used in the error message.
      options (Mapping[str, Any]): Connection options from the configuration.
      key (str): Setting to read.

    Returns:
      Any: The setting value.

    Raises:
      ValueError: The setting is missing or empty.
    """
    value = options.get(key)
    if not value:
      raise ValueError(f"timeseries connection {name} needs {key}")
    return value

  @staticmethod
  def _describe(error: httpx.HTTPError) -> str:
    """Describe an HTTP error without the URL or headers, which may hold the token.

    Args:
      error (httpx.HTTPError): Error raised by the HTTP client.

    Returns:
      str: The HTTP status code, or the error class name when there is no response.
    """
    if isinstance(error, httpx.HTTPStatusError):
      return f"HTTP {error.response.status_code}"
    return type(error).__name__

  @staticmethod
  def encode_points(points: Sequence[Point]) -> str:
    """Encode points as InfluxDB line protocol.

    Args:
      points (Sequence[Point]): Points to encode.

    Returns:
      str: One line per point.
    """
    return "\n".join(InfluxDbBackend._line(point) for point in points)

  @staticmethod
  def _line(point: Point) -> str:
    """Encode one point as a line protocol line.

    Args:
      point (Point): Point to encode.

    Returns:
      str: Measurement, sorted tags, fields and nanosecond time.
    """
    measurement = InfluxDbBackend._escape(point.measurement, MEASUREMENT_ESCAPES)
    tags = "".join(
      f",{InfluxDbBackend._escape(key, KEY_ESCAPES)}={InfluxDbBackend._escape(value, KEY_ESCAPES)}" for key, value in sorted(point.tags.items())
    )
    fields = ",".join(f"{InfluxDbBackend._escape(key, KEY_ESCAPES)}={InfluxDbBackend._field_value(value)}" for key, value in point.fields.items())
    return f"{measurement}{tags} {fields} {point.time_ns}"

  @staticmethod
  def _escape(text: str, characters: str) -> str:
    """Backslash-escape characters in a text.

    Args:
      text (str): Text to escape.
      characters (str): Characters that get a backslash.

    Returns:
      str: The escaped text.
    """
    for character in characters:
      text = text.replace(character, f"\\{character}")
    return text

  @staticmethod
  def _field_value(value: FieldValue) -> str:
    """Encode one field value in line protocol syntax: ``true``/``false``, ``12i``, a float, or a quoted string.

    Args:
      value (FieldValue): Value to encode.

    Returns:
      str: The encoded value.
    """
    if isinstance(value, bool):
      return "true" if value else "false"
    if isinstance(value, int):
      return f"{value}i"
    if isinstance(value, float):
      return repr(value)
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

  @staticmethod
  def parse_csv(text: str, name: str, limit: int) -> list[dict[str, str]]:
    """Parse Flux annotated CSV from all tables into dictionaries.

    Args:
      text (str): Response body.
      name (str): Connection name, used in error messages.
      limit (int): Maximum number of rows.

    Returns:
      list[dict[str, str]]: Rows keyed by column name.

    Raises:
      TimeseriesError: A row has another column count, or there are more than ``limit`` rows.
    """
    rows: list[dict[str, str]] = []
    header: list[str] | None = None
    for record in csv.reader(io.StringIO(text)):
      if not record:
        header = None
        continue
      if record[0].startswith("#"):
        continue
      if header is None:
        header = record
        continue
      if len(record) != len(header):
        raise TimeseriesError(f"{name}: query row has {len(record)} columns, expected {len(header)}")
      if len(rows) >= limit:
        raise TimeseriesError(f"{name}: query returned more than {limit} rows")
      rows.append(dict(zip(header, record, strict=True)))
    return rows


# =============================================================================
# STARTUP
# =============================================================================
def start_from_config(engine: Engine, store: ProjectStore) -> None:
  """Register the ``influxdb`` backend for ``integrations.timeseries``.

  Args:
    engine (Engine): Engine that holds the backend registry.
    store (ProjectStore): Project configuration; not used, connections open when ``integrations.timeseries`` starts.
  """
  TimeseriesManager.register_backend(engine, "influxdb", InfluxDbBackend.create)
