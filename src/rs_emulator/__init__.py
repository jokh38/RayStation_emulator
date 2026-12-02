"""Offline testing tools. The connect shim exists only inside Session.activate()."""
from .core import (
    Collection,
    DoseUnavailableError,
    InteractionRequiredError,
    InvalidOperationException,
    UnsupportedAPIError,
    get_current,
)
from .session import Session

__version__ = "0.1.0"
__all__ = [
    "Collection",
    "DoseUnavailableError",
    "InteractionRequiredError",
    "InvalidOperationException",
    "Session",
    "UnsupportedAPIError",
    "get_current",
]
