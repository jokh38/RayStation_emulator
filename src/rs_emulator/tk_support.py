"""Make tkinter usable on uv's Python 3.8 on Linux (python-build-standalone 20241002).

That build compiles Tk 8.6.12 and libX11 1.6.12 into libpython, with libX11's loadable Xcursor support on.
The first widget with a cursor (ttk.Entry, a menu) makes libX11 dlopen the system libXcursor.so.1, which
loads the system libX11.so.6. Two libX11 copies then drive one display connection and xcb aborts the
process: "[xcb] Unknown sequence number while appending request" (python-build-standalone issue 146,
fixed in its release 20250808 by building libX11 with --disable-loadable-xcursor; that release has no
Python 3.8). glibc's dlopen returns an already loaded library with the same soname, so loading an empty
libXcursor.so.1 first makes libX11 find no Xcursor functions and use core X cursors, without loading the
system libX11. The same build looks for init.tcl next to the virtual environment's interpreter, where it
is missing, so TCL_LIBRARY and TK_LIBRARY are pointed at the base interpreter's libraries when unset.
Other interpreters (a separate _tkinter extension module) are left alone.
"""
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_problem = None  # None until prepare_tk has run in this process


def prepare_tk():
    """Apply the fixes above once per process, before the first tkinter.Tk(). Returns '' when done or not
    needed, else why the Xcursor stub could not be loaded (Tk may then abort on the first cursor)."""
    global _problem
    if _problem is None:
        _problem = _prepare()
    return _problem


def _prepare():
    if not sys.platform.startswith("linux") or "_tkinter" not in sys.builtin_module_names:
        return ""
    lib = Path(sys.base_prefix) / "lib"
    for variable, folder in (("TCL_LIBRARY", "tcl8.6"), ("TK_LIBRARY", "tk8.6")):
        if variable not in os.environ and (lib / folder).is_dir():
            os.environ[variable] = str(lib / folder)
    compiler = next((c for c in ("cc", "gcc", "clang") if shutil.which(c)), None)
    if compiler is None:
        return "no C compiler (cc, gcc, clang) to build the empty libXcursor.so.1 that keeps Tk from aborting"
    with tempfile.TemporaryDirectory() as folder:
        source, stub = Path(folder, "stub.c"), Path(folder, "libXcursor.so.1")
        source.write_text("")
        try:
            subprocess.run([compiler, "-shared", "-fPIC", "-Wl,-soname,libXcursor.so.1", "-o", str(stub), str(source)],
                           check=True, capture_output=True)
            ctypes.CDLL(str(stub), mode=ctypes.RTLD_GLOBAL)  # stays loaded after the file is removed
        except (OSError, subprocess.CalledProcessError) as error:
            return "could not build or load the empty libXcursor.so.1: %s" % error
    return ""
