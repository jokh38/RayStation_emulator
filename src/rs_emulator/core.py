"""Context, identity, collections and strictly dispatched script objects."""
import datetime
import inspect
import math
import sys
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from numbers import Real
from types import ModuleType
from typing import Any

from .contracts import contract

_ACTIVE = ContextVar("rs_emulator_session", default=None)


class UnsupportedAPIError(NotImplementedError):
    """A known RS operation has no behavior in this backend."""


class DoseUnavailableError(RuntimeError):
    pass


class InteractionRequiredError(RuntimeError):
    pass


class InvalidOperationException(Exception):
    """What RayStation raises for a write to a read-only member: "Member <name> cannot be mutated directly."
    (System.InvalidOperationException, tools/probe_rs_setters.py 2026-11-23). Not an AttributeError, so code that
    catches AttributeError around a write behaves offline as in RayStation."""


def finite_number(value, label):
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value):
        raise ValueError(label + " must be a finite number")
    return float(value)


def positive_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(label + " must be a positive integer")
    return value


class Point(Mapping):
    """Read-only synthetic coordinates with attribute and mapping access."""
    def __init__(self, values=None, **kwargs):
        object.__setattr__(self, "_values", dict(values or {}, **kwargs))

    def __getitem__(self, name):
        return self._values[name]

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __getattr__(self, name):
        try:
            return self._values[name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name, value):
        raise AttributeError("Coordinates are read-only; assign through the owning API property")

    def copy(self):
        return Point(self._values)


def point(value, axes="xyz"):
    try:
        if set(value) != set(axes):
            raise ValueError("Point must contain exactly " + axes)
        return Point({axis: finite_number(value[axis], axis) for axis in axes})
    except TypeError:
        raise ValueError("Expected a coordinate mapping") from None


class Collection:
    """Ordered RS-like collection with index and exact-name lookup."""
    def __init__(self, values=(), key=lambda item: item.Name):
        self._values = list(values)
        self._key = key

    @property
    def Count(self):
        return len(self._values)

    def __len__(self):
        return len(self._values)

    def __iter__(self):
        return iter(self._values)

    def __getitem__(self, key):
        if isinstance(key, int) and not isinstance(key, bool):
            return self._values[key]
        if isinstance(key, str):
            matches = [obj for obj in self._values if self._key(obj) == key]
            if len(matches) != 1:
                raise KeyError("Expected exactly one entry named " + key)
            return matches[0]
        raise TypeError("Collection keys must be an integer or exact name")

    def _add(self, obj, allow_duplicate=False):
        if not allow_duplicate and any(self._key(obj) == self._key(other) for other in self._values):
            raise ValueError("Duplicate collection name: " + str(self._key(obj)))
        self._values.append(obj)
        return obj

    def _remove(self, obj):
        self._values.remove(obj)


class Node:
    """A declared fixture record; unknown fields fail instead of auto-mocking."""
    def __init__(self, **fields):
        self.__dict__.update(fields)

    def __setattr__(self, name, value):
        raise AttributeError("Fixture records are read-only: " + name)


class ExpandoDictionary(dict):
    """What RayStation's connect_cpython.py makes of a .NET ExpandoObject (MachineReference, a spot position; probe
    2026-11-27): a dict whose keys are also attributes, set as well as read. A missing one raises KeyError, so hasattr
    raises too (tools/probe_ambiguous.py, 2026-11-24), and so does copy.deepcopy (it looks up __deepcopy__). Each read
    of the member makes a new one, so changing it changes nothing in RayStation (APIObject.__getattr__)."""
    def __getattr__(self, name):
        return self[name]

    def __setattr__(self, name, value):
        self[name] = value

    def __dir__(self):
        return dir(dict(self)) + list(self)


class DateTime:
    """A System.DateTime as RayStation returns commissioning times (tools/probe_ambiguous.py, 2026-11-24): not a str,
    so comparing one with text fails offline as in RayStation. str() gives the fixture's text; RayStation's text
    format is not recorded, so scripts should compare str() of both sides."""
    __slots__ = ("_text",)

    def __init__(self, text):
        object.__setattr__(self, "_text", str(text))

    def __setattr__(self, name, value):
        raise AttributeError("DateTime is immutable")

    def __str__(self):
        return self._text

    def __repr__(self):
        return "<System.DateTime object %s>" % self._text

    def __eq__(self, other):
        return isinstance(other, DateTime) and other._text == self._text

    def __hash__(self):
        return hash(self._text)

    def _part(self, name):
        """A .NET DateTime property (Year .. Second) of the fixture's 'YYYY-MM-DD[ HH:MM:SS]' text; pythonnet exposes
        a System.DateTime's properties to the script (not yet read in RayStation)."""
        text = self._text if " " in self._text else self._text + " 00:00:00"
        return getattr(datetime.datetime.strptime(text, "%Y-%m-%d %H:%M:%S"), name.lower())

    Year = property(lambda self: self._part("Year"))
    Month = property(lambda self: self._part("Month"))
    Day = property(lambda self: self._part("Day"))
    Hour = property(lambda self: self._part("Hour"))
    Minute = property(lambda self: self._part("Minute"))
    Second = property(lambda self: self._part("Second"))


def rs_time(value):
    """A fixture's time text as a DateTime; None stays None."""
    return value if value is None or isinstance(value, DateTime) else DateTime(value)


# Commands that leave a patient without unsaved changes (Session.unsaved), by name prefix: an emulator convention,
# since the contracts do not say which commands change state. Any other command that returns, and every member
# write, counts as a change.
UNCHANGING_PREFIXES = ("Get", "Query", "Load", "Save", "Has", "ScriptableDicomExport", "BeamSetIdentifier",
                       "MachineFeasibilityTest")


class APIObject:
    _api_type = ""
    _writable = frozenset()
    # Members RayStation let a script write although the captured help marks them "(get)"; each class that lists one
    # names its evidence. A member listed here also needs a _write_<name> setter.
    _observed_writable = frozenset()

    def __init__(self, session, **fields):
        object.__setattr__(self, "_session", session)
        object.__setattr__(self, "_fields", fields)
        object.__setattr__(self, "_object_id", session._register(self))

    def _set(self, name, value):
        self._fields[name] = value

    def __getattr__(self, name) -> Any:  # members are dynamic, as on RayStation's script objects
        fields = self.__dict__.get("_fields", {})
        if name in fields:
            value = fields[name]
            # connect_cpython.py converts every member read anew: a script gets its own copy of value data
            return ExpandoDictionary(value) if isinstance(value, ExpandoDictionary) else value
        metadata = contract(self._api_type)
        method = metadata["methods"].get(name)
        handler = getattr(type(self), "_api_" + name, None)
        if method is not None:
            def call(*args, **kwargs):
                return self._invoke(name, method, handler, args, kwargs)
            call.__name__ = name
            call.__doc__ = "Offline emulation of " + self._api_type + "." + name
            return call
        if name in metadata["properties"]:
            raise UnsupportedAPIError(self._api_type + "." + name + " is known but has no fixture value")
        raise AttributeError("Object has no member '" + name + "'.")  # RayStation's text (probe 2026-11-24)

    def __setattr__(self, name, value):
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        prop = contract(self._api_type)["properties"].get(name)
        if name in self._observed_writable:
            pass
        elif prop is not None and not prop["writable"]:
            raise InvalidOperationException("Member " + name + " cannot be mutated directly.")
        elif name not in self._writable:
            if prop is None:
                raise AttributeError(self._api_type + " has no writable member " + name)
            raise UnsupportedAPIError(self._api_type + "." + name + " is writable in RS but not implemented here")
        setter = getattr(type(self), "_write_" + name, None)
        if setter:
            setter(self, value)
        else:
            if not isinstance(value, str):
                raise TypeError(name + " must be a string")
            self._set(name, value)
        self._session._event("property_write", self, name, value=value)
        self._session.unsaved = True

    def _invoke(self, name, metadata, handler, args, kwargs):
        event = self._session._event("call", self, name, arguments=kwargs)
        try:
            if args:
                raise TypeError("Method must be called with named arguments.")  # connect_cpython.py PyScriptMethod
            if metadata is not None and metadata["parameters"] is not None:
                unexpected = set(kwargs) - set(metadata["parameters"])
                if unexpected:
                    raise TypeError(self._api_type + "." + name + ": unknown arguments " + ", ".join(sorted(unexpected)))
            if handler is None:
                refuse = getattr(type(self), "_refuse_" + name, None)  # RayStation's refusals before the calculation
                if refuse is not None:
                    refuse(self, **kwargs)
                raise UnsupportedAPIError(self._api_type + "." + name + " is cataloged but not implemented; no RS calculation/service was run")
            inspect.signature(handler).bind(self, **kwargs)
            result = handler(self, **kwargs)
            if not name.startswith(UNCHANGING_PREFIXES):
                self._session.unsaved = True
            event["status"] = "ok"
            event["result"] = self._session._encode(result)
            return result
        except BaseException as error:
            event["status"] = "error"
            event["error_type"] = type(error).__name__
            raise


def active_session():
    session = _ACTIVE.get()
    if session is None:
        raise RuntimeError("No emulator session is active; use 'with session.activate()' or the CLI")
    return session


def get_current(name):
    session = active_session()
    if name not in session.current:
        raise ValueError("Unknown RS context: " + str(name))
    result = session.current[name]
    if result is None:
        raise RuntimeError("No current " + name + " in the synthetic session")
    return result


@contextmanager
def composite_action(label):
    session = active_session()
    session._event("action_begin", name=label)
    try:
        yield
    except BaseException:
        session._event("action_end", name=label, status="error")
        raise
    else:
        session._event("action_end", name=label, status="ok")


def await_user_input(message):
    session = active_session()
    session._event("user_input", name=message)
    if not session.inputs:
        raise InteractionRequiredError("Provide a scripted input response in the fixture/session")
    return session.inputs.pop(0)


def set_progress(message, percentage: float = -1, operation=None):
    number = finite_number(percentage, "percentage")
    if number < -1 or 100 < number:  # connect_cpython.py's rule and text
        raise ValueError("percentage must be between 0 and 100.")
    active_session()._event("progress", name=message, percentage=number, operation=operation)


@contextmanager
def activate(session, *, modern_import=False):
    names = ("connect", "raystation") if modern_import else ("connect",)
    old = {name: sys.modules.get(name) for name in names}
    for name, module in old.items():
        if module is not None and not getattr(module, "_rs_emulator_shim", False):
            raise RuntimeError("Refusing to replace an already imported real " + name + " module")
    exports = {"get_current": get_current, "CompositeAction": composite_action,
               "await_user_input": await_user_input, "set_progress": set_progress}
    modules = {}
    for name in names:
        module = ModuleType(name, "Temporary offline RS API shim")
        module._rs_emulator_shim = True
        module.__dict__.update(exports)
        module.__all__ = list(exports)
        modules[name] = module
    token = _ACTIVE.set(session)
    sys.modules.update(modules)
    try:
        yield session
    finally:
        _ACTIVE.reset(token)
        for name, previous in old.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
