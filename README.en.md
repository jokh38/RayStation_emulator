# RayStation scripting development environment

[한국어](README.md) | **English**

Write, check and test RayStation (RS) Python scripts on your own computer before you run them in the clinical RS. The repository holds:

- **`rs_emulator`**: a stateful offline emulator of the RS scripting API. Scripts keep their normal `from connect import ...` imports and run against synthetic patients, plans, beams, ROIs and doses.
- **Observed API contracts**: the methods and properties RS actually exposed, captured from a real RS installation. They are used to check every call a script makes.
- **RS probes and an API exporter**: scripts you run inside RS (on a test patient) to collect the API metadata and to answer questions the emulator would otherwise have to guess.
- **Clinical script** developed with it: a deprecated-machine override.

Development uses a single uv `.venv` on CPython 3.8.20, pinned in `.python-version`, which matches the CPython 3.8 scripting environment of RS.

---

## Contents

1. [Repository layout](#repository-layout)
2. [Requirements](#requirements)
3. [Setup and quick start](#setup-and-quick-start)
4. [Running scripts in the emulator](#running-scripts-in-the-emulator)
5. [What the emulator supports](#what-the-emulator-supports)
6. [Checking a script before running it in RayStation](#checking-a-script-before-running-it-in-raystation)
7. [Clinical scripts](#clinical-scripts)
8. [Collecting API data from RayStation](#collecting-api-data-from-raystation)
9. [Tests and lint](#tests-and-lint)
10. [Patient data and local folders](#patient-data-and-local-folders)
11. [Documentation](#documentation)

---

## Repository layout

| Path | Contents |
| --- | --- |
| `src/rs_emulator/` | The emulator package and its `rs-emulator` command line |
| `src/rs_emulator/data/` | `contracts.json` (observed API contracts) and `v2025_hints.json` (argument hints from the RS v2025 typed API) |
| `scripts/` | Clinical RS scripts. Each is a single file that runs in RS as is |
| `tools/` | Local build and audit tools, and the probes and exporter that run inside RS |
| `tests/` | unittest suite for the emulator, the tools and the clinical scripts |
| `fixtures/` | Synthetic (`synthetic/`) and RS-observed (`observed/`) session fixtures |
| `examples/` | Small example scripts for the emulator |
| `references/public_raystation/` | MIT-licensed public RS scripts used as compatibility cases |
| `docs/` | User guides, plan and catalogs; `docs/core/` holds the project goal and architecture |
| `corpus/`, `rs_api/`, `local/`, `runs/` | Local only, ignored by Git (see [Patient data and local folders](#patient-data-and-local-folders)) |

## Requirements

- [uv](https://docs.astral.sh/uv/) and CPython 3.8.20. The project disables automatic interpreter downloads (`python-downloads = "never"`), so if 3.8.20 is missing, install it once from a directory outside the project: `uv python install 3.8.20`.
- numpy 1.19.5, the version in RS 2023B's script Python. `uv sync` installs it.
- Linux only: a C compiler (`cc`) for the Tk workaround below, and `xvfb-run` to run the Tk window tests without a desktop.

## Setup and quick start

```bash
uv venv --python cpython@3.8.20
uv sync --locked
uv run python --version                      # Python 3.8.20

uv run rs-emulator run examples/inspect_dose.py
uv run rs-emulator run examples/create_plan.py
uv run rs-emulator api BeamSet               # contracts and implementation status of one type

uv run python -m unittest discover -s tests -v
xvfb-run -a uv run python -m unittest discover -s tests   # also runs the Tk window tests without a desktop
```

**Tk on Linux.** uv's Python 3.8 on Linux bundles an old libX11 that aborts Tk at the first widget with a cursor (python-build-standalone issue 146; no fixed 3.8 build exists). `rs_emulator.tk_support.prepare_tk()` works around it by loading an empty `libXcursor.so.1` first, which needs `cc`. The emulator runner and the window tests call it; call it yourself before `tkinter.Tk()` in other local Tk code. RS itself (Windows) is not affected.

## Running scripts in the emulator

Run your own script without changing its RS imports:

```bash
uv run rs-emulator run path/to/script.py --fixture fixtures/synthetic/small_case.json
uv run rs-emulator run my_script.py -- --my-script-option value    # arguments after -- go to the script
```

| Option | Meaning |
| --- | --- |
| `--fixture <json>` | Session data to start from (default: the built-in synthetic session) |
| `--output <dir>` | New run directory; it must not exist yet (default: a new `runs/<timestamp>/`) |
| `--modern-import` | Also provide the temporary `raystation` import shim |
| `--timeout <s>` | Stop the script after this many seconds (default 30) |

Each run starts a fresh process and a fresh synthetic session, and writes `stdout.log`, `stderr.log` and `report.json` (API trace and state summary) to its run directory. `connect` exists only while the script runs: the package installs no top-level `connect.py`, and a session refuses to replace a real `connect` module that is already loaded.

Use the emulator from a test:

```python
from rs_emulator import Session

session = Session.synthetic()
with session.activate():
    from connect import get_current

    beam_set = get_current("BeamSet")
    result = beam_set.FractionDose.GetDoseStatistic(RoiName="Target", DoseType="Average")
    assert result == 200.0

assert session.trace[-1]["status"] == "ok"
```

Fixtures: `fixtures/synthetic/small_case.json` (default proton case), `fixtures/synthetic/photon_static.json` (static photon plan) and `fixtures/observed/g1_ls_4dct.json` (synthetic patient whose equipment follows what RS showed: a plan on a deprecated G1_LS version, a planning CT with an old conversion table and a 4DCT group 00..90; see [its README](fixtures/observed/README.md)). Examples: `examples/inspect_dose.py`, `examples/create_plan.py` and `examples/unsupported_calculation.py`, which shows the error for a calculation the emulator does not run.

See the [emulator guide](docs/EMULATOR.md) for fixture configuration, numerical conventions, the trace format and how to add behavior.

## What the emulator supports

- **Contracts:** 154 types with 595 method contracts and 1179 property contracts. The 2026-11-27 probe census on a G1_LS and a G2 case added 135 types to the 19 originally captured. These are an observed subset, not the complete RS API.
- **Executable handlers:** 62 of the 595 methods (run `uv run rs-emulator api` for the current list). They cover the context (`get_current`), collections, basic plan, beam set, beam, ROI and POI operations, dose queries and selected edits.
- **Everything else fails loudly:** a known but unimplemented call raises `UnsupportedAPIError`, a subclass of `NotImplementedError`. A missing member, an unknown keyword or a write to a read-only member raises an error, with RS's own messages where they were observed (`Object has no member ...`, `Member ... cannot be mutated directly.`). The emulator never fakes a successful dose computation, optimization, deformable registration or external service result.
- **Provenance:** the contracts came from RS's CPython 3.8.7. The emulator runs on CPython 3.8.20: same minor version, but the patch version and the operating system differ. Full RS API, legacy IronPython, numerical and Windows UI compatibility are not claimed. Passing local tests does not replace validation in RS.

To add behavior: add a handler `_api_<MethodName>` on its model class in `src/rs_emulator/model.py`, add fixture data and tests. The name must exist in the contracts. `rs-emulator api` then reports it as implemented.

## Checking a script before running it in RayStation

```bash
uv run python tools/rs_api_access.py audit scripts/rs_machine_override.py
uv run python tools/rs_api_access.py members      # the property access table
```

`audit` lists every property a script sets and every API call it makes. It flags properties RS refuses to set (`!!`), and keywords the help does not list or argument combinations RS refused (`??`). Resolve every `!!` and read every `??` before you run a script that sets members or passes new arguments in RS. `audit` reads `rs_api/observed_access.json`: a `tools/probe_raystation.py` result run with `SETTERS = True` (below). Record each new RS observation in that tool's `OBSERVED`/`OBSERVED_CALLS`.

`tools/audit_public_script.py` inventories the attribute calls of a script without importing or running it. It is a triage tool, not a type checker.

## Clinical scripts

All of them run inside RS. Each is one file with its own window, and its module docstring documents its inputs, outputs and rules in full. The emulator cannot run dose computation, deformable registration, dose mapping or DICOM export, so the tests cover the logic around those calls. The RS steps themselves were confirmed in RS.

### Deprecated machine override: `scripts/rs_machine_override.py`

Converts a plan on a deprecated machine version to the latest commissioned version, on the open patient.

- Choose a plan and a target machine per beam set, then *Convert this plan*. It makes `<Plan>-<YYMMDD>` (today, e.g. `1st-lung-261125`) and leaves the original unchanged.
- RS scripting cannot change a beam's machine or copy a beam across machine versions, so every beam is rebuilt layer by layer:
  - the collimator angle is kept when the machine supports it;
  - the range shifter and snout follow the machine;
  - the line segments get RaySearch's adjustment;
  - the layer weights are sent so that RS stores the source's.
- The copy is checked against the source in MU, layers and spot weights. The patient is saved only when every copy matches. Beams with a block or MLC are refused.
- A deprecated beam set's target starts on the default of its machine type (`G1` → `G1_LS`, `G2` → `G2`; `DEFAULT_MACHINES`). A *Machine* drop-down next to the plan sets every target at once.
- When the planning CT uses an old CT-to-density table (an imaging system no longer commissioned, or an older version), *CT conversion table* proposes a current one (`OCT3`, `DEFAULT_CT_TABLE`). The CT is then copied: the patient is saved, the CT is exported by DICOM, given new UIDs with pydicom and re-imported with its ROI geometries. The new plan is made on the copy.
- With *Compute the final dose* ticked (the default), each new beam set's final dose is computed with IonMonteCarlo on its source's dose grid voxel size after the copy check.
- A status line and progress bar show the beam and layer being built. After a successful conversion, the script ends when its result message is closed.

## Collecting API data from RayStation

Run these inside RS on a **test patient**. Unless stated otherwise they are read only; close the patient without saving.

| Tool | Purpose |
| --- | --- |
| `tools/export_rs_api.py` | Exports RS API metadata without calling planning or dose methods. Standard library only. Select it in RS to choose an output folder, or run `main([...])` from an RS console. See [RS export instructions](docs/API_EXPORT.md) |
| `tools/probe_raystation.py` | One script, one result file `rs_probe_<date>_<time>.json` (details below) |

**`probe_raystation.py`** runs with a PBS plan selected. Without `VALIDATE` and `SETTERS` it sets and saves nothing and calls only read-only commands (`QUERIES`). It records, in sections, writing the file after every section so a run that RS ends keeps what was read:
- **objects**: each object's help and `dir()` names, the contract properties read once (patient and free-text values redacted), and the commands looked up but not called (help arguments and `Returns:`, Python signature, .NET reflection signature when reachable);
- **devices**: every beam of the case's plans with its `RangeShifterId` and its first layer's `LeafPositions`;
- **bridge**: each object's members with their access as RS's scripting service reports them (`GetMembers`), and where that disagrees with the help;
- **hints**: .NET reflection over the bridge assemblies, their file versions (the RS build), documentation files, and the installation's file names and Python packages;
- **sources**: the `connect` sources and the installed `raystation.v2025` package;
- **roots** and **connect**: which `get_current` names answer (`ui` and a made-up name too), and every member of the `connect` module with its signature and documentation;
- **behaviour**: how the scripting bridge acts: the error for a missing member and `hasattr`, collection indexing (number, negative, by name, past the end), `in`, identity, `str`/`repr`;
- **queries**: the read-only commands of `QUERIES` (machine, imaging system, site and template lists, plan and beam set info, dose grid, isocenter data, ROI geometry and dose statistics), called with fixed or derived arguments: the shape of what they return, with values only for machine, site and template data; `MachineFeasibilityTest` of the current beam set on every commissioned machine;
- **census**: every type of object reachable from the roots, every commissioned machine and the objects the queries returned, with the type (never the value) of each property, bounded by `MAX_CENSUS_OBJECTS`/`MAX_CENSUS_SECONDS`; `CENSUS_UI = True` also walks `get_current("ui")`. Open a test case with as many kinds of data as possible, since only data that exists is met.

`SETTERS = True` writes every property of the open objects back with its own value and records which ones a script can set (values are never recorded); copy the result to `rs_api/observed_access.json` for `audit`. `VALIDATE = True` also calls each command with one made-up keyword so that RS's argument check answers. It stops at the first call that runs and never calls save, export, import, load or close. `tools/export_rs_api.py --from-probe <file> --output <dir>` turns a probe result into the usual API export, so the exporter need not run in RS.

**Regenerating the contracts** from the local captures:

```bash
uv run python tools/build_rs_contracts.py rs_api/api_catalog.json \
    --census rs_api/probes/rs_probe_20261127_185808.json rs_api/probes/rs_probe_20261127_190437.json
uv run python tools/build_v2025_hints.py rs_api/probes/rs_probe_20261127_190437.json
```

`build_v2025_hints.py` writes, for each contract command whose argument names match RS v2025's typed API, which arguments v2025 requires and their types. These hints describe another RS version: `rs-emulator api` and `audit` show them, but they are never enforced.

## Tests and lint

```bash
uv run python -m unittest discover -s tests                    # 133 tests
xvfb-run -a uv run python -m unittest discover -s tests       # including the Tk window tests (Linux)
uv run --with ruff ruff check src tools tests scripts         # line length 120, set in pyproject.toml
```

`pyproject.toml` also ignores UP031 (the RS scripts use %-formatting as validated in RS) and BLE001 (calls into RS are caught broadly on purpose, since they raise .NET exceptions of unknown type).

## Patient data and local folders

Patient data must never enter Git. These folders are local and ignored:

| Folder | Contents |
| --- | --- |
| `rs_api/` | Raw RS API captures, which can include patient labels in help headers; probe results and RS logs under `rs_api/probes/` |
| `corpus/` | The original local clinical scripts, DICOM and data; `corpus/local_scripts/` holds colleagues' and RaySearch scripts used as references (not published) |
| `local/` | Patient lists and other run inputs |
| `runs/` | Emulator run outputs |

`*.dcm` files and `.env` files are ignored everywhere. The tracked `contracts.json` holds names, parameter lists, access metadata and a provenance hash only: no raw help text, patient labels or values, internal object IDs or guessed return types.

## Documentation

- [Emulator guide](docs/EMULATOR.md): setup, module use, fixtures, runner, conventions and tests
- [RS export instructions](docs/API_EXPORT.md): metadata collection and coverage limits
- [Implementation plan](docs/EMULATOR_PLAN.md): requirements and longer-term roadmap
- [Public script catalog](docs/PUBLIC_SCRIPT_CATALOG.md), its [machine-readable index](docs/public_script_catalog.json) and the [MIT reference code](references/public_raystation/README.md)
- Project docs in [`docs/core/`](docs/core/): [goal](docs/core/goal.md) and [architecture](docs/core/architecture.md)

## License

[MIT](LICENSE). The scripts under `references/public_raystation/` keep their own MIT notices and copyright holders.

## Disclaimer

This is an independent development aid. It is not affiliated with, endorsed by or supported by RaySearch Laboratories; RayStation is a trademark of RaySearch Laboratories AB. No RaySearch software is included: `contracts.json` and `v2025_hints.json` hold only member names, argument names, access flags and type hints observed in an installed RayStation, and the files under `references/public_raystation/` are third-party MIT-licensed scripts with their own notices.

The emulator is not a treatment planning system and its synthetic dose is not physics. Passing local tests is not clinical validation. The clinical scripts in `scripts/` were written for one clinic's RayStation 2023B and proton machines (machine names, range shifters, snouts and limits are that clinic's); commission and validate any use in your own RayStation on test patients first. No patient data is in this repository; all fixtures and test patients are synthetic. Internal design and incident logs referred to in some comments (`decision.md`, `failure.md`) and the local `corpus/` are not published.

The Korean [README.md](README.md) is the reference; follow it where the two differ.
