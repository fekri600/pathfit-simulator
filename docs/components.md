# Components and how they communicate

The simulator is a set of modules in `src/pathfit/`. A command reads a scenario
file, builds the parts the scenario selects and hands them to the engine, which
drives one embedding method over the request stream.

## Components

```mermaid
flowchart TB
    user([User])
    scenariofile[/Scenario file/]
    output[/JSON results/]

    subgraph entry [Commands and configuration]
        cli["__main__<br/>simulate, compare, generate,<br/>verify, sensitivity"]
        scenario["scenario<br/>reads and validates the file,<br/>builds the methods"]
        runner["runner<br/>repeats, limit, checkpoint,<br/>decision file, output selection"]
    end

    subgraph inputs [Inputs of a run]
        topology["topology<br/>Fat-Tree graph"]
        workload["workload<br/>request stream or trace"]
        failset["failures<br/>failure sequence"]
        reliability["reliability<br/>path failure probabilities"]
        smartnic["smartnic<br/>offload limit of every server"]
    end

    subgraph core [Simulation core]
        engine["engine<br/>arrivals, departures,<br/>admission, snapshot, results"]
        ledger["ledger<br/>reserved and free capacity<br/>of every physical link"]
        cost["cost<br/>split and join formulas"]
        analysis["failures<br/>evaluation of the snapshot"]
    end

    subgraph impl [Embedding methods]
        base["methods.base<br/>Method interface"]
        pathfit["methods.pathfit"]
        fbs["methods.fbs"]
        sbs["methods.sbs"]
        simple["methods.simple_op"]
        recorded["methods.recorded<br/>used by verify"]
    end

    subgraph shared [Shared by the methods]
        routing["routing<br/>disjoint candidate routes"]
        reservations["reservations<br/>protective reservations"]
        solvers["solvers<br/>highs or gurobi"]
    end

    user --> cli
    scenariofile --> scenario
    cli --> scenario
    cli --> runner
    scenario -- "Scenario" --> runner
    runner --> topology
    runner --> workload
    runner --> failset
    runner --> smartnic
    smartnic -- "limits, path cap" --> engine
    topology -- "graph" --> engine
    workload -- "requests" --> runner
    failset -- "failed links" --> engine
    runner -- "offer(request)" --> engine
    engine -- "results" --> runner
    runner --> output

    engine -- "place_request, remove" --> base
    engine -- "begin, commit, rollback" --> ledger
    engine -- "evaluate(placement, limits)" --> cost
    engine -- "path cap per link" --> base
    engine -- "evaluate(cohort)" --> analysis
    analysis -- "delivered(cohort, failed)" --> base

    base --- pathfit
    base --- fbs
    base --- sbs
    base --- simple
    base --- recorded

    pathfit --> routing
    fbs --> routing
    sbs --> routing
    simple --> routing
    pathfit --> reservations
    pathfit --> reliability
    simple --> solvers
    routing -- "reads free capacity" --> topology
    impl -- "hold, release" --> ledger
    ledger -- "updates link capacity" --> topology
```

| Module | Role |
| --- | --- |
| `__main__` | Parses the command line and prints the JSON result. |
| `scenario` | Reads a scenario file into a `Scenario` and creates each method with its options. |
| `runner` | Runs every method on every repeat, and handles the limit, checkpoints and decision files. |
| `topology` | Builds the Fat-Tree graph with the capacity of every link. |
| `workload` | Generates the request stream from a seed, or reads it from a trace. |
| `failures` | Produces the failure sequence, and measures the snapshot after each failed link. |
| `engine` | Processes the requests in arrival order and collects the results. |
| `ledger` | Records what each admitted virtual link reserves, and refuses any overbooking. |
| `smartnic` | Gives the offload limit of every server, and the path cap of a virtual link. |
| `cost` | Evaluates the split and join formulas for one admitted virtual link. |
| `methods` | One class per embedding method, all behind the `Method` interface. |
| `routing` | Finds disjoint candidate routes between two servers. |
| `reservations` | Computes the reservations that survive the loss of any one path. |
| `reliability` | Gives the failure probability of a path. |
| `solvers` | Solves an integer linear program with HiGHS or Gurobi. |

> [!note]
> Each method of a run gets its **own graph and ledger**. The methods share only
> the request stream and the failure sequence, so one method never sees the
> capacity another has reserved.

## One run of one method

```mermaid
sequenceDiagram
    actor User
    participant CLI as __main__
    participant Scenario as scenario
    participant Runner as runner
    participant Inputs as topology, workload, failures, smartnic
    participant Engine as engine

    User->>CLI: simulate scenario.yml
    CLI->>Scenario: load_scenario(path)
    Scenario-->>CLI: Scenario
    CLI->>Runner: simulate(scenario)
    loop each repeat and each method
        Runner->>Scenario: build_method(name)
        Runner->>Inputs: build graph, failure sequence, request stream, SmartNICs
        Inputs-->>Runner: graph, failed links, requests, SmartNIC limits
        Runner->>Engine: Simulation(graph, method, cost, failed links, SmartNICs)
        loop each request
            Runner->>Engine: offer(request)
            opt checkpoint is due
                Runner->>Engine: state()
                Engine-->>Runner: state for the checkpoint file
            end
        end
        Runner->>Engine: finish()
        Engine-->>Runner: results
    end
    Runner-->>CLI: report with the selected outputs
    CLI-->>User: JSON
```

## One arriving request

The engine admits a request only when the method embeds all its virtual links.
With `admission: link` the engine offers each virtual link on its own instead.
The `smartnic` steps run only when the scenario has a `smartnic` section, and
the checks before placement only with `enforce: cap`.

```mermaid
sequenceDiagram
    participant Engine as engine
    participant Nic as smartnic
    participant Method as method
    participant Routing as routing
    participant Ledger as ledger
    participant Cost as cost

    Note over Engine: a request arrives
    loop each request that departed before this arrival
        Engine->>Method: remove(placement)
        Method->>Ledger: release(link id)
    end
    Engine->>Nic: allows(link) for each virtual link
    Nic-->>Engine: no when a server offloads fewer than two paths
    Note over Engine: a refused request is rejected with smartnic_limit
    Engine->>Ledger: begin()
    Engine->>Method: place_request(request, tie_break)
    loop each virtual link
        Method->>Nic: path_cap(link)
        Nic-->>Method: most paths both servers offload
        Method->>Routing: candidate_search(source, destination)
        Routing-->>Method: disjoint routes with free capacity
        Note over Method: choose paths, traffic and reservations
        opt the link fits
            Method->>Ledger: hold(link id, reservations)
        end
    end
    alt every link was embedded
        Method-->>Engine: placements
        Engine->>Ledger: commit()
        loop each placement
            Engine->>Nic: cost_values(link)
            Nic-->>Engine: limits of the source and destination servers
            Engine->>Cost: evaluate(demand, traffic, reserved, limits)
            Cost-->>Engine: split cost, join cost
        end
        Note over Engine: schedule the departure
    else a link did not fit
        Method-->>Engine: Rejection(reason)
        Engine->>Ledger: rollback()
        Note over Engine: count the rejection reason
    end
```

## Failures on the snapshot

At the snapshot time the engine freezes the virtual links that are active and
fails the links of the failure sequence one after another on that set. Nothing
is rerouted, and no request arrives or leaves.

```mermaid
sequenceDiagram
    participant Engine as engine
    participant Analysis as failures
    participant Method as method

    Note over Engine: the snapshot time is reached
    Engine->>Analysis: evaluate(method, active placements, failed links)
    loop step 0, then one more failed link per step
        Note over Analysis: mark the paths that lost a link
        Analysis->>Method: delivered(placements, failed links so far)
        Method-->>Analysis: bandwidth each virtual link still receives
        Note over Analysis: connectivity, full recovery and restored bandwidth
    end
    Analysis-->>Engine: three curves, one value per step
    Engine->>Analysis: check_invariants(result)
    Analysis-->>Engine: violations, empty when consistent
```

## How each method decides

Every method asks `routing` for candidate routes and ends with a hold on the
ledger. They differ in the step between.

```mermaid
flowchart LR
    vlink([Virtual link]) --> routing["routing<br/>candidate routes"]

    routing --> p1["pathfit<br/>weights from reliability"]
    p1 --> p2["reservations<br/>smallest protective total"]

    routing --> f1["fbs<br/>primary and backup,<br/>full demand on both"]

    routing --> s1["sbs<br/>primary and backup"]
    s1 --> s2["sharing table<br/>backup shared between links<br/>that cannot fail together"]

    routing --> o1["simple_op<br/>path pool per link"]
    o1 --> o2["solvers<br/>integer linear program<br/>for the whole request"]
    o2 --> o3["validate<br/>recheck every constraint"]

    p2 --> hold[("ledger<br/>hold")]
    f1 --> hold
    s2 --> hold
    o3 --> hold
```

[Included methods](methods.md) describes each method in words.

[Back to the README](../README.md)
