# RayStation scripting development environment plan

## Objective and success criteria

Create a reusable development environment for all future RayStation Python scripting work. A developer should be able to author a new script, discover the target API, receive completion and signature checks, debug against realistic local state, run repeatable tests, identify unsupported capabilities, and collect evidence before testing and using the script in real RayStation.

The existing local scripts supply requirements and regression examples. The architecture and release criteria must also support scripts that have never appeared in that corpus. API discovery starts from the complete script-visible interface available in an installed RayStation build, rather than the methods called by existing scripts.

Success has two independently measured dimensions:

- **Development workflow coverage:** any new script can enter the same authoring, checking, execution, testing, and real-environment validation workflow. Unsupported APIs produce specific diagnostics and an extension path.
- **API fidelity:** each member has a reported contract, execution capability, and evidence level for a particular RS build. Full execution of arbitrary scripts is achieved only as their required behaviors become implemented and validated.

The API exporter and an initial stateful `rs_emulator` package are implemented. See [the emulator guide](EMULATOR.md) for current capabilities and [RS export instructions](API_EXPORT.md) for metadata collection. Development uses only CPython 3.8 in a single uv `.venv`, pinned to CPython 3.8.20. Complete API extraction, broader behavior, editor integration, and numerical comparison with RS remain pending; the milestones below retain their full acceptance criteria.

## Product requirements

| Area | Intended developer experience | Acceptance evidence |
| --- | --- | --- |
| API discovery | Browse every discoverable public scripting member, argument, property, and return contract for the selected RS build. | Catalog with provenance and explicit completeness gaps. |
| Authoring | Create a new script project with completion, type information, API documentation, tests, and a selected runtime profile. | A fresh example absent from the original corpus works from project creation through validation. |
| Compatibility checks | Detect invalid member names, argument names, missing arguments, version conflicts, and known unsupported capabilities. | Static diagnostics plus runtime checks for dynamic paths. |
| Local execution | Use the normal RS import style against stateful synthetic objects, with a debugger and repeatable initial state. | Verified context, object identity, collections, mutations, and errors. |
| Automated tests | Test success, failure, edge cases, and final state without a running RS installation. | Fixture-driven test suite and CI on supported runtime profiles. |
| Behavior comparison | Compare selected results and state changes with a real RS test environment. | Versioned reference probes and differential reports. |
| Packaging | Export the clinical script and its runtime/dependency requirements with validation records. | Distribution excludes emulator shims and local fixture dependencies. |
| Extensibility | Add a newly required API without redesigning the runtime or modifying unrelated scripts. | Contract, fixture, handler, tests, and documentation follow one extension process. |

## Scope and platform strategy

Begin with a CPython profile matched to the user's actual RS installation. Record RS build, Python implementation/version, operating system, licensing/configuration, import namespace, and optional modules. Historical script filenames do not establish the installed profile.

Use Windows as the primary platform for matching RS Python/.NET and desktop integration. Support a portable headless core and CI where dependencies allow. Maintain explicit profiles for additional RS releases, including `connect` and applicable `raystation` namespaces. Keep IronPython 2 and Windows GUI/COM compatibility as a separately tested track with its own runtime requirements.

Provide three explicit execution capabilities:

1. **Contract validation:** validate the shape of the call against the versioned catalog. This alone does not execute behavior.
2. **Stateful emulation:** execute implemented methods against synthetic/local data and validate their state transitions.
3. **Reference replay:** return captured results only when the version, arguments, and relevant input-state fingerprint match a predefined reference capture.

Unsupported calculations raise informative errors. Generating a stub for a function does not make that function emulated. Real optimization, Monte Carlo transport, auto-segmentation, deformable registration, and external clinical services require declared backends; they cannot be inferred from signatures. Passing local tests does not replace validation for the script's intended use in the target RS environment.

## Architecture

Use one normalized API catalog as the source for generated authoring interfaces, static checks, runtime argument validation, reference documentation, and capability reports. Keep actual object behavior in explicit domain handlers and backends.

```text
Installed RS metadata and reviewed runtime observations
                         |
                  Versioned API catalog
                         |
       +-----------------+------------------+
       |                 |                  |
  Editor interfaces  Contract checks   API documentation
                         |
                   Script runner
                         |
            Selected import compatibility layer
                         |
             Stateful object graph and handlers
                         |
       Synthetic data / numerical backend / reference replay
                         |
              Traces and state comparisons
                         |
             Validation in real RayStation
```

The editor interfaces describe known return types even when execution is unavailable. The capability registry reports this distinction at member level. Domain handlers preserve semantics across paths that refer to the same object; a collection is not a dictionary of independently generated mocks.

## Milestone 0 Define profiles and the project foundation

1. Record the first installed RS build and Python runtime; inspect its installed scripting documentation and metadata sources.
2. Define schemas for API contracts, fixture graphs, execution profiles, capability states, and trace/reference records. Version these schemas independently of RS versions.
3. Define support levels such as discovered, signature known, emulated, replay available, and compared with RS. Unknown fields and unavailable features remain visible.
4. Establish packaging, a locked development environment per supported runtime, lint/type-check configuration, a test command, and documentation checks. Add CI once executable components exist.
5. Preserve the original corpus review as historical requirements evidence. Create a script compatibility matrix for regression selection without making it the API coverage denominator.

Completion: the selected profile, schemas, package boundaries, and support policy are documented. Installed RS details remain the first external input required for accurate implementation.

## Milestone 1 Create the complete API export script

### Deliverable

Create `tools/export_rs_api.py` to run in the target RayStation scripting environment and export the public script-visible API: functions/methods, exact arguments, output contracts, properties, types, collections, enumerations, and availability conditions.

The objective is every public scripting API exposed by a selected build/configuration, including members unused by the original examples. Measure completeness against authoritative installed metadata where possible. If no complete denominator can be obtained, report total coverage as unknown and enumerate the unresolved areas.

### Discovery strategy

- Prefer installed scripting definitions, documentation/type metadata, and generated completion packages or stubs. Inspect their files without importing arbitrary modules.
- Investigate the metadata used by State Viewer and scripting help. Do not assume an undocumented metadata method or bulk exporter exists until inspected on the installed system.
- Supplement with Python signatures, annotations, docstrings, and public .NET metadata where they describe the script-visible interface. Backend CLR methods are not automatically public RS scripting methods.
- Collect representative runtime observations through reviewed access paths and multiple synthetic test scenarios. Include patient/database roots, planning/modeling objects, modalities, QA/evaluation doses, registrations, templates, and UI capabilities as exposed by the selected configuration.
- Record unavailable roots, empty collections, inaccessible types, feature/license restrictions, traversal limits, and extraction errors. A single loaded patient is not a complete API census.

Use metadata before runtime traversal. Do not call arbitrary methods to determine their outputs. Restrict property reads to reviewed paths, detect cycles, and bound depth, object count, collection sampling, and elapsed time. Separate API metadata from patient-specific values.

### Export schema

| Record | Contents |
| --- | --- |
| Build and type identity | RS build/configuration, Python runtime, namespace, script-visible owner type, member name/kind, stable identifier, overload, inheritance, and access paths. |
| Arguments | Exact names/case/order, positional/keyword rules, types, requiredness, known defaults, nullability, enums, units, ranges, shapes, and nested dictionary/list schemas. |
| Outputs | Declared type, known None/void result, nullability, scalar/object/collection form, dictionary fields, array dtype/shape/axis order, units, and object relationships. |
| Properties and collections | Types, getter/setter availability, read/write constraints, element types, integer/name lookup and mutation rules where established. |
| Behavior | Documented preconditions, exceptions, side effects, availability, and version changes. |
| Evidence | Raw signature/documentation, metadata locator, extraction method, and provenance/confidence for each normalized field. |

Distinguish unknown from known `None`, required from unknown requiredness, and unknown defaults from known default values. A generic `(*args, **kwargs)` proxy is not a recovered argument list. Observed output values describe the observed test case, not a universal return schema.

Write `api_catalog.json`, `api_reference.md`, `coverage.json`, and extraction diagnostics under a version/build directory. Support deterministic regeneration and comparisons between releases. Export errors must not silently drop members.

Actual outputs and state transitions require `tools/probe_rs_contracts.py`, a separate harness for predefined calls in synthetic RS cases. It may exercise reviewed mutating calls and capture before/after state. Metadata export itself does not create plans or compute doses.

Completion: repeatable export from the chosen RS build; every enumerated member has a contract or explicit unresolved fields; completeness has a documented denominator or an unknown status. No unsupported claim of full API export.

## Milestone 2 Generate the authoring environment

Generate profile-specific `.pyi` interfaces, searchable local API documentation, and a capability index from the catalog. Include typed return objects and collection element types so completion works across long access chains. Preserve unavailable type information as unknown rather than fabricating constraints.

Provide a new-project template containing a script entry point, runtime/profile selection, synthetic fixture, test skeleton, and editor launch settings. Configure debugger breakpoints and normal Python test discovery. Support VS Code/Pylance first; keep the package and interfaces usable by other Python editors.

Add static checks for catalog-known members and arguments where expressions can be resolved. Report dynamic unresolved paths separately; arbitrary Python cannot be fully analyzed statically. Runtime validation must catch paths resolved only during execution.

Completion: a developer can create a new project unrelated to the original scripts, receive completion/signature help, set a breakpoint, and execute a first fixture test.

## Milestone 3 Build the core emulator and runner

Implement a profile-selected compatibility layer for `get_current`, `CompositeAction`, progress, user input, and applicable public entry points. Expose shims only to the child process launched by the emulator; never install a global replacement that could shadow the real RS package. Verify module resolution in each environment.

Build the common Patient, Case, Examination, PatientModel, Plan, BeamSet, Beam, Segment/Spots, StructureSet, ROI/POI, dose, database, machine, template, and evaluation roots as supported by the selected contracts. Add other types through the same registry and handler mechanism.

Preserve object identity, shared references, current selection changes, integer/name collection indexing, iteration, `.Count`, truthiness, renaming, and deletion behavior. Check read-only properties, argument constraints, and missing-context errors against reference observations. Unknown members raise `AttributeError`; they must not appear to exist through automatic mock creation. Characterize action grouping and `Save()` persistence rather than assuming rollback or transaction semantics.

The runner launches a fresh process with a selected profile, fixture, arguments, script path, working directory, output directory, and deterministic options. Capture stdout/stderr, calls, property writes, exceptions, progress/input events, context changes, backend use, and final state differences. A child process is reproducibility isolation, not a security sandbox for arbitrary Python.

Completion: previously unseen scripts can traverse supported types, mutate local state, and produce actionable diagnostics for unsupported members. Debugger launch and repeated clean runs work.

## Milestone 4 Create fixtures and behavioral extension tools

Create `tools/export_rs_fixture.py` separately from the API exporter. Use JSON object records with stable IDs/references, array files, a manifest, schema versions, RS provenance, and hashes. Support fixture builders for tests as well as replayable exported cases.

Cover empty/missing contexts, multiple cases/plans/beam sets, geometry across examinations, image stacks, prescriptions, optimization settings, machines, templates, dose grids, QA plans, and evaluation doses. Preserve units, coordinate frames, array layout, physical/RBE and fraction/total dose distinctions.

Add synthetic scenarios for photons, protons, and other modalities as support is implemented. Include edge cases, errors, version differences, and optional licensed features. Use unequal grid spacings, non-cubic arrays, off-center origins, and partial-volume ROI occupancy for numerical tests. Keep patient-derived local exports separate from shared synthetic fixtures.

For each newly requested API:

1. Locate or export its versioned contract and mark unresolved metadata.
2. Obtain a minimal synthetic scenario and reference probe.
3. Implement a handler or a specifically constrained replay capability.
4. Test arguments, outputs, errors, state transitions, and invalidation.
5. Update the capability registry and authoring documentation.

Completion: adding an API needed by a future script follows this process without replacing the core runtime or relaxing unrelated checks.

## Milestone 5 Implement domain behavior and numerical capabilities

Organize implementation by domain, with dependencies and per-member capability reports:

| Domain | Initial behavior | Later expansion |
| --- | --- | --- |
| Context and data access | Common roots, database query fixtures, object navigation, current selections. | Larger case/database scenarios. |
| Patient modeling | ROI/POI presence, coordinates, centers, simple geometry, image access. | Validated geometry operations and selected image/registration backends. |
| Planning | Plans, beam sets, beams, copies, prescriptions, settings and templates. | Additional modalities and specialized planning workflows. |
| Delivery and machine data | Segments, spots, layers, beam parameters, blocks/compensators and machine fixtures. | Expanded machine/technique support. |
| Dose and evaluation | Array-backed interpolation, statistics, DVH queries, custom dose and compatible-grid sums. | Selected gamma/mapping algorithms and constrained calculation replay. |
| UI and external services | Progress, scripted input, Tkinter interaction, local adapters with declared responses. | Tested Windows WPF/WinForms/COM and RS UI-tree subsets. |

Use analytical numerical tests before comparison with RS. Specify interpolation boundaries, quantiles, voxel/ROI weighting, zero/empty cases, ties, coordinate transforms, dtype/layout, and per-method tolerances. Validate CT encoding instead of assuming a fixed signed-int16 interpretation or HU offset.

Track dependent dose/geometry validity. Any changed input relevant to a captured result invalidates its replay fingerprint. Never turn `ComputeDose`, registration, optimization, PACS export, or similar operations into unconditional success responses.

The existing proton, DVH, QA, snout-copy, and 4DDD scripts provide regression cases at this stage. Select additional new scripts and generated contract tests to prevent implementation from becoming tailored to the original corpus.

Completion: implemented capabilities have domain-level contracts and numerical evidence; a new script's report identifies exactly which required capabilities are ready.

## Milestone 6 Integrate automated and real RS validation

Provide a validation workflow usable by every new script project:

1. Check syntax, dependencies, selected profile, API signatures, and resolvable capability requirements.
2. Run unit and integration tests with multiple synthetic fixtures, error cases, and deterministic outputs.
3. Inspect dynamic API traces and before/after state to find calls static analysis could not resolve.
4. Run selected probes or the script in a nonclinical test case on the target RS installation using its actual Python runtime.
5. Compare normalized values, exceptions, warnings, and state transitions with declared numerical tolerances. Record differences and require their resolution or documented acceptance.
6. Package the script with dependency/runtime requirements and validation evidence for its intended use. Verify the package resolves the real RS interface and contains no emulator imports, fixture paths, or generated runtime substitutes.

Use a stable interchange format so an offline workstation can exchange reference bundles with a separate RS workstation. Automated CI must not require a clinical patient database or a live RS license. GUI, modality, machine, and license-dependent tests have explicit prerequisites and statuses.

Completion: at least one newly authored script absent from the original corpus completes the entire cycle. Real RS comparison is recorded separately from local passing tests.

## Milestone 7 Release and maintain the development platform

Release gates:

- Fresh setup can install the documented supported profile and create a new script project reproducibly.
- API catalog/schema validation, generation determinism, and version-diff checks pass.
- Editor completion, static diagnostics, debugger launch, runner, and test commands work together.
- The capability registry distinguishes unknown, unsupported, emulated, replayed, and reference-compared behavior without inflated coverage percentages.
- Context changes, object identity, copies, collections, mutations, errors, persistence, and dependent-result invalidation have regression coverage.
- Numeric functions meet declared analytical and RS comparison tolerances on their supported domains.
- Original regression scripts and previously unseen examples have visible, separate results; known source defects are not hidden by permissive mocks.
- Script packaging and execution on the target RS test environment have been exercised.

For each new RS release, export a new profile, review contract differences, regenerate interfaces, run the affected reference probes, and publish migration notes. Retain old profiles and fixture provenance for reproducibility. Estimate delivery dates after the first real metadata export establishes API size and extraction quality.

## Planned command interface

These commands are design examples, not currently executable:

```text
rs-emulator new my-script --profile <rs-build>
rs-emulator check my-script/script.py --profile <rs-build>
rs-emulator capabilities my-script/script.py --profile <rs-build>
rs-emulator run my-script/script.py --profile <rs-build> --fixture <scenario>
rs-emulator compare --local <run> --reference <rs-capture>
rs-emulator package my-script --profile <rs-build>
```

The capability command combines statically resolved requirements with optional execution traces. It must label unresolved dynamic requirements; it cannot prove that arbitrary Python will avoid unsupported APIs on every input.

## Proposed repository structure

```text
README.md
docs/
  EMULATOR_PLAN.md
  architecture.md
  api_export_format.md
  compatibility_matrix.md
  numerical_conventions.md
tools/
  export_rs_api.py
  export_rs_fixture.py
  probe_rs_contracts.py
rs_api/<version-build>/
  api_catalog.json
  coverage.json
src/rs_emulator/
  profiles/
  contracts/
  context.py
  collections.py
  objects/
  handlers/
  backends/
  runner.py
  cli.py
shims/<profile>/
interfaces/<profile>/
templates/script_project/
fixtures/synthetic/
tests/
  contracts/
  numerical/
  workflows/
  new_scripts/
examples/
pyproject.toml
```

Directories beyond the current planning documents are proposed. Each new executable component should arrive with its relevant checks, rather than creating empty modules that suggest implemented support.

## Dependency order and first work package

| Stage | Dependency | Main deliverable |
| --- | --- | --- |
| 0 Profiles and foundation | Access to installed RS details | Profile and schema decisions |
| 1 API exporter | Stage 0 metadata investigation | Catalog with argument/output contracts and completeness evidence |
| 2 Authoring tools | Stage 1 catalog | Generated interfaces, documentation, project template |
| 3 Core emulator | Contract/fixture schemas and initial known contracts | Stateful runtime, runner, debugger support |
| 4 Fixtures and extension process | Stages 0 and 1; grows with stage 3 | Synthetic builders, export/probe formats and handler workflow |
| 5 Domain behavior | Stages 3 and 4 | Validated state and numerical capabilities |
| 6 Real RS comparison | Selected supported capabilities and RS test environment | Script validation and packaging evidence |
| 7 Release | Integrated stages 2 through 6 | Reproducible development platform |

The first implementation package is the installed-environment inventory, API export schema, and `export_rs_api.py`. Next, generate interfaces and build one complete new-script development cycle around a small supported object graph. Expand API behavior continuously through the documented extension process; broad API enumeration and full semantic emulation are measured separately.

## Reference evidence and local inputs

A local corpus of 87 original clinical scripts and data files informed these requirements; it is not part of this public repository. The corpus spans older IronPython code and newer CPython code, and contains useful source defects and binary fixtures for later regression work.

RaySearch describes State Viewer as exposing data properties, actions, and parameter documentation. This is a discovery lead, not proof of an available bulk-export interface. [RaySearch scripting overview](https://www.raysearchlabs.com/media/publications/white-papers/scripting-in-raystation/)

The v2025 SP2 release notes describe the `connect` to `raystation` package change, versioned completion support, removal of `SpotTuneId` from `CreatePBSIonBeam`, and changed clinical-goal arguments. These changes support version-specific contracts and do not identify the user's installed build. [RayStation v2025 SP2 release notes, scripting section](https://www.raysearchlabs.com/contentassets/e923efc8460043f8b001e0885ccc908d/rs-v2025-sp2-release-notes.pdf)
