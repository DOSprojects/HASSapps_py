# Energy

The energy system keeps the quarter-hour grid peak under control, uses the solar surplus, charges the batteries when that pays off and counts what it all costs. It is built from small pluggable rules that run on one clock.

Two pieces work together:

- The library `project/modules/energy` holds the topology model, the rule base class, the result store, the sequencer and all rules. It knows nothing about Home Assistant except through the controller's context.
- The app `energy_controller` (`project/apps/a_controller`) reads `energy_controller.yaml`, builds the rules and runs them on the base tick.

The design notes and the build history are in `project/modules/energy/analysis.md`. This chapter is the user and operator documentation.

```{toctree}
:maxdepth: 2

concepts
configuration
calculators
arbitrators
actors
operation
```

| Page | Read it to |
|---|---|
| [Concepts](concepts.md) | Understand the tick, the three phases, quantities and the result store. |
| [Configuration](configuration.md) | Write the settings file: topology, runtime settings and rule sections. |
| [Calculators](calculators.md) | Look up what each calculator reads, its options and its result. |
| [Arbitrators](arbitrators.md) | Look up the decision chain that protects the peak and uses the surplus. |
| [Actors](actors.md) | Look up what is written to Home Assistant and which events devices receive. |
| [Operation](operation.md) | Tune, test and troubleshoot a running controller. |
