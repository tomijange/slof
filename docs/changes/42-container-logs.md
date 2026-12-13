# 42. Container logs

**Compared to GOXN:** a spec can name pods whose container logs `oxn` stores with every run, in the results database, for completed and failed runs. GOXN kept no logs of the SUE, and they went when the SUE was torn down.

## Summary

The responses of a run show that something went wrong, but rarely why. In one run of the shop's evaluation, the OpenTelemetry collector stopped exporting to every backend at once, then spent four to five cores on garbage collection. Its own metrics went through itself into the SUE's Prometheus, and its logs were in the pod. Both were gone after the teardown, so the cause could not be found. Logs of the collector, Jaeger or any other pod now stay with the run.

| | GOXN | After this change |
|---|---|---|
| Logs of the SUE | Gone with the SUE | `logs` in the spec stores the logs of chosen pods with every run |
| Failed runs | Torn down without a trace beyond the error | Their logs are stored before the teardown |
| Restarted containers | Not applicable | The log of the run before the restart is stored as well |
| Reading them | Not applicable | `slof.logs(database, experiment)` as a frame, or the `container_log` table |

## The logs section

**Now documented in:** [Experiments: Container logs](../experiments.md#container-logs)

`experiment.logs` is a list of pods by `namespace`, `label_selector` and `label`, as treatments select their targets. `container` picks one container, every container of the pod by default. `tail_lines` keeps the last lines of each log, 10000 by default, `null` for all that Kubernetes keeps. The spec model checks the entries, so a typo or a `tail_lines` of 0 fails before anything is deployed.

Any pod with the label counts, whatever created it. The collector of the OpenTelemetry Demo runs as a DaemonSet, so selecting by deployment would have missed it.

**Why.** Logs explain failures that metrics only show. They are in the spec, next to the responses, so an experiment says what it keeps, and runs without the section store nothing extra.

## Reading the logs

**Now documented in:** [Architecture: One experiment run](../architecture.md#one-experiment-run), [Architecture: Orchestrators](../architecture.md#orchestrators)

The `Orchestrator` interface has a new method, `get_logs(workload, container, tail_lines)`. It returns a `ContainerLog` from `oxn/models/workload.py` per container of every pod. On Kubernetes, each line starts with the time the kubelet received it, so the logs line up with the samples of the run. A container with restarts gets its previous log first, which holds why it stopped.

The engine reads the logs in two places, while the SUE still runs:

- In the storing phase of a completed run, after the responses are stored.
- Before a failed run is torn down, if the SUE may be deployed, also with `--fail-fast`.

A log that cannot be read or stored, for example because no pod has the label, is skipped with a warning. Logs are for diagnosis, so they never fail a run or keep a failed one from being torn down.

## Storing and loading

**Now documented in:** [Experiments: Results](../experiments.md#results), [Experiments: Reading results](../experiments.md#reading-results)

The new table `container_log` (`Log` in `slof/models.py`) has one row per container log: `run_id`, `namespace`, `pod`, `container`, `previous`, `captured_at` and `text`. `connect` adds it to existing files.

`slof.logs(database, experiment)` reads the logs of an experiment as a frame with the `variant` and `status` of every run. Unlike the frames of `slof.load`, it includes failed runs, as their logs matter most.

**What this breaks.** Nothing. Specs without `logs` store no logs. An own orchestrator has to implement `get_logs`.

## Tests

`test_orchestrator_interface.py` checks that `get_logs` reads every container or a named one with timestamps, reads the previous log of a restarted container, and rejects a container the pods lack. `test_deployment.py` checks that completed and failed runs store their logs before the teardown, and that a log that cannot be read is skipped without failing the run or its teardown. `test_database.py` stores logs of a completed and a failed run and reads them back with `slof.logs`. `test_experiment_specification.py` checks the defaults and rejects a `tail_lines` of 0 and unknown keys.

## Known limitations

| Limitation | Status |
|---|---|
| Pods that are gone when the run ends are not covered, such as replicas an autoscaler removed or pods a rollout replaced. Their logs went with them. | Open |
| Kubernetes keeps only the current log file of a container, 10 MiB by default, and the log of its last run before a restart. Older lines are lost before `oxn` reads them. | Open |
| An interrupted run, by ctrl-c or an error `oxn` did not expect, stores no logs. | Open |
| The logs are text. Nothing parses them into levels or fields, or relates them to the responses. | By design |
