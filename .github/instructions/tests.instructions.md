---
applyTo: "tests/**"
---

# Tests

- Run with `.venv\Scripts\python.exe -m pytest`. Existing tests use `unittest` classes; follow the style of the neighbouring file.
- Use fakes or simulators for Home Assistant, MQTT, HTTP, and Modbus (for example `FakeHass` in `test_example1.py`, or the `hass_sim` integration). No live Home Assistant is required.
- A fake entity backend declares `entity_domains = "*"` (or a tuple of domains) and is put in `app.ctx.state`; the `Entities` router only finds backends that declare it.
- Tests that touch real Home Assistant, hardware, or the network are separate and not part of the default run.
- Cover timeouts, cancellation, and shutdown with queued or active callbacks; use short timeouts so tests stay fast.
- Never print or assert on secret values.
- Add tests only for behaviour the change introduces or fixes, in the existing test file for that module.
