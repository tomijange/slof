# 31. Treatment stages and packages

**Compared to GOXN:** the spec, not the treatment class, says when a treatment runs. Each entry has a `stage` (`setup` before the load or `load` while it runs), a `wait` and a `duration`. Any treatment can run in either stage, and load treatments build sequences such as step-by-step scaling. The runner owns all timing, treatments only apply and revert their change. The treatment modules are grouped by what they change, in `fault/`, `workload/` and `telemetry/`.

## Summary

In GOXN, every treatment class decided its kind with `is_runtime()`. Compile-time treatments ran before the load and stayed until it ended. Runtime treatments ran one after another during the load, and each one slept for the `duration` in its params inside `inject`. So a scale or resource change could not happen during the load, and a sequence of changes to the same deployment, for example to emulate an autoscaler, could not be expressed. The kind was a property of the class, but it only described when the runner called it.

| | GOXN | After this change |
|---|---|---|
| When a treatment runs | Fixed by its class: `is_runtime()` | `stage: setup` or `stage: load` in the spec entry, `load` by default |
| Timing in the load | One after another, each for the `duration` param it sleeps for in `inject` | `wait` before and `duration` after each entry, applied by the runner. Without `duration`, a treatment stays and the next one runs on top of it |
| Cleaning | Runtime treatments right after `inject`, compile-time ones in spec order when the load ends | After its `duration`, or when the load ends, the last one injected first |
| `duration` | A param of `empty` and the netem treatments | A field of every entry, next to `action` |
| Base classes | `Treatment` with abstract `is_runtime()`, plus `RuntimeTreatment` and `CompileTimeTreatment` since [change 16](16-refactorings.md#treatment-modules) | `Treatment` only |
| Packages | `oxn/treatments/runtime/` and `compile_time/` since [change 16](16-refactorings.md#treatment-modules) | `fault/`, `workload/`, `telemetry/` and `empty.py` |

## Stage, wait and duration

**Now documented in:** [Experiments](../experiments.md#when-treatments-run)

`TreatmentDescription` in `oxn/models/experiment_spec.py` gets three fields:

| Field | Values | Default |
|---|---|---|
| `stage` | `setup` or `load` | `load` |
| `wait` | Time string, load stage only | No wait |
| `duration` | Time string, load stage only | Stays until the load ends |

The model checks them while the spec is parsed. `wait` or `duration` on a setup treatment is an error, because a setup treatment stays until the load ends. A `duration` in `params` of a treatment whose params have no such field stops the run with `duration moved from params to the treatment, next to action`. `wait_seconds` and `duration_seconds` give the values in seconds. `schema.json` has the new fields.

```yaml
treatments:
  - sampling:
      action: kube_probl
      stage: setup
      params: { sampling_percentage: 10.0, hash_seed: 22 }
  - scale_to_2:
      action: scale_deployment
      wait: 5m
      params: { namespace: system-under-evaluation, label_selector: app.kubernetes.io/name, label: recommendation, scale_to: 2 }
  - delay:
      action: delay
      wait: 5m
      duration: 10m
      params: { namespace: system-under-evaluation, label_selector: app.kubernetes.io/name, label: recommendation, interface: eth0, delay_time: 45ms }
```

**Why.** Whether a change happens before the load or during it is a choice of the experiment, not a property of the change. Scaling a service during the load, or changing its CPU limit in steps, is exactly what an autoscaler does. A relative `wait` reads like the sequence it describes, and starting each load treatment after the previous one is done keeps the meaning of the existing specs: a list of timed faults still runs one after another.

**What this breaks.**

- A spec with `duration` in `params` fails. Move it next to `action`.
- A spec that uses a former compile-time treatment without `stage: setup` now runs it during the load, as the first load treatment. Add `stage: setup` to keep the old behaviour. `oxn` cannot warn about this, because both are valid. The shipped specs are updated.

## The runner owns the timing

**Now documented in:** [Architecture](../architecture.md#one-experiment-run), [Experiment design](../experiment-design.md#one-run-step-by-step)

`ExperimentRunner` keeps the spec entry of every treatment in `descriptions` and the treatments in place in `applied`. Three methods replace `execute_compile_time_treatments`, `execute_runtime_treatments` and `clean_compile_time_treatments`:

| Method | Does |
|---|---|
| `apply_setup_treatments()` | Injects the setup treatments in spec order |
| `run_load_treatments(on_change)` | Waits for the left window, then for each load treatment in spec order: sleeps for `wait`, injects it, and with a `duration` sleeps for it and cleans it |
| `clean_treatments()` | Cleans every treatment still in place, the last one injected first |

The engine calls them where it called the old methods, so the run order is the same: deploy, setup treatments, readiness and preconditions, load, load treatments, cleaning, right window. `on_change` still fires when a load treatment starts and ends, for `--dashboard`. A treatment's `start` is set when it is injected and its `end` when it is cleaned, so the labels in the data cover the time it was in place. `_label` skips a treatment without both and logs a warning, which only happens if a run did not get that far.

> **Note:** since [57](57-setup-preconditions.md), the preconditions of the setup treatments are checked before they are applied.

**Why.** Cleaning in reverse order makes stacked treatments safe. `scale_deployment` and `deployment_resources` save the state they find on inject and restore it on clean. If two of them change the same deployment, the second one saved the state the first one set, so cleaning the second one first and then the first one leaves the deployment as the chart made it.

**What this breaks.** Code that called the old runner methods has to call the new ones.

## Treatments only apply and revert

**Now documented in:** [Experiments](../experiments.md#own-treatments)

`Treatment` in `oxn/models/treatment.py` loses the abstract `is_runtime()`, and `RuntimeTreatment` and `CompileTimeTreatment` are gone. Every treatment subclasses `Treatment`, or `KubernetesTreatment` alone if it needs Kubernetes objects. `inject` applies the change and returns, `clean` reverts it.

- `NetemTreatment` and so `delay`, `kubernetes_loss` and `kubernetes_corrupt` no longer sleep in `inject`.
- `empty` and `empty_kubernetes` do nothing in `inject`. With a `duration`, they mark that time in the data, as before. Their params are empty.
- `DurationParams` is gone from `oxn/models/treatment_params.py`, and `NetworkParams` no longer has `duration`.
- `security_context_kubernetes` only subclasses `KubernetesTreatment`.

A spec entry without `params` now gets the params model of its action as well. Before, it got `UncheckedParams` and a treatment with required params passed the check. With `params` left out, they are now reported as missing.

**Why.** A treatment that sleeps decides its own timing, and nothing else can run until it returns. With the runner sleeping instead, every treatment works in both stages with the same code.

**What this breaks.** Treatments loaded with `--extend` that subclass `RuntimeTreatment`, `CompileTimeTreatment` or `DurationParams` fail to import. Subclass `Treatment` and `TreatmentParams`, and move any sleep out of `inject` into the spec's `duration`.

## Scaling and killing in the load stage

```{note}
Since [change 32](32-carbon-autoscale.md#treatments-wait-for-their-changes), `scale` returns right after the patch, and `scale_deployment` waits with `wait_for_rollout`. `kubernetes_kill` waits for the replaced pods on clean.
```

**Now documented in:** [Experiments](../experiments.md#when-treatments-run), [Architecture](../architecture.md#orchestrators)

Two treatments assumed they run before the load. With the stage in the spec, they also run in a sequence, so they now behave the same in both stages:

| Treatment | Before | Now |
|---|---|---|
| `scale_deployment` | Returned when the replica count was set. The next treatment and its `wait` counted from the patch, while the new pods were still starting | `KubernetesOrchestrator.scale` waits with `_wait_until_rollout_done`, as `set_image` and `set_resources` do, so `inject` and `clean` return when every replica is available |
| `kubernetes_kill` | Picked its pods in `preconditions`, before the load, and failed there if fewer than `amount_to_kill` ran or one was not running | `preconditions` only checks that the deployment has pods. `inject` lists the pods, picks the first `amount_to_kill` running ones and kills them. With fewer running, it kills none and adds a message to the run. `killed` holds the pods it killed |

`Orchestrator.scale` now says it waits until the replicas are available, and `get_instances` that it returns the copies running or not. A new replica count bumps the generation of a deployment, so the rollout check of [change 27](27-deployment-image-treatment.md#orchestrator-methods) also covers scaling up and down: done when as many replicas are updated and available as the spec asks for. Scaling down is done when the extra pods are terminating, as with `kubectl rollout status`.

`DeploymentScaleTreatment.clean` scaled to 0 if `inject` failed before it read the replicas, because `replicas_before` started at 0. It starts at `None` now, and `clean` then changes nothing, as `deployment_image` does.

**Why.** In a sequence such as scale to 2, wait 5 minutes, scale to 3, the wait has to start when the capacity is there, or it includes a rollout of unknown length. A kill after a scale step has to pick from the pods that run then. The pods it saw before the load may be gone, and with more replicas it would fail a check that no longer applies.

**What this breaks.** A spec whose `kubernetes_kill` asks for more pods than run before the load no longer fails before the load. It runs, and the kill adds a message if still too few run when it is injected. A scale that does not finish within 300 seconds, for example because no node has room, now adds a message to the run instead of passing silently.

## No random treatment order

**Now documented in:** [Experiments](../experiments.md#running-an-experiment)

`--randomize` is gone. It shuffled the treatments of every run before the runner built them, so two runs of the same spec applied them in a different order. `ExperimentRunner` loses `random_treatment_order` and `Engine.run` its `randomize` argument. The main parser no longer accepts abbreviated options, so `--randomize` stops with an error instead of matching `--randomize-variants`.

**Why.** With stages, waits and durations, the order of the treatments is the experiment: shuffling it moved each `wait` with its entry, mixed setup and load treatments and changed what ran on top of what. A run should do what its spec says, so that repeated runs of a variant are comparable. `--randomize-variants` stays, it changes the order of whole runs, not what a run does.

**What this breaks.** `oxn <spec> --randomize` fails. Write the orders to compare as levels of a matrix instead. An abbreviated option, such as `--rep` for `--report`, fails too.

## Packages by what a treatment changes

**Now documented in:** [Architecture](../architecture.md#packages), [Experiments](../experiments.md#built-in-treatments)

| Package | Treatments |
|---|---|
| `oxn/treatments/fault/` | `delay`, `kubernetes_loss`, `kubernetes_corrupt` with their base `netem.py`, `kubernetes_kill`, and the unimplemented stubs in `planned.py` |
| `oxn/treatments/workload/` | `scale_deployment`, `deployment_resources`, `deployment_image`, `security_context_kubernetes` |
| `oxn/treatments/telemetry/` | `kube_probl`, `kubernetes_otel_metrics_interval`, `kubernetes_prometheus_interval` |
| `oxn/treatments/empty.py` | `empty`, `empty_kubernetes` |

The modules are moved with `git mv`, so their history follows them. Actions and class names stay. `registry.py` and `kubernetes.py` stay at the top of the package.

**Why.** Once the stage is in the spec, the old packages no longer say anything true about a treatment. What a treatment changes is what someone looking for one wants to know, and it tells a new treatment where it belongs.

**What this breaks.** Imports from `oxn.treatments.runtime` and `oxn.treatments.compile_time` fail. Import from the new packages.

## Shipped specs

The `empty` and `delay` entries of every spec in `experiments/` move `duration` out of `params`. Every former compile-time treatment gets `stage: setup`, also in the commented examples of `test.yml`. The runs do the same as before.

## Tests

`oxn/tests/unit/test_runner.py` checks that:

- every registered treatment subclasses `Treatment` and has its action,
- every built-in treatment except `empty` and `empty_kubernetes` is in exactly one of `fault`, `workload` and `telemetry`,
- setup treatments are injected in spec order and stay in place,
- load treatments wait, run for their duration and start one after another, and ones without a duration stay,
- `clean_treatments` cleans what is still in place, the last one injected first, setup treatments included,
- `on_change` fires when a load treatment starts and ends.

> **Note:** Since [change 39](39-setup-treatments-outlast-the-load.md), the engine cleans the setup treatments only after Locust stopped.

`test_command_line.py` checks that `--randomize` is rejected and not read as `--randomize-variants`.

`oxn/tests/unit/test_orchestrator_interface.py` checks that `scale` waits for the rollout, that `scale_deployment` scales back to the replicas before and does nothing on clean if it could not read them, and that `kubernetes_kill` only needs the deployment to exist before the load, picks running pods when it is injected, also after the pods changed, and kills none if too few run.

`test_treatment_params.py` checks the new fields, their errors, a setup treatment with `wait` or `duration`, and the message for `duration` in `params`. The other tests use the new fields, methods and packages. `python -m pytest oxn/tests/unit` reports 302 passing tests.

## Known limitations

| Limitation | Status |
|---|---|
| Two load treatments with a `duration` cannot overlap. A treatment can only run on top of earlier ones without a `duration`, which stay until the load ends. | Open |
| `scale_deployment` waits at most 300 seconds for its replicas, like `deployment_image` and `deployment_resources`, and the timeout is fixed. | Open |
| `kubernetes_kill` does not wait for the deployment to replace the killed pods, neither on inject nor on clean. | Open, as before this change |
| A former compile-time treatment in an old spec without `stage: setup` silently runs during the load. | By design, both are valid specs |
| `kube_probl`, `kubernetes_otel_metrics_interval`, `kubernetes_prometheus_interval` and `security_context_kubernetes` keep their change on clean, so in the load stage their change outlives their `duration`. | Open, as before this change |
