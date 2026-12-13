# 32. Carbon-aware scaling treatment

**Compared to GOXN:** the treatment `carbon_autoscale` emulates carbon-aware autoscaling of an application reproducibly. It replays a fixed carbon intensity curve, faster than real time, and sets the replicas, requests and limits of several deployments at once by the bands of a policy, with overrides per deployment. Treatments can now apply timed steps after their injection and record what they did in the store. Orchestrator methods that change a workload no longer wait, every treatment waits for its change itself with `wait_for_rollout`.

## Summary

GOXN has no notion of carbon intensity, and a treatment changes the SUE once on inject and once on clean. Carbon-aware autoscalers, such as the one in `bhav-adhk30/carbon-aware-k8s` or the carbon-aware KEDA operator, read a live intensity API and measure the SUE, so two runs never scale the same way, and an experiment cannot tell the effect of the scaler from the noise. This change adds an open-loop scaler: it decides from a curve in the spec, a policy and the time since its injection alone, and applies to the services of the application together, as a real autoscaler would.

| | GOXN | After this change |
|---|---|---|
| Carbon intensity | Not modelled | A curve of points or a CSV file in the spec, read and checked while the spec is parsed |
| Scaling along it | Not possible | `carbon_autoscale`, with targets, a policy of bands with overrides per target, a replay speed, an evaluation interval and a minimum hold time |
| Changes per treatment | One on inject, one on clean | Any number of steps at offsets after the injection, applied by the runner |
| Waiting for a change | Each orchestrator method in its own way: some wait for the rollout, some poll for readiness and only warn, some do not wait | The methods return right after the change, the treatment calls `wait_for_rollout`, which fails after 300 seconds |
| What a treatment did | Only its start and end, as a label column | Records in the store under `treatment_<name>` |

## The treatment

> **Note:** Since [change 44](44-carbon-curve.md), the curve, `replay_over`, `evaluate_every`, `min_hold` and the band bounds are in `experiment.carbon`. `carbon_autoscale` takes one state as params, with `targets` as a mapping and `settings`, and follows the curve with `bands`. It has no steps, and its records no longer hold the intensity.

**Now documented in:** [Experiments](../experiments.md#carbon-aware-scaling)

`CarbonAutoscaleTreatment` in `oxn/treatments/workload/carbon_autoscale.py` has the action `carbon_autoscale`:

| Param | What it is |
|---|---|
| `namespace`, `label_selector` | Where the targets are and the label key that selects them |
| `targets` | `ScalingTarget`s with a `label`, optionally their own `namespace`, `label_selector` and `container`, and `overrides`: one `BandSettings` per band |
| `intensity` | `CarbonIntensityCurve`: `points` or a CSV `file` with `time_column` and `value_column`, the window with `start` and `length`, and `interpolation` `step` or `linear` |
| `replay_over` | The real time the window is replayed over |
| `evaluate_every` | The real time between two evaluations of the policy |
| `min_hold` | The real time a band stays at least before the next change |
| `policy` | `ScalingBand`s with `below`, `replicas`, `requests` and `limits` |

Times of the curve are offsets like `6h` or dates and times in ISO 8601, and dates and times without time zone, as in Electricity Maps exports, are read as UTC. The file path is relative to the spec: the spec model now passes its validation context to the params models. `oxn` reads the curve once while it parses the spec, so a missing file or column, a value that is not a number, times out of order, a mix of offsets and dates, negative values and a window outside the trace stop the run before the deploy. The policy needs increasing `below` values and a last band without one, and something has to be set. Targets have to differ, overrides have to be one per band, and no band or override may give a target a request above its limit.

`CarbonAutoscaleParams.evaluations()` plans the whole replay from the params: every `evaluate_every`, from 0 until `replay_over`, it maps the real time to the trace time, looks up the intensity, and picks the band, unless `min_hold` keeps the band before. A band change becomes a step. `settings(target, band)` gives what a target runs with in a band: the band, with the override of the target on top, resources merged per name.

`inject` reads the replicas of every target and, if a band or override sets its resources, the resources of its container. If it cannot read every target, the treatment changes nothing. A step gives every target the replicas and resources of the new band, on top of the ones from before for what the band leaves out. It does so in up to three waves: targets that scale down, targets whose resources change, targets that scale up, so fewer pods roll out with new resources. Each wave changes all its targets and then waits for each with `wait_for_rollout`. Unchanged resources are not set again.

> **Note:** [Change 38](38-in-place-resize.md) changes resources in place instead: the waves are scaling down, scaling up, then resizing the running pods, and the pod template keeps its resources. A target that fails adds a message to the run and does not stop the others. `clean` gives every target its state from before, in the same waves.

**Why.** A carbon-aware autoscaler acts on the application, not on one container: in a dirty hour it shrinks every service it is responsible for. Shared bands describe that in one place, and overrides keep a service such as the frontend proxy at a minimum, as the carbon-aware KEDA operator does with a maximum per workload. Open loop makes the scaler a factor of the experiment instead of a source of noise: the same spec gives the same steps, which `test_carbon_autoscale.py` checks. Replaying a day in minutes keeps a run as long as the other specs, and `min_hold` keeps a curve that crosses a band boundary back and forth from rolling out the pods on every evaluation. Changing all targets before waiting makes a band change take as long as the slowest rollouts, which matters with a dozen services and a step every few minutes.

`bhav-adhk30/carbon-aware-k8s` was looked at as a base. It has no license, its intensity is a constant 450 gCO2/kWh with random history, and its decisions depend on live Prometheus metrics, so no code was taken from it.

## Treatments wait for their changes

**Now documented in:** [Architecture](../architecture.md#orchestrators), [Experiments](../experiments.md#own-treatments)

`Orchestrator.wait_for_rollout(workload, reason)` waits until every copy of a workload runs its current configuration and is available, and returns right away if nothing changed. `KubernetesOrchestrator` implements it with `_wait_until_rollout_done`, see [change 27](27-deployment-image-treatment.md#orchestrator-methods), which fails after 300 seconds. The methods that change a workload return right after the change, and every treatment that needs its change in place calls `wait_for_rollout` after it:

| Orchestrator method | Waited before | Now waits in |
|---|---|---|
| `scale` | For the rollout, since [change 31](31-treatment-stages.md#scaling-and-killing-in-the-load-stage) | `scale_deployment`, `carbon_autoscale` |
| `set_image` | For the rollout | `deployment_image` |
| `set_resources` | For the rollout | `deployment_resources`, `carbon_autoscale` |
| `set_environment_variable` | Not, `kubernetes_otel_metrics_interval` slept 3 seconds and checked readiness 10 times, then went on | `kubernetes_otel_metrics_interval` |
| `prepare_network_faults` | Up to about 90 seconds for readiness after adding the sidecar, then only a warning | `delay`, `kubernetes_loss`, `kubernetes_corrupt`, in their preconditions |
| `apply_security_context_to_deployment` | Not | `security_context_kubernetes` |
| `kill_instance` | Not | `kubernetes_kill`, on clean, for the replaced pods. Not on inject, the missing pods are the fault |

A rollout that does not finish adds a message to the run, as the other errors of a treatment do. `restart` still waits, the setters of the scrape values and the sampling rate use it to restart Prometheus and the collector, whose workloads the treatments do not know.

**Why.** Where a treatment spends its time is part of what it does, so it belongs in the treatment, next to the change: `scale`, then `wait_for_rollout`. One way of waiting replaces four, and the ones that only warned now notice a rollout that does not finish. A treatment can also change several workloads before it waits for them, which `carbon_autoscale` needs.

**What this breaks.** Code outside the built-in treatments that relied on `scale`, `set_image`, `set_resources` or `prepare_network_faults` waiting has to call `wait_for_rollout`. Other implementations of `Orchestrator` have to implement it.

## Steps

**Now documented in:** [Experiments](../experiments.md#steps-and-records-of-own-treatments), [Architecture](../architecture.md#one-experiment-run)

`TreatmentStep` in `oxn/models/treatment.py` has an `offset` in seconds after the injection, a `target` and a `description`. `Treatment.steps()` returns none by default, and `Treatment.apply_step(step)` applies one. `ExperimentRunner.run_load_treatments` applies the steps of a load treatment after its injection, each at its offset, measured with `time.monotonic()`. A step that starts more than a second late logs a warning. The `duration` then counts from the injection, so it includes the steps. `on_change` fires after each step, for `--dashboard`.

When the runner builds the treatments, before the deploy, it rejects a treatment with steps in the setup stage and one whose `duration` ends before its last step.

**Why.** The runner owns the timing since [change 31](31-treatment-stages.md#the-runner-owns-the-timing). With steps, a treatment that changes the SUE many times still does not sleep or keep a clock of its own, and the steps can be planned and checked before anything runs.

## Records

**Now documented in:** [Experiments](../experiments.md#results), [Architecture](../architecture.md#one-experiment-run)

```{note}
Since [change 34](34-sqlite-results.md), records go to the `treatment_record` table of the database, with the `timestamp` as a column and the other columns as JSON.
```

`Treatment.records()` returns `None` by default. After the responses, the engine writes the records of every treatment that has some to the store, under `treatment_<name>` and with the metadata of the run. `carbon_autoscale` records one row per evaluation and target until the treatment ended, indexed by its planned time like a metric response: `timestamp`, `target`, `trace_time`, `intensity`, `wanted_band`, `band`, `change`, `replicas`, `cpu_request`, `cpu_limit`, `memory_request`, `memory_limit`, and `applied_at` and `ready_at` for a change.

**Why.** Emissions are the energy of the SUE times the intensity of the grid at the same time. Kepler records the energy per container, and the records give the intensity and the state of every target on the same time axis, together with how long each change took to roll out.

## Tests

`oxn/tests/unit/test_carbon_autoscale.py` checks that:

- `step` holds each value and `linear` interpolates, the window starts and ends where the spec says, and dates and times, also unquoted YAML dates, work like offsets,
- a CSV file with the header and datetime format of Electricity Maps is read relative to the spec, and a column named with `gCO2` instead of `gCO₂` is reported with the columns there are,
- bad curves, files, policies and targets stop the spec with a message that names the problem,
- overrides go on top of the band of a target, resources merged per name, and targets take the namespace of the treatment unless they name one,
- the bands change where the curve crosses them, `min_hold` delays a change, the last evaluation comes before the end of the replay, and the same params give the same evaluations,
- a band changes every target before it waits for them, scales down before and up after changing the resources, gives a target with an override its own values, and `clean` brings back every target,
- a failing target does not stop the others, unchanged resources are not set again, resources stay alone if nothing sets them, and nothing changes if `inject` cannot read every target,
- the records hold every evaluation and target until the treatment ended, with the planned times and when the changes were in place,
- the runner applies the steps at their offsets, also after a slow rollout, and rejects steps in the setup stage or after the duration.

`test_orchestrator_interface.py` checks that the changing methods return without waiting and `wait_for_rollout` waits, that every treatment above waits after its change, the netem ones for the sidecar and `kubernetes_kill` only on clean, and that a rollout that does not finish becomes a message. `test_deployment.py` checks that the engine stores records next to the responses. `python -m pytest oxn/tests/unit` reports 334 passing tests.

## Known limitations

| Limitation | Status |
|---|---|
| Open loop only. A mode where the curve sets the bounds of a Horizontal Pod Autoscaler, which reacts to load, would be closer to real carbon-aware scalers but not deterministic. | Resolved by [change 37](37-carbon-hpa.md): mode `hpa` |
| A treatment with steps holds the load stage until its last step, so a fault cannot run on top of the replay. | Open, the replay of [change 44](44-carbon-curve.md#the-replay) holds it the same way |
| A band sets absolute values, the same for every target unless overridden. Factors of each target's own size are not supported. | By design, the demo's services have no CPU limits to scale |
| Replayed faster than real time, the emissions compare policies. They are not the emissions of a real day. | By design |
| `oxn` ships no intensity data. A spec names a file of its own or inline points. | By design |
| A resource change replaces the pods. Kubernetes can resize running pods in place, which the treatment does not use. | Resolved by [change 38](38-in-place-resize.md) |
| A step that takes longer than the time to the next step makes that step start late. It is logged and visible in `applied_at`. | Open |
| Scaling down pods does not switch nodes off, so idle node power stays in the energy of the cluster. | By design |
| `oxn plan` does not list the planned steps. | Open, now the band changes of [change 44](44-carbon-curve.md) |
