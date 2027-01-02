"""Steps base: pipeline state, stop handling and isolated sections.

Processors read and write ``PipelineState``; failures are represented by explicit stop types.

Public API:

  - ``StopType``: how a section or processor stopped: ``OK``, ``ERROR``, ``SOFT``, ``SILENT`` or ``SPAWN``
  - ``PipelineStop(message, stop_type, quiet=False)``: exception that carries a controlled stop and its classification; ``quiet`` only lowers its log line
  - ``PipelineState``: the mutable payload and bookkeeping shared by the processors:

    - ``PipelineState(data, ...)``: the plain constructor; ``logger`` defaults to the one of this module
    - ``init_pipeline(app, data=None, trigger="", *, has_buffer=False)``: state of one app callback run from a deep copy of the data, with the app state as context and the app logger
  - ``section(state, *, log=False, stop=None, logger=None)``: context manager that runs a group of processors and records its outcome on the state
  - ``asection(state, *, log=False, stop=None, logger=None)``: asynchronous twin of ``section`` for bodies that await
  - ``report_link(state, name, event, message="")``: report an integration link event to the engine health
  - ``apply_function(state, function, *args, skip_missing=True, stop_type=StopType.ERROR)``: store the result of a callable in ``state.data``

Behavior:

  - ``section`` resets ``state.stop`` and ``state.message`` and then runs the body. A ``PipelineStop`` is recorded with its own stop type, or with ``stop`` when given.
    Any other exception is always recorded as ``ERROR``, so real bugs stay visible even when ``stop`` is ``SILENT``.
  - ``log`` appends ``ERROR`` and ``SOFT`` outcomes to ``state.state["logs"]`` and writes them to the logger; ``SILENT`` is only a ``DEBUG`` line of the logger.
      A quiet stop (a repeated failure) keeps its stop type, so it is still counted, but it is only a ``DEBUG`` line and is not added to ``state.state["logs"]``.
  - ``asection`` never catches cancellation.
  - ``report_link`` does nothing when the run has no engine. ``event`` is one of ``ok``, ``fail``, ``retry`` or ``reconnect``.
  - ``apply_function`` sets ``state.data`` to None without calling the function when an argument is None and ``skip_missing`` is set.
"""

# =============================================================================
# IMPORTS
# =============================================================================
# STANDARD LIBRARY
from __future__ import annotations

import copy
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

# =============================================================================
# GLOBALS
# =============================================================================
_LOGGER = logging.getLogger(__name__)
"""Logger of a state that was not given one; apps pass their own through ``init_pipeline``."""


# =============================================================================
# PIPELINE STOP HANDLING
# =============================================================================
class StopType(StrEnum):
  """Classify how a pipeline section or processor stopped."""

  OK = "OK"
  ERROR = "ERROR"
  SOFT = "SOFT"
  SILENT = "SILENT"
  SPAWN = "SPAWN"


class PipelineStop(Exception):
  """Carry a controlled pipeline stop message and classification."""

  def __init__(self, message: str, stop_type: StopType, quiet: bool = False) -> None:
    """Create a controlled stop.

    Args:
      message: Human-readable reason for the stop.
      stop_type: Classification recorded on the pipeline state when the stop is caught by ``section``.
      quiet: Only write the stop as a ``DEBUG`` line; the stop type, and so the counters, stay the same.
    """
    super().__init__(message)
    self.message = message
    self.stop_type = stop_type
    self.quiet = quiet


# =============================================================================
# PIPELINE STATE CLASS
# =============================================================================
@dataclass
class PipelineState:
  """Hold the mutable payload and bookkeeping shared by pipeline processors.

  Attributes:
    data: Payload read and replaced by the processors.
    buffer: Source that the buffer processors read from, usually bytes.
    buffer_pos: Zero-based read position in the buffer.
    state: Scratch dictionary of this run only; ``section`` appends the logged outcomes to its ``logs`` list.
    trigger: Name of the run, used in log messages.
    stop: Outcome of the latest section.
    message: Reason for the latest stop; empty when the section finished OK.
    quiet: The latest stop asked for a ``DEBUG`` log line only.
    logger: Logger used by ``section``; the logger of this module unless the state was created with one.
    context: State shared with the app and the engine across runs (``app.ctx.state``); it holds the ``hass`` client and the ``link`` reporter.
  """

  data: Any
  buffer: Any = None
  buffer_pos: int = 0
  state: dict[str, Any] = field(default_factory=dict)
  trigger: str = ""
  stop: StopType = StopType.OK
  message: str = ""
  quiet: bool = False
  logger: logging.Logger = _LOGGER
  context: dict[str, Any] = field(default_factory=dict)

  @classmethod
  def init_pipeline(cls, app: Any, data: Any = None, trigger: str = "", *, has_buffer: bool = False) -> PipelineState:
    """Create the pipeline state of one app callback run.

    Uses the app state as context and the app logger, so the sections of the pipeline log to the app log.

    Args:
      app: App that runs the pipeline; only ``app.ctx.state`` and ``app.logger`` are read.
      data: Input payload; deep-copied so the processors never modify the caller's object.
      trigger: Name of the run, used in log messages.
      has_buffer: Start the read buffer as the input data, for pipelines that read from it. The read position of a new state is already zero.

    Returns:
      PipelineState: New state for the run.
    """
    state = cls(copy.deepcopy(data), trigger=trigger, context=app.ctx.state, logger=app.logger)
    if has_buffer:
      state.buffer = state.data
    return state


# =============================================================================
# BASE STEPS
# =============================================================================
@contextmanager
def section(state: PipelineState, *, log: bool = False, stop: StopType | None = None, logger: logging.Logger | None = None) -> Iterator[None]:
  """Run a group of processors and record its controlled outcome on the state.

  Resets state.stop and message, then runs the body. A PipelineStop is recorded with its own stop type, or with ``stop`` when given. Any other exception is always
  recorded as ERROR, so real bugs stay visible even when ``stop`` is SILENT.

  Args:
    state: State whose stop and message are reset and then set from the outcome.
    log: Append ERROR and SOFT outcomes to ``state.state["logs"]`` and write them to the logger.
    stop: Stop type that replaces the type of a caught PipelineStop.
    logger: Logger to use instead of ``state.logger``.

  Yields:
    None: Control to the body of the section.
  """
  state.stop = StopType.OK
  state.message = ""
  state.quiet = False
  try:
    yield
  except PipelineStop as error:
    state.stop = stop or error.stop_type
    state.message = error.message
    state.quiet = error.quiet
  except Exception as error:  # pylint: disable=broad-exception-caught
    state.stop = StopType.ERROR
    state.message = str(error)
  _log_outcome(state, log, logger)


@asynccontextmanager
async def asection(state: PipelineState, *, log: bool = False, stop: StopType | None = None, logger: logging.Logger | None = None) -> AsyncIterator[None]:
  """Async twin of ``section`` for bodies that await, such as Modbus steps. Cancellation is never caught.

  Args:
    state: State whose stop and message are reset and then set from the outcome.
    log: Append ERROR and SOFT outcomes to ``state.state["logs"]`` and write them to the logger.
    stop: Stop type that replaces the type of a caught PipelineStop.
    logger: Logger to use instead of ``state.logger``.

  Yields:
    None: Control to the body of the section.
  """
  state.stop = StopType.OK
  state.message = ""
  state.quiet = False
  try:
    yield
  except PipelineStop as error:
    state.stop = stop or error.stop_type
    state.message = error.message
    state.quiet = error.quiet
  except Exception as error:  # pylint: disable=broad-exception-caught
    state.stop = StopType.ERROR
    state.message = str(error)
  _log_outcome(state, log, logger)


def _log_outcome(state: PipelineState, log: bool, logger: logging.Logger | None) -> None:
  """Record a section outcome: ERROR and SOFT in the state logs and the logger, SILENT and quiet stops only as a DEBUG line of the logger."""
  if not log:
    return
  active_logger = logger or state.logger
  if state.stop == StopType.SILENT or (state.quiet and state.stop in {StopType.ERROR, StopType.SOFT}):
    active_logger.debug("%s: %s", state.trigger, state.message)
  elif state.stop in {StopType.ERROR, StopType.SOFT}:
    state.state.setdefault("logs", []).append((state.stop.value, state.message))
    log_method = active_logger.error if state.stop == StopType.ERROR else active_logger.info
    log_method("%s: %s", state.trigger, state.message)


def report_link(state: PipelineState, name: str, event: str, message: str = "") -> None:
  """Report an event of an integration link to the engine health, when the run has an engine.

  Args:
    state: State of the run; its context holds the ``link`` reporter set by the engine.
    name: Link identifier, for example ``http:host``.
    event: One of ``ok``, ``fail``, ``retry`` or ``reconnect``.
    message: Optional detail stored with ``ok`` and ``fail``.
  """
  link = state.context.get("link")
  if link is not None:
    link(name, event, message)


def apply_function(state: PipelineState, function: Callable[..., Any], *args: Any, skip_missing: bool = True, stop_type: StopType = StopType.ERROR) -> None:
  """Apply a callable to arguments and store its result in PipelineState.data.

  Args:
    state: State whose data is replaced by the result.
    function: Callable applied to the arguments.
    *args: Arguments passed to the callable.
    skip_missing: When an argument is None, set data to None without calling the function.
    stop_type: Stop type of the PipelineStop raised when the callable fails.

  Raises:
    PipelineStop: The callable raised an exception.
  """
  if skip_missing and any(argument is None for argument in args):
    state.data = None
    return
  try:
    state.data = function(*args)
  except Exception as error:  # pylint: disable=broad-exception-caught
    raise PipelineStop(f"{getattr(function, '__name__', 'function')} failed: {error}", stop_type) from error
