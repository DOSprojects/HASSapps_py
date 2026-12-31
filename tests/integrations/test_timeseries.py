"""Timeseries integration tests.

Verify line-protocol encoding, Flux CSV parsing, batching, queue drops, failure handling, shutdown flush and the InfluxDB HTTP round trip
through a mock transport.
"""

import asyncio
import unittest
from types import SimpleNamespace
from typing import Any, cast

import httpx
from integrations.timeseries import Point, Timeseries, TimeseriesBackend, TimeseriesError, TimeseriesManager, write_data
from integrations.timeseries_influxdb.influxdb import InfluxDbBackend
from modules.steps.steps_base import PipelineState, PipelineStop


class FakeBackend:
  """Records written batches; fails the first ``failures`` writes."""

  name = "fake"

  def __init__(self, failures: int = 0) -> None:
    self.batches: list[list[Point]] = []
    self.closed = False
    self._failures = failures

  async def write(self, points):
    if self._failures:
      self._failures -= 1
      raise TimeseriesError("server down")
    self.batches.append(list(points))

  async def query(self, query, *, limit):
    return []

  async def close(self):
    self.closed = True


def make_connection(backend: FakeBackend, *, batch_size: int = 2, flush_interval: float = 10, queue_size: int = 10) -> Timeseries:
  return Timeseries("fake", cast(TimeseriesBackend, backend), batch_size=batch_size, flush_interval=flush_interval, queue_size=queue_size)


def point(value: float = 1.0) -> Point:
  return Point("temp", {"value": value}, {"room": "kitchen"}, time_ns=1)


class TimeseriesTests(unittest.IsolatedAsyncioTestCase):
  """Verify batching, drops, failures and shutdown of a timeseries connection."""

  def test_line_protocol_escapes_names_and_types(self):
    line = InfluxDbBackend.encode_points([Point("my meter", {"temp": 21.5, "count": 3, "ok": True, "label": 'say "hi"'}, {"room": "a b,c=d"}, time_ns=123)])
    self.assertEqual(line, 'my\\ meter,room=a\\ b\\,c\\=d temp=21.5,count=3i,ok=true,label="say \\"hi\\"" 123')

  def test_get_timeseries_returns_the_named_connection_or_fails_explicitly(self):
    connection = cast(Timeseries, object())

    def app(integrations: dict) -> Any:
      return SimpleNamespace(ctx=SimpleNamespace(engine=SimpleNamespace(integrations=integrations)))

    started = app({"timeseries": TimeseriesManager({"main": connection})})
    self.assertIs(TimeseriesManager.get_timeseries(started, "main"), connection)
    with self.assertRaises(KeyError):
      TimeseriesManager.get_timeseries(started, "other")
    with self.assertRaises(RuntimeError):
      TimeseriesManager.get_timeseries(app({}), "main")

  def test_point_rejects_empty_fields_and_non_finite_floats(self):
    with self.assertRaises(ValueError):
      Point("temp", {})
    with self.assertRaises(ValueError):
      Point("temp", {"value": float("nan")})

  def test_parse_csv_reads_every_table_and_enforces_the_limit(self):
    text = "#datatype,string,long,double\r\n,result,table,_value\r\n,_result,0,21.5\r\n\r\n#datatype,string,long,double\r\n,result,table,_value\r\n,_result,1,19.0\r\n"
    self.assertEqual(
      InfluxDbBackend.parse_csv(text, "main", 10),
      [
        {"": "", "result": "_result", "table": "0", "_value": "21.5"},
        {"": "", "result": "_result", "table": "1", "_value": "19.0"},
      ],
    )
    with self.assertRaises(TimeseriesError):
      InfluxDbBackend.parse_csv(text, "main", 1)

  async def test_batches_points_and_sends_the_rest_on_stop(self):
    backend = FakeBackend()
    connection = make_connection(backend, batch_size=2)
    for value in (1.0, 2.0, 3.0):
      connection.write(point(value))
    await asyncio.sleep(0.05)
    self.assertEqual([len(batch) for batch in backend.batches], [2])
    await connection.stop()
    self.assertEqual([len(batch) for batch in backend.batches], [2, 1])
    self.assertTrue(backend.closed)

  async def test_full_queue_drops_the_new_point_with_a_warning(self):
    connection = make_connection(FakeBackend(), queue_size=1)
    self.assertTrue(connection.write(point()))
    with self.assertLogs(level="WARNING"):
      self.assertFalse(connection.write(point()))
    self.assertEqual(connection.dropped, 1)
    await connection.stop()

  async def test_failed_batch_is_logged_and_the_writer_keeps_running(self):
    backend = FakeBackend(failures=1)
    connection = make_connection(backend, batch_size=1, flush_interval=0.01)
    with self.assertLogs(level="ERROR"):
      connection.write(point(1.0))
      await asyncio.sleep(0.05)
    connection.write(point(2.0))
    await asyncio.sleep(0.05)
    self.assertEqual([batch[0].fields["value"] for batch in backend.batches], [2.0])
    await connection.stop()

  async def test_write_data_step_rejects_data_that_is_not_a_mapping(self):
    connection = make_connection(FakeBackend())
    with self.assertRaises(PipelineStop):
      write_data(timeseries=connection, measurement="temp", state=PipelineState([1, 2]))
    await connection.stop()

  async def test_influxdb_writes_line_protocol_with_token_and_query_parses_csv(self):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
      seen.append(request)
      if request.url.path == "/api/v2/query":
        return httpx.Response(200, text=",result,table,_value\r\n,_result,0,21.5\r\n")
      return httpx.Response(204)

    backend = InfluxDbBackend("main", url="http://influx", token="secret-token", org="home", bucket="hass", timeout=5, transport=httpx.MockTransport(handler))
    await backend.write([Point("temp", {"value": 21.5}, time_ns=5)])
    rows = await backend.query('from(bucket: "hass")', limit=10)
    await backend.close()

    write, query = seen
    self.assertEqual(write.url.path, "/api/v2/write")
    self.assertEqual(dict(write.url.params), {"org": "home", "bucket": "hass", "precision": "ns"})
    self.assertEqual(write.headers["Authorization"], "Token secret-token")
    self.assertEqual(write.content, b"temp value=21.5 5")
    self.assertEqual(query.content.decode(), 'from(bucket: "hass")')
    self.assertEqual(rows[0]["_value"], "21.5")

  async def test_influxdb_http_error_becomes_timeseries_error(self):
    backend = InfluxDbBackend(
      "main", url="http://influx", token="t", org="o", bucket="b", timeout=5, transport=httpx.MockTransport(lambda request: httpx.Response(401, text="unauthorized"))
    )
    with self.assertRaises(TimeseriesError) as raised:
      await backend.write([Point("temp", {"value": 1.0})])
    self.assertEqual(str(raised.exception), "main: write failed: HTTP 401")
    await backend.close()
