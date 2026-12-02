"""Run scripts in fresh processes or inspect observed API capabilities."""
import argparse
import datetime
import json
import subprocess
import sys
from pathlib import Path

from . import model
from .contracts import catalog, v2025_hint
from .dose import Dose

CLASSES = {cls._api_type: cls for cls in vars(model).values()
           if isinstance(cls, type) and getattr(cls, "_api_type", "")}
CLASSES.update(FractionDose=Dose, TotalDose=Dose, MachineDB=model.MachineDB)


def capabilities(owner=None):
    result = []
    for name, info in catalog()["types"].items():
        if owner is not None and owner != name:
            continue
        cls = CLASSES.get(name)
        for method in info["methods"]:
            result.append({"owner": name, "method": method,
                           "implemented": cls is not None and hasattr(cls, "_api_" + method),
                           "v2025": v2025_hint(name, method)})
    return result


def hint_text(hint):
    """'v2025: requires A, B' (or: no required argument / different arguments / absent) for the api listing."""
    if not hint:
        return "v2025: no hint"
    if hint["status"] != "same":
        return "v2025: " + hint["status"] + " arguments" * (hint["status"] == "different")
    required = sorted(n for n, a in hint["arguments"].items() if a["required"])
    return "v2025: requires " + ", ".join(required) if required else "v2025: no required argument"


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    script_args = []
    if "--" in arguments:
        separator = arguments.index("--")
        script_args, arguments = arguments[separator + 1:], arguments[:separator]
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Run a Python script against a fresh synthetic session")
    run.add_argument("script", type=Path)
    run.add_argument("--fixture", type=Path)
    run.add_argument("--output", type=Path, help="New run directory; must not already exist")
    run.add_argument("--modern-import", action="store_true", help="Also provide the temporary raystation import shim")
    run.add_argument("--timeout", type=float, default=30)
    api = sub.add_parser("api", help="List observed API methods and implementation status")
    api.add_argument("owner", nargs="?")
    api.add_argument("--json", action="store_true")
    args = parser.parse_args(arguments)
    if args.command == "api":
        if args.owner is not None and args.owner not in catalog()["types"]:
            parser.error("Unknown observed type: " + args.owner)
        rows = capabilities(args.owner)
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            for row in rows:
                print("%s%-60s [%s]" % ("implemented  " if row["implemented"] else "unsupported  ",
                                        row["owner"] + "." + row["method"], hint_text(row["v2025"])))
            print(f"{sum(r['implemented'] for r in rows)}/{len(rows)} observed method contracts implemented")
        return 0
    if not args.script.is_file():
        parser.error("Script file does not exist")
    if args.fixture is not None and not args.fixture.is_file():
        parser.error("Fixture file does not exist")
    if not 0 < args.timeout < float("inf"):
        parser.error("Timeout must be positive and finite")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    output = (args.output or Path("runs") / stamp).resolve()
    if output.exists():
        parser.error("Output already exists; choose a new directory")
    output.mkdir(parents=True)
    command = [sys.executable, "-m", "rs_emulator.runner", "--output", str(output)]
    if args.fixture:
        command += ["--fixture", str(args.fixture.resolve())]
    if args.modern_import:
        command.append("--modern-import")
    command += [str(args.script.resolve())] + script_args
    with (output / "stdout.log").open("w", encoding="utf-8") as stdout, (output / "stderr.log").open("w", encoding="utf-8") as stderr:
        try:
            result = subprocess.run(command, stdout=stdout, stderr=stderr, timeout=args.timeout, check=False)
            exit_code = result.returncode
        except subprocess.TimeoutExpired:
            exit_code = 124
            (output / "report.json").write_text(json.dumps({"status": "timeout", "exit_code": exit_code,
                                                           "timeout_seconds": args.timeout}) + "\n", encoding="utf-8")
    for name, stream in (("stdout.log", sys.stdout), ("stderr.log", sys.stderr)):
        with (output / name).open(encoding="utf-8") as log:
            stream.write(log.read(1000000))
    print("Emulator run: " + str(output))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
