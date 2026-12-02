# Export API metadata from RayStation

`tools/export_rs_api.py` collects the API metadata available in a RayStation Python environment. It uses the standard library and targets CPython 3.8 or later. It has local tests on CPython 3.8 and 3.14 using synthetic sources and proxies; execution inside RayStation is pending. IronPython 2 is not supported by this script.

## Exporter version 0.2.1

Version 0.2.1 removes generated `<<ScriptObject ...>>` instance-detail lines from exported documentation. These headers can contain selected patient/plan labels as well as internal object IDs. Existing version 0.2.0 captures are not changed automatically; keep them local until reviewed. This targeted redaction does not certify every possible custom or future documentation format as de-identified.

## Object help support added in version 0.2.0

The exporter now splits RayStation's `Methods defined here:` object help into individual method records, then parses its `Parameters:` and `Returns:` sections. This recovers documented methods outside the fixed lookup list without reading those method objects or calling them. Parameter names and nested descriptions are preserved; requiredness, default values, and formal types remain unknown unless separate metadata establishes them.

The completion popup and console report missing Patient, Case, Plan, BeamSet, or Examination context. Before the next capture, open a nonclinical patient and select its plan, beam set, and examination in the same RS session used to run the script. The exporter does not load or change the current patient automatically. If context remains unavailable, the saved database metadata is still useful, but planning API collection is incomplete.

The console prints `API metadata exporter version: 0.2.1`, and the JSON environment records `exporter_version`, so the next capture can be distinguished from the first.

## Run from the RayStation script selector

1. Copy the single file `tools/export_rs_api.py` to the RS workstation. No other repository files or Python packages are required beyond the CPython interpreter's tkinter support.
2. Open a nonclinical test case in RS and select a plan and beam set if available. Loaded objects expose additional metadata; source-file collection can still run without a selected patient.
3. Run the file with the RS **CPython** scripting interpreter. A **Save RayStation API metadata results** folder-selection popup opens before any RS metadata collection.
4. Select the destination folder. All five result files are saved **directly in that folder**, and a completion popup displays the location. No timestamped subfolder is created in this interactive mode.

No source edits or console commands are required for folder selection. Cancelling the picker stops the run before RS imports or result writes. If result files already exist, a popup asks whether to replace those five files; declining returns to the folder picker. Other files and subdirectories are left unchanged.

You can optionally set `RS_BUILD` near the top of the file to the exact version/build from About RayStation; otherwise it remains `unknown`. Leave `OUTPUT_DIRECTORY = None` for the popup. If tkinter cannot open a window, the exporter reports an error instead of silently choosing a different folder; use the explicit `--output` console option below.

## Run from the RS Python console

Run these lines in the console attached to RayStation:

```python
import runpy
api_exporter = runpy.run_path(r"C:\RS_tools\export_rs_api.py")
api_exporter["main"]([
    "--output", r"C:\RS_API_Exports",
    "--rs-build", "Enter the exact version and build"
])
```

The explicit `--output` option bypasses the folder popup and creates a new timestamped subdirectory under the supplied path, preserving the console/batch workflow. Omit `--output` when calling `main` to use the popup.

Automatic interface discovery tries `raystation` and then `connect`. To select a particular import namespace, add `"--module", "connect"` or, where installed, `"--module", "raystation.v2025"` to the list. The script does not infer the RS build from a patient's data or the Python version.

To collect installed source metadata without accessing current RS objects, add `"--no-runtime"`.

## Include additional API completion files

The exporter automatically scans Python/stub files in the imported interface package and already loaded `connect_cpython`/`connect_ironpython` modules. It does not scan the whole installation disk. To include a separately installed API completion package or a reviewed source/stub directory, add its actual location:

```python
api_exporter["main"]([
    "--output", r"C:\RS_API_Exports",
    "--rs-build", "Enter the exact version and build",
    "--module", "connect",
    "--metadata-dir", r"C:\path\to\installed\api_completion_package"
])
```

`--metadata-dir` accepts either a directory or a `.py`/`.pyi` file and can be repeated. Sources are parsed as syntax; their module bodies are never imported or executed by the static scanner. Python syntax newer than the running interpreter or legacy Python 2 syntax is reported as a parse failure. File import aliases remain unresolved candidates when they cannot be connected to a definition.

For a metadata-only run outside RS:

```text
python tools/export_rs_api.py --offline --metadata-dir /path/to/api/stubs --output /path/to/exports --rs-build "exact build"
```

`--offline` avoids RS module imports and live-object access. It is also useful for inspecting a copied completion package on the development computer. Copying this exporter alone to ordinary Python does not provide the RS API.

## Output files

| File | Contents |
| --- | --- |
| `api_catalog.json` | Member observations, argument names/kinds/defaults/types, return contracts, property access, class bases, import aliases, raw documentation, source locations and hashes, and runtime root statuses in the companion coverage report. |
| `api_reference.md` | Readable member list, arguments, return information, and raw documentation. JSON contains the fuller default/provenance information. |
| `coverage.json` | Source counts, unknown/variadic/partially documented signatures, unknown returns, unresolved members, current-root availability, limits, and completeness qualifications. |
| `diagnostics.json` | Failed imports, source parsing, method metadata lookup, and unavailable reviewed paths, with exception types. Arbitrary exception messages are omitted. |
| `manifest.json` | Export time and SHA256 hashes of the four files above. |

The catalog's counts are **observations**, not deduplicated API functions. A source definition, its overloads, an implementation file, a stub, and the same type reached through different object paths can each create records. Source and runtime identities remain separate to preserve evidence.

Return types are exported when annotations or explicitly recognized documentation provide them. A callable that returns `None` is distinguished from one whose return type is unknown. Proxy `(*args, **kwargs)` signatures are marked variadic unless documentation provides more information. Sphinx parameter descriptions without a full signature produce `partial_documentation` with unknown requiredness and unverified argument ordering. RayStation `Parameters:` sections also produce `partial_documentation`: argument names and descriptions are known, while their order, requiredness, default values, and formal types can remain unresolved. Indentation keeps nested dictionary fields and enum options inside their parent parameter.

A RayStation `Returns:` section is stored as a return description with status `described`; this does not establish a formal return type. Missing return documentation stays unknown and is never treated as `None`. Raw help is retained alongside all parsed fields.

This script does not call API functions to observe actual return values. Arrays, clinical values, and state transitions require a separate explicit test/probe harness.

## Live inspection boundaries

Live inspection requests the available Patient, Case, Plan, BeamSet, Examination, PatientDB, MachineDB, and ClinicDB roots. It follows only the fixed `RUNTIME_TARGETS` paths near the top of the script, sampling index 0 for listed collections. It lists public names on those objects, reads static descriptors and documentation, parses all method entries in their object help, and resolves only explicit method names on the allowlist when they are not documented in the object help. It never invokes those planning, editing, dose, database-query, or export methods.

Object-help entries are collected without dynamic method lookup. Other names requiring an unreviewed dynamic getter are retained as unresolved. A reviewed method absent on a particular version is labeled an unconfirmed candidate if lookup fails; its presence in the catalog does not establish API availability. The runtime wrapper type is recorded separately from the access path because different RS domain types can share one Python proxy class.

The script does not export arbitrary runtime property values or collection keys containing patient/plan names. Generated ScriptObject instance headers are redacted before documentation is saved. Documentation and installed source metadata may still contain installation-specific or proprietary details. Keep the first output local for review.

Object-help text has a 2 MiB per-object limit. Truncated object-help paths are listed in `object_help_truncated_paths`; individual documentation truncation is marked in catalog records.

Default collection budgets are 120 seconds, 50,000 observations, 2,000 source files, and 50 MiB of source text. Override them with `--max-seconds`, `--max-members`, `--max-files`, and `--max-source-mb`. The time budget is cooperative: it checks between operations and cannot interrupt a blocked RS call. Reached limits appear in the coverage report.

## Inspect the first result

- Confirm `environment.interface_module` and your entered build in `api_catalog.json`.
- Check `runtime_interface_available`, `runtime_objects_available`, and `root_status` in `coverage.json`. An importable interface is not proof of an active RS connection; the root statuses show what was actually obtained.
- Compare `runtime_method_observations` and `object_help_method_observations` with the overall observation count; source/bridge symbols are counted separately. These are still observations, not a unique global API count.
- Check parse failures, unresolved members, signature/return gaps, truncated help paths, and reached limits. `described_return_observations` and `unknown_return_type_observations` distinguish recovered descriptions from known formal types. Missing objects or optional features should not abort the remaining collection.
- If there are few typed API members, include the actual installed completion/stub package with `--metadata-dir`, and select a representative test case before rerunning.
- Preserve all five output files together. They supply the evidence needed to implement a build-specific adapter and normalize the next catalog.

The exporter always labels the result a **discovered subset** with unknown total API coverage. It has no verified authoritative denominator and does not yet integrate a version-specific State Viewer metadata adapter or CLR reflection adapter. Scanned public Python symbols include helpers that may not be public RS scripting APIs. This first capture identifies the available metadata and the remaining extraction work; it does not certify a complete API list.

## Local verification

```text
python -m unittest discover -s tests -v
```

The tests exercise instance-header redaction and RayStation object-help parsing (including nested parameter descriptions, overloads, and return descriptions), missing-context completion warnings, source/stub overloads, defaults and property access, dynamic proxy documentation, denied property reads, absent current objects, missing RS imports, collection limits, parse failures, unique record IDs/run directories, output integrity, folder selection/cancellation, replacement prompts, direct-folder output, save-failure notifications, and Python 3.8 syntax compatibility. Folder-dialog behavior is tested with mocks; native Windows/RS popup verification is pending. They do not establish live RS compatibility.
