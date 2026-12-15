# PathFit experiments

This repository implements the NetworkX substrate and PathFit embedding
specified in the manuscript's Experiment section. It uses Python 3.11 and
NetworkX 2.8, as stated in the simulation parameter table.

## Verify the substrate and embedding

```sh
python3.11 -m venv ../pathfit-venv
../pathfit-venv/bin/python -m pip install -r requirements.txt
PYTHONPATH=src ../pathfit-venv/bin/python -m pathfit.topology 24
PYTHONPATH=src ../pathfit-venv/bin/python -m pathfit.topology 48
PYTHONPATH=src ../pathfit-venv/bin/python -m unittest discover -s tests -v
```

The topology commands print server, switch, and link counts and per-link
bandwidth. The tests check the manuscript's counts for both sizes, the
connection pattern for each tier, and admission and recovery on a small
deterministic fixture.

## Inputs needed to reproduce the paper figures

The manuscript specifies uniform endpoint pairing, mice and elephant bandwidth
ranges, and online arrivals and departures. The request counts in the parameter
table are approximate capacity estimates. A replay requires the original
arrival and departure traces or their generation settings and seeds.

`simulate_pathfit` accepts an ordered trace, candidate routes, per-path failure
probabilities, a reservation solver, a failure sequence and snapshot time, and
a split/join cost function. These inputs have no defaults. The split/join
equations use the two factors stated in the parameter table and require the
offload limit and software cost coefficient. The original FBS and SBS routing
and reservation policies and the Gurobi SiMPLE-OP model and solver records are
also needed for the baseline comparison. The paper specifies a 30-second
solver limit per request.
