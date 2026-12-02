# RayStation scripting development environment

**English** | [한국어](README.ko.md)

Write, check and test RayStation (RS) Python scripts on your own computer before you run them in the clinical RS. The repository holds:

- **`rs_emulator`**: a stateful offline emulator of the RS scripting API. Scripts keep their normal `from connect import ...` imports and run against synthetic patients, plans, beams, ROIs and doses.
- **Observed API contracts**: the methods and properties RS actually exposed, captured from a real RS installation. They are used to check every call a script makes.
- **RS probes and an API exporter**: scripts you run inside RS (on a test patient) to collect the API metadata and to answer questions the emulator would otherwise have to guess.
- **Clinical scripts** developed with it: a batch 4D dynamic dose (4DDD) calculation, a 4DDD over every starting phase with their mean, a deprecated-machine override, a CT number replacement, a non-HU CBCT import and a per-layer spot extent table.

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

`audit` lists every property a script sets and every API call it makes. It flags properties RS refuses to set (`!!`), and keywords the help does not list or argument combinations RS refused (`??`). Resolve every `!!` and read every `??` before you run a script that sets members or passes new arguments in RS. `audit` reads `rs_api/observed_access.json`, which comes from `tools/probe_rs_setters.py` (below). Record each new RS observation in that tool's `OBSERVED`/`OBSERVED_CALLS`.

`tools/audit_public_script.py` inventories the attribute calls of a script without importing or running it. It is a triage tool, not a type checker.

## Clinical scripts

All of them run inside RS. Each is one file with its own window, and its module docstring documents its inputs, outputs and rules in full. The emulator cannot run dose computation, deformable registration, dose mapping or DICOM export, so the tests cover the logic around those calls. The RS steps themselves were confirmed in RS.

### Batch 4D dynamic dose: `scripts/rs_4ddd_batch.py`

Computes the 4D dynamic dose for a list of patients. The window has three panels:

**Prep** reads a CSV with one column of patients ([example](scripts/4ddd_patient_list_example.csv)).
- Each cell is a patient name when *Search by patient name* is checked (the default), otherwise a patient ID. Names may be written `HONG^GILDONG`, `Hong Gildong` or `홍길동`, and name words match with or without leading zeros (`091234` also finds `91234`). *Stop* ends the search or load after the current patient.
- With *Also search old (secondary) databases* checked, a patient missing from the primary database is also searched through the RS IndexService. After you confirm, such patients are upgraded to the primary database when loaded.
- The table has one column per patient and the rows PatientID, CaseName, PlanName, BeamSetName, ExamGroupName, Machine, MachineOverride, PlanningExam, PhaseExams and Status. You choose the case, plan, beam set and 4DCT group in each column.
- Defaults for all patients are set before loading:
  - *Plan names* (`1st-lung`) picks the plan with exactly that name, ignoring case: `1st-Lung` matches, `1st-lung-RF` and `1st-lung-261125` do not. Several comma-separated names are tried in order: `1st-lung, 1st-lung-RF` takes `1st-lung-RF` only where no `1st-lung` exists. A patient that matches none is not ready until you choose a plan, and Prep lists these patients when loading ends.
  - *G1 machine* / *G2 machine* (`G1_LS` / `G2`) are the MachineOverride proposed for a deprecated beam set of that machine type.
  - *CT table* (`OCT3`) is the CTTable proposed for old phase CTs.
- After a load, Prep writes what it read to `<patient list>_plan_info.csv`. *Load plan info* fills Prep from that file without opening any patient, for example later for `2nd-lung`.
- Plans are ordered by the institute's `1st-`, `2nd-`, ... prefix. Only 4DCT groups with phases 00..90 are offered. Prep first takes the group acquired on the planning CT's date (`GetExaminationDateTime` of the planning CT and of each group's first phase, also saved in the plan info CSV), as `rs_4ddd_start_phases.py` does. Otherwise the rules below decide, and failing those the group nearest by date, with a warning when the dates differ. The editable `ASSOCIATION_RULES` block at the top of the script links a plan to its group. By default the planning CT is either a phase itself or the AIP `Treatment-<tag>` of phases `00-<tag>`..`90-<tag>` or `<tag>-00`..`<tag>-90`, for example `Treatment-261110` and `261110-10`. A plan without a link keeps a group chosen by hand, with a warning.
- A beam set on a deprecated machine version needs a *MachineOverride*; the batch then rebuilds its beams on that machine, as the machine override script does. Each beam set is read on its own. A wobbling beam set (no spots), one without a treatment machine, or one that fails to read is shown as not usable with its reason, and the patient's other plans stay available. The *Machine* row says "newest version, usable" for a beam set already on the current machine version, and the plan info CSV records the same in `MachineState`.
- Choose the original plan, not a copy made by the override script. Scripted layers have no line spacing, which phase sorting needs, so Prep refuses such beam sets.

**Computing** reads the completed CSV and the target directory, then computes each patient in turn:
- on a new plan `<PlanName>-<YYMMDD>` of the start day, e.g. `1st-lung-261125`;
- with phase plans `<new plan>_<phase CT>`, e.g. `1st-lung-261125_00-250430`, so a later `2nd-lung` run on the same patient does not collide.
- A patient whose case already has that plan fails as "already computed". The exception is when that plan's ten phase plans and summed dose were saved by a run that stopped at the export: then only the export runs again.

**Progress** shows the current patient out of the total and the current 4DDD stage.

Outputs: per-phase effective (RBE) beam and beam-set doses (DICOM RTDOSE), the summed 4DDD dose (`.npy` plus grid `.json`) and a beam-dose report CSV. `tests/test_4ddd_batch.py` checks the CSV handling, the Prep selection logic, the phase sorting (against the original algorithm), the spot edits and the batch loop with its progress events.

`scripts/4DDD.py` is the original single-patient 4DDD script, revised to validate the gap fillers on one case. It shares the phase-rebuild functions with the batch, and a test keeps them identical. Like the starting-phase script, it gives phase beam sets without a Monte Carlo statistical uncertainty the source's (else the site's maximum) and computes phase CTs on an old conversion table on copies (`<phase CT>-copied`, reused by later runs; the copy saves the patient before the new plan is made).

### 4DDD over every starting phase: `scripts/rs_4ddd_start_phases.py`

Computes the 4DDD of the open case once for each starting phase 00..90 and their mean. Choose the plan, the 4DCT group, the breathing period and a new plan name `<new>` as in `4DDD.py` (there is no starting phase to choose). Choosing a plan also chooses the 4DCT group, by comparing acquisition dates (`GetExaminationDateTime`): among groups with phases 00..90, the one acquired on the planning CT's date, else the nearest one with an orange warning. The note under the inputs says which, and you can still change the group. Before anything is made, the script checks all ten starting phases: the 4DCT group must have phases 00..90, no plan name may be taken, and every beam must keep a layer in every phase. A plan on a deprecated machine version (RS refuses its dose: "Machine not found in database.") is found here too, and the machine of its type is proposed as in the batch (G1 -> G1_LS, G2 -> G2); the run stops here when there is none or a beam cannot be rebuilt on it. Phase CTs on an old CT-to-density table (RS refuses a dose on a CT without one: "No CT to density conversion table is selected for the image set.") get the batch's proposed table (`OCT3` when commissioned), and a beam set without a Monte Carlo statistical uncertainty (a plan last computed with pencil beam; RS refuses: "Statistical uncertainty must be set in order to compute dose") gets the site's maximum for clinical ion doses (1 % at the clinic); the log says both. It also checks, against the machine's scan speeds and dose rates per energy, that every layer of the plan and of each phase plan can be scanned at one dose rate, and logs the layers that cannot (RS refused one: "line scanning speeds are smaller than machine limit"). Then it makes:
- copies of the old phase CTs, as the batch's *CT copy*, on which every phase dose is computed. The patient is saved first and right before each import (RS refuses an import with unsaved changes: "State must be saved."), and once more when the copies are complete, before anything else is made, so the copies stay in the patient. A later run uses such a complete copy (`<phase>-copied`, current table, registered to its original) instead of copying again;
- the new plan `<new>` (on a deprecated machine: the beam set rebuilt on the proposed machine as `rs_machine_override.py` does, without prescription or objectives, so every phase plan uses that machine) and the External and table ROIs on the phase CTs;
- for each starting phase, ten phase plans `<new>_S<start>_<phase CT>`: with *Rebuild phase plans with gap fillers* ticked (the default, as the batch and the revised `4DDD.py`), a starting phase whose phases leave a layer gap gets its phase plans rebuilt with gap fillers (each weighted at 1.05 x the fewest MU per cm of its own layer), since RS refused `RemoveSpots` across a gap below the line weight limit in the batch; otherwise alternative plans with RemoveSpots as the original `4DDD.py`, and the log lists the batch's phase check for them. Each phase plan's dose is computed as soon as it is made (so a refused dose stops the run after one phase plan); after the first starting phase's doses the deformable registration group is made once (or reused); then the doses are mapped to the planning CT and summed into `<new>_S<start>` (weight 1, since each phase plan holds only its phase's spots);
- `<new>_mean`, the sum of all 100 mapped doses with weight 1/10, which is the mean of the ten 4DDDs.

That is 100 phase plans and 100 Monte Carlo dose computations, about ten times the dose stage of one 4DDD. RS scripting cannot delete plans, so all of them stay in the case. RS calls run in a background thread. The window shows the starting phase, the stage with its phase CT (for example *Dose computation (6/10)*), the overall step count, the elapsed time, the remaining time estimated from the starting phases already done, and a log. `tests/test_4ddd_start_phases.py` checks the copied functions, compares the phase plans with `4DDD.py`'s, and checks the run order and weights with a fake case, plus the progress window.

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

### CT number replacement: `scripts/rs_ct_hu_remap.py`

Replaces CT numbers in a copy of a CT on the open patient. It needs only the standard library.

- Choose a CT, a list of `old:new` CT numbers and an optional tolerance. The default list is for the Lipiodol R2 digital phantoms: `140:122, ..., 1071:1061`.
- The script saves the patient and exports the CT anonymized with new UIDs, as the override script's CT copy does. It then replaces every voxel equal to an old CT number in the exported files (uncompressed little-endian DICOM, 16-bit pixels; read and written with `struct`/`array`).
- It imports the result as `<CT>-HUremap` with an identity registration, the original's CT-to-density table and its ROI geometries. When an old CT number is not found, nothing is imported.
- `tests/test_ct_hu_remap.py` checks the pixel rewrite on hand-built explicit and implicit VR files with nested undefined-length sequences.

### Non-HU CBCT import: `scripts/rs_cbct_import.py`

Imports a CBCT exported with non-HU values (MedCom, StationName `GANTRY_1`: Rescale Type `US`, 16-bit unsigned pixels 0..18649 with tissue near 4400) into the current case. It needs only the standard library.

- Choose the folder with the CBCT DICOM files, a commissioned CBCT imaging system, and the CT-to-density table: five thresholds in CBCT values (Air/Lung, Lung/Adipose, Adipose/Tissue, Tissue/Bone, Bone/Other) or the table of another CBCT image of the case.
- Every CT file with Rescale Type `US` is copied to a temporary folder with its pixels divided by 16 (rounded half up, as `Script_scale_LWJ.m` did with MATLAB), BitsStored 12, HighBit 11, Rescale Type `HU`, new SOP Instance UIDs and one new Series Instance UID per source series. Smallest/Largest Image Pixel Value are removed. Study, frame of reference and geometry are kept, the source files are not changed, and other files (e.g. an HU planning CT) are skipped.
- The patient is saved and the copy imported into the case. A Patient ID that differs from the current patient's is imported only after confirmation. Each imported examination then gets the CBCT imaging system (RayStation sets Modality `CBCT`) and the density table. Check the table and save the patient.
- Thresholds are in the divided values. For the 2024 sample, air inside the field of view is about 45..75 and tissue about 275.
- `tests/test_cbct_import.py` checks the rewrite on hand-built explicit and implicit VR files and the RS call sequence with fakes. The conversion was also checked against pydicom on the MedCom sample. The RS steps (`ImportDataFromPath`, `SetCtToDensityTableForCbctImage` with a Python list of five ints) are not yet confirmed in RayStation: try them on a test patient first.

### Spot extent per layer: `scripts/rs_spot_extent.py`

Shows, for every energy layer of the current beam set, the largest spot positions on each side: one row per layer (beam, layer number from 1, nominal energy) with +x (largest x), -x (smallest x), +y and -y in cm, as RayStation stores the spot positions (not rotated by the collimator angle). Read only. `tests/test_spot_extent.py` checks the values on the observed fixture.

## Collecting API data from RayStation

Run these inside RS on a **test patient**. Unless stated otherwise they are read only; close the patient without saving.

| Tool | Purpose |
| --- | --- |
| `tools/export_rs_api.py` | Exports RS API metadata without calling planning or dose methods. Standard library only. Select it in RS to choose an output folder, or run `main([...])` from an RS console. See [RS export instructions](docs/API_EXPORT.md) |
| `tools/probe_raystation.py` | One script, one result file `rs_probe_<date>_<time>.json` (details below) |
| `tools/probe_rs_setters.py` | Learns which properties a script can set; copy its `.json` to `rs_api/observed_access.json` for `audit` |
| `tools/probe_ambiguous.py` | Answers the questions the emulator still guesses at (missing-member exceptions, prescription names, ...) |
| `tools/probe_layer_copy.py` | Compares a converted plan with its source, layer by layer |
| `tools/probe_batch_failures.py` | With a beam set on a deprecated machine selected: each commissioned ion machine's range shifters, snouts and spot tunes, the values the beams use, and `CreatePBSIonBeam`'s help |
| `tools/probe_line_weights.py` | Probes the line weight limit behind ComputeDose's "line weights are outside machine limits" refusals of 4DDD phase plans |
| `tools/probe_phase_rebuild.py` | Tests whether rebuilding a phase beam set with filler spots passes ComputeDose, and how far that moves the dose |
| `tools/probe_mc_uncertainty.py` | Checks whether a script can give a rebuilt phase beam set the source's Monte Carlo settings (statistical uncertainty), so that ComputeDose accepts it |

**`probe_raystation.py`** runs with a PBS plan selected. Without `VALIDATE` it sets, calls and saves nothing. It records, in sections, writing the file after every section so a run that RS ends keeps what was read:
- **objects**: each object's help and `dir()` names, the contract properties read once (patient and free-text values redacted), and the commands looked up but not called (help arguments and `Returns:`, Python signature, .NET reflection signature when reachable);
- **devices**: every beam of the case's plans with its `RangeShifterId` and its first layer's `LeafPositions`;
- **bridge**: each object's members with their access as RS's scripting service reports them (`GetMembers`), and where that disagrees with the help;
- **hints**: .NET reflection over the bridge assemblies, their file versions (the RS build), documentation files, and the installation's file names and Python packages;
- **sources**: the `connect` sources and the installed `raystation.v2025` package;
- **census**: every type of object reachable from the roots and the case's machines, bounded by `MAX_CENSUS_OBJECTS`/`MAX_CENSUS_SECONDS`. Open a test case with as many kinds of data as possible, since only data that exists is met.

`VALIDATE = True` also calls each command with one made-up keyword so that RS's argument check answers. It stops at the first call that runs and never calls save, export, import, load or close. `tools/export_rs_api.py --from-probe <file> --output <dir>` turns a probe result into the usual API export, so the exporter need not run in RS.

**Regenerating the contracts** from the local captures:

```bash
uv run python tools/build_rs_contracts.py rs_api/api_catalog.json \
    --census rs_api/probes/rs_probe_20261127_185808.json rs_api/probes/rs_probe_20261127_190437.json
uv run python tools/build_v2025_hints.py rs_api/probes/rs_probe_20261127_190437.json
```

`build_v2025_hints.py` writes, for each contract command whose argument names match RS v2025's typed API, which arguments v2025 requires and their types. These hints describe another RS version: `rs-emulator api` and `audit` show them, but they are never enforced.

## Tests and lint

```bash
uv run python -m unittest discover -s tests                    # 226 tests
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
