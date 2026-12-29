# Energy module
The energy system keeps the quarter-hour grid peak under control, uses the solar surplus, charges the batteries when that pays off and counts what it all costs. It is built from small pluggable rules that run on one clock.

Two pieces work together:

- The library `project/modules/energy` holds the topology model, the rule base class, the result store, the sequencer and all rules. It knows nothing about Home Assistant except through the controller's context.
- The app `energy_controller` (`project/apps/a_controller`) reads `energy_controller.yaml`, builds the rules and runs them on the base tick.

This chapter is the user and operator documentation; the design rationale is in [Design rationale](design.md). The module also holds the `prices` package, the price file of the `energy_prices` app.

```{toctree}
:maxdepth: 2

design
app
sequencer
concepts
configuration
calculators
arbitrators
actors
operation
```

| Page | Read it to |
|---|---|
| [Design rationale](design.md) | Understand why the module is built from small rules on one clock inside one app. |
| [The app](app.md) | See what the controller app owns: the clock, the settings, the triggers and what rules get from it. |
| [Sequencer](sequencer.md) | See how the rules are built, ordered and run on a tick, and how stops and failures are handled. |
| [Concepts](concepts.md) | Understand the tick, the three phases, quantities and the result store. |
| [Configuration](configuration.md) | Write the settings file: topology, runtime settings and rule sections. |
| [Calculators](calculators.md) | Look up what each calculator reads, its settings and its result. |
| [Arbitrators](arbitrators.md) | Look up the decision chain that protects the peak and uses the surplus. |
| [Actors](actors.md) | Look up what is written to Home Assistant and which events devices receive. |
| [Operation](operation.md) | Tune, test and troubleshoot a running controller. |
| [Energy API reference](../5_reference/energy-api.md) | Look up the classes and functions of the `energy` library. |
