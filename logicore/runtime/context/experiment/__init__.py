"""Experiment context_agent context subsystem, imported into Logicore.

Deviation from the source package (see DEVIATIONS.md): this ``__init__``
intentionally does NOT load ``.env``, eagerly import the agent/tool/LLM
stacks, or print anything on import. Wire-up lives in
``logicore.runtime.context.experiment_adapter``.
"""
