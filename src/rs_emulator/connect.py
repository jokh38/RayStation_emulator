"""Namespaced connect interface; requires an active Session."""
from .core import await_user_input, get_current, set_progress
from .core import composite_action as CompositeAction

__all__ = ["CompositeAction", "await_user_input", "get_current", "set_progress"]
