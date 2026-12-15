# PathFit simulator

The simulator places virtual links on a multi-homed Fat-Tree data
center network and measures how much traffic they can carry after physical links fail.
In a YAML **scenario file**, choose the topology, generate requests or read a
trace, and select the embedding methods and JSON output fields. You can also
set failure sequences, per-server SmartNIC offload limits and cost formulas.

Run one method or compare several on the same requests and failures. The
included examples are PathFit, full backup, shared backup and SiMPLE-OP.
You can also [add your own method](docs/methods.md#add-your-own-method).

## Repository contents

- `examples/scenarios/` — scenario files to run and copy.
- `examples/config/` — files for the `replay` command.
- `docs/` — the reference pages listed under [Documentation](#documentation).
- `src/pathfit/` — the simulator, including the embedding methods in `methods/`.
- `tests/` — the unit tests.
- `LICENSE` — the MIT License.

## Before you start

- Python 3.11. Check it with `python3.11 --version`.
- Network access to PyPI for the first installation. `requirements.txt` pins
  NetworkX 2.8, PyYAML 6.0.2 and SciPy 1.17.1.
- Run every command from the repository root. The commands use a virtual
  environment in `../pathfit-venv`, beside the checkout.

## Step 1 — Install the dependencies

```bash
python3.11 -m venv ../pathfit-venv
../pathfit-venv/bin/python -m pip install -r requirements.txt
export PYTHONPATH=src
```

`PYTHONPATH` applies to the current terminal only. Set it again in each new
terminal.

## Step 2 — Look at a scenario

`--dry-run` previews the configured inputs without placing any links.

```bash
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/demo.yml --dry-run
```

> **Expected result**
>
> The JSON preview shows the demo's `topology`, `workload` and `methods`.
> Compare `degree` and `link_budget` with the values in
> [demo.yml](examples/scenarios/demo.yml).

## Step 3 — Compare the methods

`compare` runs every method listed in the scenario. This example uses
[congested.yml](examples/scenarios/congested.yml), a small network with low
link capacity.

```bash
../pathfit-venv/bin/python -m pathfit compare examples/scenarios/congested.yml
```

> **Expected result**
>
> The JSON `results` array has one object per method and repeat. Each object
> includes `method`, `repeat` and the fields listed under `outputs`. For example,
> `survivability` has one entry before any failure and one more per failed link.

To run a subset, use `simulate` with one `--method` option per configured
method you want to run. For example, create an output directory and save
one method's JSON from the demo.

```bash
mkdir -p runs
../pathfit-venv/bin/python -m pathfit simulate examples/scenarios/demo.yml --method pathfit > runs/demo.json
```

## Step 4 — Write your own scenario

Copy an example to a new `.yml` file or start from the
[minimal scenario](docs/scenario-file.md#minimal-scenario). Set the number
of virtual links with `workload.link_budget`, choose entries under `methods`
and list the [fields you want](docs/results.md) under `outputs`.

> [!note]
> The **example files** show possible settings. When you omit an optional
> setting, the simulator uses the [documented default](docs/scenario-file.md).

Use your file's path in place of `examples/scenarios/demo.yml` in Step 2.
Check the preview before running `simulate` or `compare`.

## Run the checks

```bash
../pathfit-venv/bin/python -m unittest discover -s tests
```

The run ends with `OK`.

## Contribute

Use one of `feat`, `fix`, `docs`, `refactor`, `test` or `chore` as the type
for a branch or commit.

- **Branches** use `<type>/<short-description>`, for example
  `fix/trace-order`. Use lowercase words or digits separated by single
  hyphens. The branch name `main` is exempt.
- **Commits** start with `<type>(<scope>): <summary>`. Use a lowercase scope
  and an imperative summary without a final period. Leave a blank line,
  then explain why the change is needed. Here is an example commit message.

  ```text
  fix(workload): preserve request order for equal arrival times

  Requests that arrive together must keep their order in the trace.
  ```

Run `python3 .ci/check_naming.py` to check your branch and new commits
against `origin/main`. The check skips merge commits and tags.

On branch pushes and pull requests, the
[Project validation workflow](.github/workflows/project-validation.yml)
checks names first. Once they pass, three jobs run independently.

- **Lint** checks changed Python files and local links in changed Markdown files.
- **Test** runs the full test suite on Python 3.12.
- **Security** scans the source and checks dependencies for known vulnerabilities.

When changing `requirements.txt`, update [requirements.lock](requirements.lock)
with the matching versions and SHA-256 hashes for Python 3.12 on Linux x86-64,
including dependencies of those packages.

## Documentation

- [Scenario file](docs/scenario-file.md) — every section and option, with its default.
- [Results](docs/results.md) — the meaning of every result field.
- [Components and how they communicate](docs/components.md) — diagrams of the modules, one run, one request and the failure analysis.
- [Included methods](docs/methods.md) — choose a method or implement your own.
- [SmartNICs](docs/smartnics.md) — give each server a SmartNIC offload limit, and choose whether it limits the paths.
- [Cost equations](docs/cost-equations.md) — write the split and join cost formulas, and compare parameter values.
- [Large scenarios and long runs](docs/long-runs.md) — run a prefix, then a full run with checkpoint and resume.
- [Record and check a run](docs/check-a-run.md) — record decisions, recompute a run from them, and reuse a request stream.
- [Replay runs recorded elsewhere](docs/replay-recorded-runs.md) — recompute results from recorded paths and reservations.

## Licence

The simulator is released under the [MIT License](LICENSE).
