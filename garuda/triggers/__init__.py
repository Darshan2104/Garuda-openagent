"""Triggers: "when this happens, run this flow", with nobody watching (#1279).

- :mod:`garuda.triggers.settings` reads the ``triggers:`` block of the user's
  own ``settings.yaml``. A project file never defines a trigger.
- :mod:`garuda.triggers.sources` holds one module per kind of event behind one
  small interface. A source finds events; it never starts anything.
- :mod:`garuda.triggers.store` keeps one owner-only document per trigger.
- :mod:`garuda.triggers.dispatch` is the shared part every source uses: it
  claims an event once, applies the limits, starts the flow at most once and
  settles what happened. It knows nothing about any one source.
- :mod:`garuda.triggers.runner` is the process a flow runs in.
- :mod:`garuda.triggers.tick` is what the timer (:mod:`garuda.triggers.timer`)
  runs every minute.
"""
