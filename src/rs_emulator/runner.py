"""Child-process entry point. Running arbitrary Python is not sandboxed."""
import argparse
import json
import os
import platform
import runpy
import sys
import traceback
from pathlib import Path

from . import Session, __version__
from .tk_support import prepare_tk


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--modern-import", action="store_true")
    parser.add_argument("script", type=Path)
    parser.add_argument("script_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    script = args.script.resolve()
    output = args.output.resolve()
    report = {"emulator_version": __version__, "python": platform.python_version(),
              "python_executable": sys.executable, "script": str(script),
              "backend": "synthetic-array", "status": "error"}
    session = None
    exit_code = 1
    try:
        session = Session.from_fixture(args.fixture) if args.fixture else Session.synthetic()
        report["before"] = session.snapshot()
        output.mkdir(parents=True, exist_ok=True)
        os.chdir(output)
        sys.path.insert(0, str(script.parent))
        sys.argv = [str(script)] + args.script_args
        problem = prepare_tk()  # scripts with a Tk window; see tk_support
        if problem:
            print("rs-emulator: tkinter may abort: " + problem, file=sys.stderr)
        with session.activate(modern_import=args.modern_import):
            runpy.run_path(str(script), run_name="__main__")
        exit_code = 0
    except SystemExit as error:
        exit_code = error.code if isinstance(error.code, int) else (0 if error.code is None else 1)
        if exit_code:
            report["error"] = {"type": "SystemExit", "message": str(error.code)}
    except BaseException as error:
        report["error"] = {"type": type(error).__name__, "message": str(error)}
        traceback.print_exc()
    finally:
        report["status"] = "ok" if exit_code == 0 else "error"
        report["exit_code"] = exit_code
        if session is not None:
            report["after"] = session.snapshot()
            report["trace"] = session.trace
        output.mkdir(parents=True, exist_ok=True)
        (output / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
