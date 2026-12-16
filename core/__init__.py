"""WizardOS core data.

Grimoire and Seance plug in by defining ``register(router)``.
``core.seance_plan`` is the Plan my year Seance. ``core.seance_agent``
is step breakdown and the planning Seance. ``core.scroll_suggest``
adds suggestions on top of ``core.grimoire_inbox`` and does not
register that inbox route itself.
"""

from core.tasks import (
    Budget,
    Category,
    Goal,
    OpEntry,
    Purchase,
    Store,
    Task,
    open_store,
)

__all__ = [
    "Budget",
    "Category",
    "Goal",
    "OpEntry",
    "Purchase",
    "Store",
    "Task",
    "open_store",
]
