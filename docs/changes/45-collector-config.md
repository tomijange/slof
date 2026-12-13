# 45. Collector config reloaded in place

**Compared to GOXN:** `collector_config` patches the config of an OpenTelemetry collector during a run and makes it reload without a restart, and can follow the carbon curve of the spec. GOXN changed the collector only through `kube_probl`, which set one sampling value and restarted the collector.

## Summary

Telemetry is work the SUE does for its operators, and how much of it the SUE keeps is a lever against energy: in the shop's evaluation, the collector, Jaeger and OpenSearch used about a quarter of the CPU of the stack. To trade it against carbon, the collector config has to change while the load runs. A restart drops data, takes seconds, and its own CPU would show in the energy of the band change. The collector reloads its config in place on SIGHUP instead, which takes milliseconds. `collector_config` uses that.

| | GOXN | After this change |
|---|---|---|
| Changing the collector | `kube_probl` sets the probabilistic sampling percentage and restarts the collector | `collector_config` applies any patch of the config file |
| Restart | Every change | None, the collector reloads on SIGHUP |
| During the load | Setup stage only, a restart under load drops data | Any time, and with `bands` along the [carbon curve](44-carbon-curve.md) |
| Orchestrator | ConfigMap name and namespace fixed in the orchestrator | `get_config_file`, `set_config_file`, `watch_config_file` and `wait_for_config_reload` for any ConfigMap and workload |

## The treatment

**Now documented in:** [Experiments: Collector config](../experiments.md#collector-config)

The params select the pods of the collector, its ConfigMap and the key of the file, and hold `config`, a JSON merge patch of the file. `inject` reads the file, makes every pod watch it, writes the patched config and waits until every pod reloaded it. `apply_params` does the same with the patch of the next band, always on top of the config from before, and writes nothing if the text stays the same. `clean` writes the config from before back. A patch of `{}` writes the text from before as it was, so its MD5 sum matches the original file.

`check_bands` rejects bands that change another file or other pods than band 0. Records hold one row per written config with the patch, the MD5 sum and `ready_at`.

**Why.** A merge patch can change any part of the config, sampling policies, filters, batch sizes or exporters, with one treatment. Bands then name only what differs from the base config of the chart's values.

## Reloading in place

**Now documented in:** [Architecture: Orchestrators](../architecture.md#orchestrators)

The demo's collector image is distroless, so it has no shell to send a signal from, and `kubectl exec` would need one. `watch_config_file` adds an ephemeral container to every pod instead, `slof-config-reloader` from `busybox:1.37`. With `targetContainerName`, it shares the PID namespace of the collector container, where the collector is PID 1, and it mounts the collector's ConfigMap volume. Its script prints the MD5 sum of the file, polls it every second, and on a change sends SIGHUP to PID 1 and prints the new sum. `wait_for_config_reload` reads its log until every pod printed the sum of the text written, then waits 5 seconds and fails if a container of the pod restarted or does not run, because a collector stops on a config it cannot load.

A test with `otel/opentelemetry-collector-contrib:0.160.0` and the reloader in Docker, sharing the PID namespace as on Kubernetes, reloaded a patched config in 25 ms without a restart, with the MD5 sum `oxn` computed. An invalid config made the collector exit with status 1 after the reload.

```{note}
The reloader watched the file of the key's name, `relay`, but the collector chart mounts the key as `relay.yaml`. So it never reported a sum, `inject` gave up after 120 seconds and the collector kept its config. [Change 47](47-collector-config-path.md) watches the path of the key in the volume and fails the run when a pod cannot watch it.
```

**Why.** The ephemeral container needs no change to the chart and no image of SLOF, and reading its log needs only the permissions `oxn` uses for container logs.

**What this breaks.** Nothing. An own orchestrator has to implement the four methods.

## Tests

`test_collector_config.py` checks that `inject` watches every pod before it writes the patched config and waits for it, that a band change patches the config from before, removes keys with `null` and replaces lists, that an unchanged text is not written, that `clean` writes the config from before back, that pods it cannot watch leave everything unchanged, preconditions, `check_bands`, and bands in a spec. On Kubernetes it checks the ConfigMap calls, the ephemeral container with its target, volume and script, pods that watch already, pods mounted with `subPath` or without the ConfigMap, waiting for the MD5 sum, a failed signal, a timeout, and a collector that stops after the reload.

## Known limitations

| Limitation | Status |
|---|---|
| Kubernetes updates a mounted ConfigMap after up to a minute and more, so a band change of the config takes effect later than the band. | Open, `ready_at` shows the delay |
| `oxn` cannot validate the patched config. An invalid one stops the collector, and the change fails with a message. | Open |
| The reloader watched the file of the key's name, which a volume with `items` does not have, and `inject` then changed nothing without failing the run. | Fixed in [47](47-collector-config-path.md) |
| The reloader stays in the pods until they are deleted, and pods started after `inject` have none. | By design of ephemeral containers |
| The cluster needs to pull `busybox:1.37`, and the image is not configurable. | Open |
| The collector has to be PID 1 of its container and reload on SIGHUP, as the OpenTelemetry collector does. | By design |
