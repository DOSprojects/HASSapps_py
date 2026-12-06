"""Sunrise and sunset times and the ``TrigSun`` trigger.

Computes the time of sunrise or sunset for a date and place, and runs a callback every day at sunrise or sunset. The almanac algorithm for
the position of the Sun is used (sunrise and sunset when the centre of the Sun is 90.833 degrees from the zenith, which includes
refraction); it is accurate to a few minutes.

The engine schedules a ``TrigTask`` as one long-running task. ``TrigSun`` is a ``TrigTask`` that adds ``next_fire``, and ``sun_task`` turns
a callback into the task that waits for each event and schedules the callback through the engine, so the app lock and the queue limits apply
as for any other trigger. The place comes from ``[location]`` in the project configuration.
"""

# =============================================================================
# IMPORTS
# =============================================================================

from .sun import TrigSun, next_fire, sun_task, sun_time

__all__ = ["TrigSun", "next_fire", "sun_task", "sun_time"]
