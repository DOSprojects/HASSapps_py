"""Persistence helpers for small learned or runtime state.

``Persist`` keeps one JSON value in a file: a bounded load that falls back to a default, and an atomic save. It suits compact data such as
profiles and aggregates; use a database for time series or data that several apps write.
"""

from .persist import Persist

__all__ = ["Persist"]
