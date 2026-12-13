# 47. Collector config at the mounted path

**Compared to GOXN:** `collector_config` reloads the collector's config in place from the file the pod mounts, also when the volume maps the key to another file name, and fails the run when it cannot. GOXN changed the collector only through `kube_probl`, which restarted it.

## Summary

The reloader of [change 45](45-collector-config.md) watched the file named after the key of the ConfigMap, `relay`. The OpenTelemetry collector chart mounts that key as `relay.yaml`, through `items` of the volume. So the file did not exist, `md5sum` printed nothing, and the reloader never reported a sum. `inject` waited 120 seconds, added a message and returned without writing the config. The run went on with the collector's config as it was, and ended as completed. In the shop's evaluation, every run with reduced telemetry kept all traces and logs, and its load treatments started 120 seconds late.

| | GOXN | After this change |
|---|---|---|
| File the reloader watches | No reloader, `kube_probl` restarts the collector | The path of the key in the volume: its name, or its `path` in `items` |
| A key the volume does not mount | Not applicable | Rejected before the reloader is added |
| A file the reloader cannot find | Not applicable | The reloader prints `missing` and stops, `inject` fails at once |
| A pod `inject` cannot watch | Not applicable | The run fails, with the reason as its error |

## The mounted path

**Now documented in:** [Experiments: Collector config](../experiments.md#collector-config), [Architecture: Orchestrators](../architecture.md#orchestrators)

`watch_config_file` takes the file name from the ConfigMap volume of the pod. Without `items`, every key is a file of its name. With `items`, only the keys listed are files, at their `path`. A key the volume does not list is an error that names the keys it does list.

The reloader script checks that the file exists before it computes the first sum. If it does not, it prints `missing` and the path and stops. `watch_config_file` raises on that state instead of waiting for the 120 seconds to pass.

**Why.** A ConfigMap volume with `items` is common, and the collector chart uses one. The reloader has to watch the file the collector reads.

## A failed watch fails the run

**Now documented in:** [Experiments: Collector config](../experiments.md#collector-config)

When `inject` cannot add a reloader to every pod, it raises an `OxnException` with the reason. The engine marks the run as failed, stores the error, tears it down and starts the next run. Before, `inject` only added a message and changed nothing.

**Why.** A run whose collector keeps its config has the costs and SLOs of the unchanged setup under the name of the changed one. A failed run is visible in the results, a message is not.

**What this breaks.** A spec whose collector pods cannot be watched now fails its runs instead of completing them unchanged. A reload that does not finish in time after the config was written is still a message and a record without `ready_at`.

## Tests

`test_collector_config.py` checks that the reloader watches `relay.yaml` when the volume maps `relay` to it, that a key the volume leaves out is rejected before any reloader is added, that a reloader that prints `missing` fails at once, that `reloader_state` reads `missing` and ignores a `watching` line without a sum, and that `inject` raises when the pods cannot be watched.

## Known limitations

| Limitation | Status |
|---|---|
| A reload that does not happen in time after a band change is a message and a record without `ready_at`, and does not fail the run. | Open |
| The reloader checks the file only at its start. A file that disappears later makes it wait for a sum. | Open |
