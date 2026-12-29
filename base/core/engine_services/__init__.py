"""Engine modules: the file loader and the supervisors that the engine runs.

Public API:

  - ``file_loader``: load applications and integrations from the project configuration.
  - ``runtime``: ``Runtime`` and ``AppEntry``, the state shared by the services.
  - ``settings``: ``EngineSettings``, the numeric engine settings read from the project configuration.
  - ``event_bus``: ``EventBus`` and ``EngineEvent``, the event queue and listeners.
  - ``dispatcher``: ``Dispatcher``, create the triggers and run the callbacks serialized per application.
  - ``health_supervisor``: ``HealthSupervisor``, check and report the health of the applications.
  - ``reload_supervisor``: ``ReloadSupervisor``, reload the applications and runtime.yaml when their files change.

Behavior:

  - Nothing is imported here: the modules import ``Engine`` and the engine imports them, so each one is imported from its own file.
"""
