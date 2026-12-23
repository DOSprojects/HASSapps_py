# Modules

A module is shared logic without I/O of its own. Apps import it directly; integrations contribute their own steps, described in [Steps](steps.md).

| Module | Purpose |
|---|---|
| [steps](steps.md) | Pipeline of small steps that turn an input into Home Assistant sensors. |
| [persist](persist.md) | JSON file storage for small state. |
| [sun](sun.md) | Sun position and sun events. |

The project module `energy` is not a framework module; it has its own chapter, [Energy](../../4_energy/index.md).

```{toctree}
:maxdepth: 1
:hidden:

steps
persist
sun
```
