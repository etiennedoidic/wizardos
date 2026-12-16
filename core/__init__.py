"""Core services.

The HTTP server is ``core.server``. Grimoire, Seance, and Horlogium
plug in later by defining ``register(router)`` in their own modules.
``core.seance_plan`` is the Plan my year Seance. ``core.seance_agent``
is step breakdown, the planning Seance, and undo. ``core.scroll_suggest``
is scroll suggestions on ``POST /api/grimoire/inbox``. Name them in
``WOS_PLUGINS`` (``core.seance_plan``, ``core.seance_agent``,
``core.scroll_suggest``) until the server lists them itself.
"""
