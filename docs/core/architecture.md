# Architecture

## Data flow
```text
RayStation (test patient)
  tools/probe_raystation.py   the one RS probe: one rs_probe_<date>_<time>.json; read-only unless
                              SETTERS / VALIDATE (writes on a test patient, never saved)
  tools/export_rs_api.py      the metadata exporter (its export can also be built from a probe file: --from-probe)
        |
  rs_api/            raw captures, probe results, RS logs (local, ignored; may hold patient labels)
        |
  tools/build_rs_contracts.py (--census probe files), tools/build_v2025_hints.py (probe sources)
  tools/rs_api_access.py audit (setter records of a SETTERS probe run: rs_api/observed_access.json)
        |
  src/rs_emulator/data/contracts.json, v2025_hints.json   metadata only, tracked
        |
  rs_emulator: contracts -> core -> model / dose -> session -> runner / cli
        |
  runs/<timestamp>/  logs, API trace, state summary (local, ignored)
```

## Modules (`src/rs_emulator/`)
- `contracts.py`: loads the observed method/property contracts; independent of behavior.
- `core.py`: context (`get_current`), object identity, collections, strict dispatch; unknown or unimplemented calls raise `UnsupportedAPIError`.
- `model.py`: stateful synthetic patient/case/plan/beam/ROI/POI objects and their writable members.
- `dose.py`: synthetic cGy arrays, dose grid and step-DVH conventions.
- `session.py`: fresh synthetic sessions and JSON fixture loading (`fixtures/`).
- `connect.py`: the `connect` import shim, active only inside `Session.activate()`.
- `runner.py`, `cli.py`: `rs-emulator run` runs a script in a child process; `rs-emulator api` inspects contracts.
- `tk_support.py`: works around the Tk/libX11 abort of uv's Linux Python 3.8.

## Folders
- `scripts/`: clinical RS scripts (single files, deployable to RS as is); tested by `tests/`.
- `tools/`: local build/audit tools (`build_*`, `rs_api_access.py audit`) and scripts run in RS: `probe_raystation.py`, the only probe (help, items, commands, connect, bridge behaviour, read-only queries, census of every reachable type; opt-in setters and argument validation), and `export_rs_api.py`.
- `tests/`: unittest suite for the emulator, tools and clinical scripts.
- `fixtures/`, `examples/`: synthetic and observed test data; example scripts.
- `references/public_raystation/`: MIT-licensed public RS scripts used as compatibility cases.
- `corpus/` (ignored, not published): original local clinical scripts and data.
- `docs/`: user guides (`EMULATOR.md`, `API_EXPORT.md`), plan and catalogs; `docs/core/` for the project goal and architecture.
