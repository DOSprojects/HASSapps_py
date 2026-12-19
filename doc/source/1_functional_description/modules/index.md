# Modules

A module is shared logic without I/O of its own. Apps import it directly; integrations contribute their own steps, described in [Steps](steps.md).

| Module | Purpose |
|---|---|
| [steps](steps.md) | Pipeline of small steps that turn an input into Home Assistant sensors. |
| [energy](energy.md) | Home Assistant independent energy library: peak protection, surplus switching, forecast, plan and cost. |
| [persist](persist.md) | JSON file storage for small state. |
| [sun](sun.md) | Sun position and sun events. |

```{toctree}
:maxdepth: 1
:hidden:

steps
energy
persist
sun
```
