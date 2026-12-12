# 35. In-cluster Locust only

**Compared to GOXN:** Locust always runs in the cluster, and `loadgen.target` is required. GOXN can also run Locust inside the `oxn` process, which needs gevent to patch the standard library. `oxn` no longer imports Locust or gevent, and `file_load_generator.py` is gone.

## Summary

In GOXN, a spec without `loadgen.target` runs Locust in the `oxn` process: the users are greenlets, and the runner's sleeps have to yield to them. For that, `oxn/__init__.py` patches the standard library with `gevent.monkey.patch_all()` before anything else is imported. Since [change 25](25-in-cluster-locust.md), every shipped spec sets `target` and runs Locust in the cluster, where `oxn` only deploys pods and reads their statistics over HTTP. The patch still applied to everything `oxn` did, and to everything that imported `oxn`.

| | GOXN | After this change |
|---|---|---|
| Where Locust runs | In the cluster with `target`, in the `oxn` process without | Always in the cluster |
| `loadgen.target` | Optional | Required |
| gevent in `oxn` | Patches the standard library on import | Not imported |
| Locust in `oxn` | Imported, the locust files too without `target` | Not imported. The locust files are only compiled |
| `file_load_generator.py` | An older load generator, not used | Removed |
| Runtime dependencies | `gevent`, `locust` | Neither. `locust` is a dev requirement to type check the files that run in the pods |

## Locust in the cluster only

**Now documented in:** [Experiments: spec structure](../experiments.md#spec-structure), [Locust](../tools/locust.md#managed-by-oxn)

`LocustKubernetesLoadgenerator` loses the local runner, its greenlets and `_load_locust_file`. It raises a `LocustException` without a `KubernetesOrchestrator`. `request_stats` returns what the master sent. In the spec model, `Loadgen.target` has no default, so a spec without it fails while it is parsed. `BaseLoadGenerator` no longer has an `env`.

**Why.** Kubernetes is the only orchestrator, and every spec already ran Locust in the cluster. A load generator inside `oxn` shares the CPU of the machine that runs `oxn`, and is not what the experiments measure.

## No gevent patch

**Now documented in:** [Architecture: packages](../architecture.md#packages)

`oxn/__init__.py` no longer calls `gevent.monkey.patch_all()`, and Ruff no longer allows late imports there. `setup.cfg` drops `gevent` and `locust`. `requirements-dev.txt` pins `locust==2.37.9`, the version of `LOCUST_IMAGE`, so that ty can check the locust files and `oxn/loadgen/kubernetes/oxn_metrics.py`.

The tests no longer import Locust. `test_experiment_specification.py` reads the user classes of the locust files with `ast`, and loads `oxn_metrics.py` with a stand-in `locust` module. Importing Locust patches the standard library after `ssl` is loaded, which ends in a `RecursionError`.

**Why.** The patch changes how sockets, threads and `time.sleep` behave in the whole process, including code that imports `oxn` for another reason. Without the local runner, nothing in `oxn` needs it.

**What this breaks.** A spec without `loadgen.target` is rejected. Add the service the load goes to, as in the shipped specs. Code that imported `oxn.loadgen.file_load_generator` fails.

## Tests

`python -m pytest oxn/tests/unit` reports 349 passing tests. The spec mocks in `spec_mocks.py` set `target`.

## Known limitations

| Limitation | Status |
|---|---|
| `evaluation/evaluation.py` still patches with gevent itself. | Open, `evaluation/` is not maintained |
