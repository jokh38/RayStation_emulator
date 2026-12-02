# Goal

## Purpose
A local development environment for RayStation (RS) Python scripts: write a script, check its API use against what the installed RS build exposes, run it against stateful synthetic objects, test it without RS, and collect evidence before running it in the clinical RS.

The same repository holds the clinical scripts developed with it (`scripts/`: 4D dynamic dose batch, 4DDD over every starting phase, deprecated-machine override, CT number replacement, non-HU CBCT import, per-layer spot extent table).

## Success criteria
- **Workflow coverage:** any new script, including ones absent from the local corpus, goes through the same author → check → run → test → validate-in-RS path. An unsupported API call fails with a specific error and a way to extend the emulator.
- **API fidelity:** each emulated member has a recorded contract, an execution capability and an evidence level for a named RS build. Behavior follows what RS showed (captures, probes); what is still guessed goes to a probe.

## Constraints
- One uv `.venv` on CPython 3.8.20 (`.python-version`); the RS scripting environment is CPython 3.8.
- Patient data never enters Git: raw RS captures stay in `rs_api/`, the original clinical corpus in `corpus/`, patient lists in `local/` (all ignored).

## Non-goals
- Manufacturing successful results for dose computation, optimization, deformable registration, auto-segmentation or external clinical services. Such calls raise `UnsupportedAPIError` unless a declared backend exists.
- Replacing validation in the target RS environment. Passing local tests is not clinical validation.
