# External engineering verification

Tests in this directory are reserved for controlled Windows engineering runners with
licensed NUMECA, ANSYS CFX, and structural executables. They must use the
existing `external_*` pytest markers and fixed, hashed fixtures. The ordinary
unit/integration suite must never start these programs.

## Read-only inspection

`scripts/validate_external.py inspect` resolves `Settings`/`CompressorPaths`, then
inventories and hashes models, solver executables, structural tools, and CFX
seed files. It prints canonical JSON and creates nothing unless `--write` is
supplied.

```powershell
python scripts/validate_external.py inspect --project-root .
python scripts/validate_external.py inspect --project-root . --write `
  --output var/releases/validation/external-inspect.json
```

`ready.models` requires the five model files used by design/evaluation;
`ready.cfx_seed` requires the complete fourteen-file seed/template set declared by
`scripts/validate_external.py`. A machine with a different approved bundle must
configure the complete relative-path set explicitly as a JSON string array:

```powershell
$env:ENGINE_AGENT_REQUIRED_MODEL_ASSETS='["approved-model.pth","normalization.npy"]'
$env:ENGINE_AGENT_REQUIRED_CFX_SEED_ASSETS='["approved.def","approved.cgns"]'
```

An empty set, duplicate, absolute path, or `..` path is refused. A single
arbitrary file in either directory never makes the inventory ready.

## Controlled execution

Real execution is deliberately harder. Select one chain, provide an approved
case, schema-valid golden specification, license-evidence file, reviewed
command-spec JSON, timeout, evidence destination, and the commercial-software
acknowledgement. Never use `run` in an ordinary developer or CI environment.

```powershell
python scripts/validate_external.py run --chain cfx-solve `
  --acceptance-mode component --acknowledge-commercial-software `
  --case C:\approved\case-001 --golden C:\approved\cfx-solve.golden.json `
  --license-evidence C:\approved\license-proof.txt `
  --command-spec C:\approved\cfx-solve.commands.json `
  --timeout 3600 --output C:\evidence\cfx-solve.json
```

The harness never infers vendor arguments. A command spec contains the exact
reviewed argument list, working directory, and one or more expected outputs for
every process:

```json
{
  "schema_version": 2,
  "chain": "cfx-solve",
  "case_sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "commands": [
    {
      "argv": ["C:\\Program Files\\ANSYS Inc\\bin\\cfx5solve.exe", "-def", "approved.def"],
      "cwd": "C:\\approved\\case-001",
      "expected_outputs": ["results\\approved.res"]
    }
  ]
}
```

Expected outputs must be children of the explicit `cwd` and globally unique
across the command spec. Every output must be absent before the run and must be
newly created by its declaring command. Any pre-existing result refuses the
entire run before a process starts; changing only content or modification time
is never accepted. Use a clean, case-specific output directory for every run.

Command-spec schema version 2 requires `case_sha256`, which must equal the
actual SHA-256 of `--case` (the deterministic aggregate hash when it is a
directory). Old command specs without the schema/hash are explicitly refused.

## Golden schema

`--golden` is an acceptance contract, not merely an input whose hash is logged.
It must use schema version 2, match the selected chain/mode and case hash, and define at least
one artifact SHA-256 comparison or numeric JSON metric with both tolerances:

```json
{
  "schema_version": 2,
  "chain": "cfx-solve",
  "acceptance_mode": "component",
  "case_sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "artifacts": [
    {
      "command": 1,
      "path": "results/approved.res",
      "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    }
  ],
  "metrics": [
    {
      "command": 1,
      "path": "results/performance.json",
      "json_path": ["performance", "efficiency"],
      "expected": 0.86,
      "absolute_tolerance": 0.001,
      "relative_tolerance": 0.0
    }
  ]
}
```

Every golden path must exactly name an `expected_outputs` entry of the stated
one-based command. Artifact hashes are 64 lowercase hexadecimal characters.
Metric files are JSON; `json_path` is an explicit list of object keys or array
indexes. Unknown fields, implicit tolerances, non-finite values, missing paths,
hash mismatch, or out-of-tolerance metrics fail acceptance. Evidence records
each expected/actual comparison and its result.

## Full-chain and structural modes

`full-chain` is a separate chain and mode. Its `--case` is a schema-version-1
JSON manifest containing `parameter_names` in the exact canonical
`BLADE_PARAMETER_SPECS` order and 21 finite `design_parameters` within each
parameter's inclusive minimum/maximum bounds; its golden
also declares `"design_dimension": 21`. The command spec contains exactly
eight commands and the golden must cover a distinct expected output from every
one. At least one comparison must be a numeric engineering JSON metric with
explicit absolute/relative tolerances. The reviewed commands must invoke, in
order, geometry, NUMECA, CFX-Pre, CFX solve, CFX post, Blade_DTrans,
Blade_mesh, and Solve_3D20. CFX stop remains a separate controlled component
acceptance because it is an operational cancellation path.

The full-chain command spec also requires an explicit first-command case
binding. `argv_index` is zero based; the referenced argument must be the
absolute `--case` manifest path. Commands 2 through 8 each require one or more
`input_bindings`. A binding names an earlier command's declared output and the
current argv index whose resolved path must equal that output. Self/future,
undeclared, duplicate, or mismatched bindings are refused, and every command
must be reachable from command 1:

```json
{
  "schema_version": 2,
  "chain": "full-chain",
  "case_sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "case_binding": {"command": 1, "argv_index": 2},
  "commands": [
    {
      "argv": ["C:\\approved\\Aerofoil.exe", "--case-manifest", "C:\\approved\\sample-21d.json"],
      "cwd": "C:\\approved\\run-001",
      "expected_outputs": ["results\\geometry.bin"]
    },
    {
      "argv": ["C:\\approved\\numeca.exe", "--input-artifact", "C:\\approved\\run-001\\results\\geometry.bin"],
      "cwd": "C:\\approved\\run-001",
      "expected_outputs": ["results\\mesh.bin"],
      "input_bindings": [
        {"source_command": 1, "source_output": "results\\geometry.bin", "argv_index": 2}
      ]
    }
  ]
}
```

The abbreviated example illustrates both binding types; an executable spec
must list all eight commands, their unique outputs, and bindings for commands
2 through 8.

```powershell
python scripts/validate_external.py run --chain full-chain `
  --acceptance-mode full-chain --acknowledge-commercial-software `
  --case C:\approved\sample-21d.json --golden C:\approved\full-chain.golden.json `
  --license-evidence C:\approved\license-proof.txt `
  --command-spec C:\approved\full-chain.commands.json `
  --timeout 7200 --output C:\evidence\full-chain.json
```

The standalone `structural` chain is also a dependency-checked workflow. Its
command spec contains exactly three commands in Blade_DTrans → Blade_mesh →
Solve_3D20 order. Commands 2 and 3 use the same `input_bindings` schema to
prove that mesh consumes the transformed blade and solve consumes the mesh.

The harness hashes case, golden, license evidence, and command spec at the
baseline, after preflight, before and after every command, and finally after
golden evaluation. Evidence records every expected/actual hash comparison.
Any content change or disappearance makes `accepted` false immediately; no
later command or matching output can restore acceptance.

Unknown command fields are rejected. Every configured executable must exist,
the selected chain's executable(s) must appear directly as `argv[0]`. CFX and
full-chain runs require the complete configured CFX seed set, and missing case, golden,
license, command spec, or executable paths refuse execution before the runner
is called. Timeout, launch, argument mismatch, dry-run, exit-code, missing,
stale-output, or golden-comparison failures can never be reported as success.

Required acceptance jobs:

- Windows components: geometry, NUMECA mesh, CFX-Pre, CFX solve/stop/post, structural;
- Windows full chain: one approved 21-dimensional sample;
- each job: current-run artifact hashes and/or engineering metrics with reviewed tolerances.
