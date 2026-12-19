# Persist module

`modules.persist` stores one small JSON-compatible value in a file. It is intended for compact learned or runtime state such as profiles and aggregates, not for shared time series or concurrent application storage.

## Public API

```python
from modules.persist import Persist

state = Persist("state/profile.json", max_bytes=1_000_000, logger=self.logger)
value = state.load(default={})
written = state.save({"profile": [1.5, 2.0]})
```

`Persist(path, max_bytes=1000000, logger=None)` accepts a string or `Path`. The default logger is the module logger. `load(default=None)` returns the decoded JSON value, or `default` when the file is absent, too large, unreadable or invalid. `save(value)` returns `True` after a successful write and `False` when the value cannot be encoded, exceeds the byte limit, or disk I/O fails.

## Behaviour

JSON is encoded compactly with `allow_nan=False`; therefore non-finite floats are rejected. The byte limit applies to UTF-8 encoded JSON, not the Python object representation. `save` creates missing parent directories. It writes a temporary file in the target directory and uses `os.replace` to atomically replace the target, so a failed write leaves the previous file intact and successful writes leave no temporary file.

Both methods perform blocking filesystem I/O. Call them from a synchronous callback or move them to `asyncio.to_thread` when called by an asynchronous callback; they must not block the event loop.

Applications can keep the file inside the project root before constructing `Persist`. For example, the energy controller resolves a configured relative path, rejects paths escaping the project root, and passes its application logger to `Persist`.

## Failure handling and logging

Missing files are a normal fallback and are not logged. Oversized or corrupt loads log a warning and return the supplied default. Serialization, size, directory, replacement and other supported filesystem failures log a warning and return `False`; an existing file is retained. Log messages identify the path and limit or failure reason, but the module does not expose a special exception type.

## Testing

`tests/modules/test_persist.py` uses a temporary directory. It verifies round trips, creation of a missing folder, absence of temporary files after saving, defaults for missing/corrupt/oversized files, rejection of non-JSON values and NaN, size limits, and preservation of the prior file after a failed save.

See also [Sun](sun.md) for a calculation module with an engine trigger.
