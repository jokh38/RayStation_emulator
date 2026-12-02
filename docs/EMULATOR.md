# Run RayStation scripts locally

The `rs_emulator` package provides a stateful offline test environment. Its single uv virtual environment uses CPython 3.8.20. The captured API came from CPython 3.8.7 in RS: the Python minor version matches, while patch version, operating system and RS integration remain distinct.

The package contains 595 observed method contracts and 1179 property contracts across 154 types (19 captured types and 135 from the 2026-11-27 probe census). Run `rs-emulator api` for the current executable handler count. Other known methods raise `UnsupportedAPIError`, a subclass of `NotImplementedError`. These counts describe the captured subset and implemented handler presence, not complete RS compatibility or numerical validation against RS.

## Install using CPython 3.8 only

From the repository root:

```bash
uv venv --python cpython@3.8.20
uv sync --locked
uv run python --version
uv run python -c 'import platform; print(platform.python_implementation())'
```

Expected output is `Python 3.8.20` and `CPython`. `.python-version` pins `cpython@3.8.20`, and `pyproject.toml` restricts the supported Python range to `>=3.8,<3.9`. It sets `python-preference = "only-managed"` and `python-downloads = "never"`, so CPython 3.8.20 must already be installed in uv's managed interpreter store. Setup fails if it is unavailable. NumPy 1.19.5 and this package are locked in `uv.lock`.

Activate the environment for editor or direct shell use with `source .venv/bin/activate`. `uv run` selects it without activation. `.venv/` remains ignored by Git; the pin, project configuration and lockfile reproduce the setup.

Contract resource loading uses `pkgutil.get_data`, which works on Python 3.8, in place of the newer `importlib.resources.files` API. Runtime verification checks both the CPython implementation and the 3.8 minor version. Local validation results are recorded below.

## Run an existing script

```bash
uv run rs-emulator run examples/inspect_dose.py
uv run rs-emulator run examples/create_plan.py
uv run rs-emulator run my_script.py --fixture fixtures/synthetic/small_case.json --output runs/my-test
```

The script can keep its RS imports:

```python
from connect import get_current, CompositeAction

case = get_current("Case")
print(case.TreatmentPlans[0].Name)
```

Every CLI invocation starts a new process and a fresh synthetic session. `connect` is supplied only while the script runs. The package does not install a top-level `connect.py`, and an in-process session refuses to replace an already loaded real `connect` module.

Use `--` to pass arguments to the script:

```bash
uv run rs-emulator run my_script.py -- --my-script-option value
```

A run creates `stdout.log`, `stderr.log`, and `report.json`. The report includes the interpreter, backend, API trace, error status, and before/after state summaries. The script's working directory is the new output folder; its own directory remains on the import path for sibling modules. This keeps ordinary relative output files with the run. Absolute file paths and arbitrary Python network/file access are still possible: this is not a security sandbox.

An existing output directory is rejected. The default timeout is 30 seconds and can be changed with `--timeout`. Unsupported calls and script exceptions give a nonzero exit status and an error report. A timeout kills the child process and writes a timeout report; no final state snapshot is promised for a killed process.

## Public script compatibility triage

```bash
uv run python tools/audit_public_script.py references/public_raystation/Kiragroh/PAM-BAM/scripts/raystation/PAM_BAM.py
uv run rs-emulator run path/to/your_reviewed_script.py --modern-import --fixture fixtures/synthetic/photon_static.json
```

The first command parses source without importing it: method names and keyword candidates do not prove receiver type, compatibility or implemented behavior. The second command is for **reviewed** code and is not a sandbox. `--modern-import` also supplies the temporary `raystation` shim, mirroring the already emulated entry points; it does not mimic version-specific submodules, act as a real RayStation runtime, or replace an imported real module. In process use `Session.activate(modern_import=True)`. Legacy `connect` stays the default.

The static photon fixture is opt-in, nonclinical, and read-only for beam and segment data. It exposes a synthetic machine, MLC and jaws but does not calculate photon dose or support arc, dynamic delivery, plan mutation, clinical QA releases or actual commissioned geometry. ROI bounding and voxel queries operate on stored synthetic occupancy. The emulated voxel API uses center sampling, coverage mapped to the uint8 range 0–255 and x-fastest byte ordering; these are documented fixture semantics, not an assertion of identical native output. The supplemental `StructureSet.ComparisonOfRoiGeometries` exposes only `DiceSimilarityCoefficient` for nonempty binary masks on the same synthetic grid with `ComputeDistanceToAgreementMeasures=False`. Distance and fractional/empty-mask conventions are intentionally unsupported. This supplemental call is separate from the captured-catalog total. See the [public script catalog](PUBLIC_SCRIPT_CATALOG.md).

## Use the module in a test

```python
from rs_emulator import Session

session = Session.synthetic()
with session.activate():
    from connect import get_current

    beam_set = get_current("BeamSet")
    result = beam_set.FractionDose.GetDoseStatistic(
        RoiName="Target", DoseType="Average"
    )
    assert result == 200.0

assert session.trace[-1]["status"] == "ok"
```

For explicit test imports, `from rs_emulator.connect import get_current` is also available inside an active session. Use ordinary RS imports in scripts intended for RS; keep the emulator dependency in the test harness.

`Session()` creates a session without selected patient objects. `Session.synthetic()` creates the default case. `Session.from_fixture(path)` loads a JSON configuration. Nested activations restore the previous session even after exceptions.

## Available behavior

| Area | Implemented behavior |
| --- | --- |
| Context | Patient, Case, Plan, BeamSet, Examination, and database roots; current selection changes when a plan is selected or loaded. |
| Collections | Ordered iteration, integer and exact-name indexing, `.Count`, negative indexes and reverse iteration. Ambiguous duplicate-name lookup raises `KeyError`. |
| Planning | Add/query/load plans, `AddNewPlanFromBeamSets`, `CreateAlternativePlan`, proton beam sets and PBS/line-scanning beams (range shifter, snout edit, isocenter data), prescriptions (ROI types and POI, primary reference, auto-scale), optimization functions with their parameters, machine feasibility test (collimator range), dose grid. |
| Modeling | Create ROIs/POIs, update POI coordinates, inspect synthetic ROI presence, center and volume, derive ROI occupancy from dose. |
| Editing | Remove spots or layers, set spot positions, set a new beam's MU, rename an examination; edits invalidate both fraction and plan dose. |
| Energy layers | `CreatePBSIonSegment` as RayStation showed it (2026-11-23): a layer's weight sum is the previous layer's times the sum sent, ratios kept, the beam normalized to 1; `RelativeWeight` is the layer sum; scripted layers get `SpotGridSpacing` 0; `SpotSpacing` with `SpotPositions` and, while `session.line_segment_rule` is on (before v2025), line segments of a multiple of the minimum scan length are refused with RayStation's messages. |
| CT copy | `ScriptableDicomExport` writes a manifest (no pixels), `QueryPatientsFromPath`/`QueryStudiesFromPath`/`QuerySeriesFromPath`/`ImportDataFromPath` read it back as a new examination (new frame of reference unless UIDs are retained), identity frame-of-reference registration with `SetFoRRegistrationMatrix`, `EquipmentInfo.SetImagingSystemReference`, `CopyRoiGeometries` (every argument required, as RayStation requires `TargetExaminationNamesToSkipAddedReg`), `GetSiteSettings`. |
| Dose | Array-backed point interpolation, average/min/max, weighted step-DVH queries, grid ROI information, maximum-dose position on total dose, flat-array dose replacement and total-dose updates. |
| Script helpers | `CompositeAction`, progress events, scripted responses to `await_user_input`. |
| Machine access | Synthetic proton machines with fixture parameters (commissioning time, collimator range, scanning speed, time resolution) and CT imaging systems with commissioning times; a beam set's `MachineReference.CommissioningTime` can name an older version. No commissioned machine data. |

Inspect exact coverage:

```bash
uv run rs-emulator api
uv run rs-emulator api BeamSet
uv run rs-emulator api FractionDose --json
```

Unknown member names raise `AttributeError("Object has no member 'X'.")`, and value records (`MachineReference`, `ImagingSystemReference`) raise `KeyError`, as RayStation did (`tools/probe_ambiguous.py`, 2026-11-24). Commissioning times are `DateTime` objects, not text, as RayStation's `System.DateTime`. Known properties without a fixture value raise `UnsupportedAPIError`; `hasattr` can therefore propagate that error for known but unloaded properties. Writing a read-only property raises `InvalidOperationException` with RayStation's message ("Member X cannot be mutated directly."); supported writable properties have explicit setters, and members RayStation was seen to accept although the capture marks them read only (`_observed_writable`) are allowed. Fixture records and coordinate records are read-only. To update a POI, assign a complete coordinate mapping to its geometry's `Point` property.

All RS method calls use keyword arguments; a positional one raises `TypeError("Method must be called with named arguments.")`, as RayStation's `connect_cpython.py` does. Captured parameter names are checked, and implemented handlers enforce their required inputs and supported options. These handler defaults are emulator conventions when the original metadata did not establish a default. A cataloged argument can still be unsupported by a particular handler; it raises an error instead of being ignored.

`Save()` stores an in-memory snapshot accessible as `session.saved_state`. It does not persist a clinical database or automatically write a patient file. `CompositeAction` groups trace events and retains mutations if a later statement raises; rollback is not implemented. `await_user_input` requires a response in `session.inputs` or the fixture's `inputs` list; it does not silently continue.

## Synthetic fixture and numerical conventions

`fixtures/observed/g1_ls_4dct.json` models what RayStation showed in 2026-11 (README beside it): G1_LS on an older version, G2, a CT on an old conversion table, a 4DCT group and line-scanning layers; `tests/test_emulator_observations.py` runs the machine override and the 4DDD batch on it up to the dose computation.

The default fixture is `fixtures/synthetic/small_case.json`. It contains a synthetic patient, one examination, one plan/beam set, one beam/layer, two ROIs and an isocenter POI. Both ROIs occupy the whole default grid. Modify the JSON to specify different names, fraction count, POIs, masks, or dose values. Unknown top-level fields are rejected.

- Coordinates and voxel dimensions are cm; volume is cc; dose is cGy.
- Arrays have shape `(z, y, x)` and flatten with x changing fastest.
- `grid.corner` is the synthetic grid's lower boundary. Voxel centers are `corner + (index + 0.5) * spacing`.
- The default fraction dose is `200 + 10*x + 20*y + 30*z`. Dose at `(0,0,0)` is 200 cGy; total dose scales by 30 fractions.
- Point queries use trilinear interpolation within the voxel-center domain. Frame-of-reference mismatch or out-of-domain points raise `ValueError`; no zero padding or registration is implied.
- ROI masks are occupancy weights in `[0,1]`. Average dose is occupancy-weighted. Empty ROI dose statistics/DVH queries return zeros according to the captured documentation.
- Dose-at-volume uses a descending weighted step distribution, with D0 equal to the maximum and D1 the minimum. Volume-at-dose counts occupancy at dose greater than or equal to the threshold. These are explicit synthetic conventions, not a validated reproduction of RS's internal DVH interpolation.
- ROI creation from dose uses values strictly above the requested threshold. It creates voxel occupancy, not a contour mesh.
- `SetDoseValues` takes a flat x-fastest array. Replacing fraction dose recomputes plan total only when all beam sets have valid arrays on the shared grid. Dose arrays returned by this backend are read-only.

The package implements no Monte Carlo, optimization, auto-contouring, deformable registration, real DICOM files, PACS, RayGateway, real database, Windows WPF/WinForms/COM, or RS desktop UI. For example:

```bash
uv run rs-emulator run examples/unsupported_calculation.py
```

This intentionally fails on `ComputeDose`. It does not return a previous or fabricated calculated dose.

## Contract provenance and extension

`src/rs_emulator/data/contracts.json` is generated from the user's local RS capture. It includes names, parameter lists, access metadata, and a provenance hash. It excludes raw object help, patient labels/values, internal object IDs and guessed return types. Raw captures under `rs_api/` remain local and are ignored by Git.

To regenerate from a reviewed local capture:

```bash
uv run python tools/build_rs_contracts.py rs_api/api_catalog.json \
    --census rs_api/probes/rs_probe_20261127_185808.json rs_api/probes/rs_probe_20261127_190437.json
uv run python tools/build_v2025_hints.py rs_api/probes/rs_probe_20261127_190437.json
```

The generator maps the 21 captured paths to 19 types, checks duplicate observations for conflicts, and emits deterministic JSON. `--census` adds every type the probe's census met in the given results (one per distinct `dir()`, merged over patients and machines; 135 from a G1_LS and a G2 case on 2026-11-27, so 154 types, 1179 properties and 595 commands). Each census type carries `census: {path, v2025_class, match}`: RayStation's help names no type, so a type takes an emulator name when it alone has the members the emulator relies on (`EMULATOR_NAMES`), else its best `raystation.v2025` class by member names (Jaccard at least 0.5; the better match keeps a shared class), else the last attribute of its path. Leave out `--census` and those types, the emulator's prescriptions, optimization functions and structure set among them, fall back to empty contracts. The emulator has behavior only for the types its model classes implement; on the others a command is refused as not implemented and a property as having no fixture value. The exact RS build remains unknown in this capture; this package does not claim a version-specific certification.

To add behavior, add a domain handler named `_api_<MethodName>` on its model class, provide fixture data, and add state/error/numerical tests. The name must also exist in the contract. Add explicit property handlers instead of permissive mocks. `rs-emulator api` then reports the handler as implemented; comparison with real RS is still a separate validation step.

## Verification

```bash
uv run python -m unittest discover -s tests -v
uv build
```

On 2026-11-17, all 38 tests passed under CPython 3.8.20 with NumPy 1.24.4. `uv build` produced the source distribution and wheel, and both `examples/inspect_dose.py` and `examples/create_plan.py` completed successfully through the CLI runner.

Current validation uses the CPython 3.8.20 environment with NumPy 1.19.5, the version in RayStation 2023B's script Python (probe 2026-11-27; 1.24.4 before, the last NumPy for Python 3.8, chosen without that evidence). It covers contract failures, import/session isolation, state changes, missing-context behavior, weighted DVH and trilinear interpolation, dose invalidation, fixture errors, child-process execution, logging, timeouts and output preservation, plus exporter regressions. The original scripts are local reference inputs and are not required by the distributed tests.

Passing these offline checks supports script development for the implemented subset. Test the intended script and numerical behavior in the actual target RayStation test environment before its intended real use.
