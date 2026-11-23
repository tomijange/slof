# 30. Deployment resources treatment

**Compared to GOXN:** the compile-time treatment `deployment_resources` changes the CPU and memory requests and limits of one container of a deployment, waits until every pod runs with them, and changes them back on clean. An experiment can compare resource allocations of a service, for example how latency and energy change with a lower CPU limit.

```{note}
Since [change 31](31-treatment-stages.md), `deployment_resources` is in `oxn/treatments/workload/` and runs before the load only with `stage: setup`. In the load stage, it changes the deployment while the load runs.
```

## Summary

In GOXN, every service runs with the requests and limits its chart sets. To compare allocations, the chart values have to be changed by hand for each run. This change adds a treatment for it and the orchestrator methods it needs.

| | GOXN | After this change |
|---|---|---|
| Changing the resources of a service | Edit the chart values by hand, one spec per allocation | `deployment_resources`, so a matrix level can select the allocation |
| Orchestrator methods | No resource methods | `get_resources` and `set_resources` in the `Orchestrator` interface, with `ContainerResources` |
| Checks | None, Kubernetes rejects a request above its limit when the pods are patched | Quantity format and requests within limits are checked while the spec is parsed |

## The treatment

**Now documented in:** [Experiments](../experiments.md#parameters)

`DeploymentResourcesTreatment` in `oxn/treatments/compile_time/deployment_resources.py` has the action `deployment_resources`. Its params extend `PodSelectorParams`:

| Param | Format | Default |
|---|---|---|
| `namespace`, `label_selector`, `label` | The deployment, as for the other treatments | |
| `requests` | `{cpu: ..., memory: ...}`, at least one of the two | Requests stay as the chart sets them |
| `limits` | Same as `requests` | Limits stay as the chart sets them |
| `container` | Name of a container of the deployment | The first container of the pod template |

At least one of `requests` and `limits` is needed. CPU is a number of cores or millicores, like `2`, `0.5` or `500m`. Memory is a number of bytes with an optional suffix, like `256Mi`, `1Gi` or `500M`. Numbers without quotes work for both.

`inject` reads the requests and limits of the container and sets the ones of the params on top. Resources the params leave out keep their values, so a treatment that only sets `limits.cpu` keeps the memory limit of the chart. `clean` sets the values it read, and removes the ones the container did not have before. If `inject` changed nothing, `clean` changes nothing. Errors of the orchestrator go to the treatment's messages, as in `deployment_image`. The treatment only uses the interface, so it works with any orchestrator.

```yaml
matrix:
  size:
    small: { cpu: 250m, memory: 128Mi }
    large: { cpu: 2, memory: 1Gi }
experiment:
  treatments:
    - recommendation_resources:
        action: deployment_resources
        params:
          namespace: system-under-evaluation
          label_selector: app.kubernetes.io/name
          label: recommendation
          requests: { cpu: "${{ size.cpu }}", memory: "${{ size.memory }}" }
          limits: { cpu: "${{ size.cpu }}", memory: "${{ size.memory }}" }
```

`TreatmentRegistry` lists the treatment, and `schema.json` has its params.

**Why.** As for `deployment_image`, a compile-time treatment runs after the deploy and before the load, so every variant deploys the same chart with the same values and the allocation is one place in the spec. Keeping the values the params leave out means a spec only names what it compares. Restoring the exact values from before, including removing added ones, leaves the deployment as the chart made it for a later treatment or `--keep-sue`.

## Checks

**Now documented in:** [Experiments](../experiments.md#parameters)

The params model checks the values while the spec is parsed, so a bad spec fails before anything is deployed:

- CPU and memory have to match the Kubernetes quantity format.
- Memory with the suffix `m` is rejected. Kubernetes reads `256m` as 0.256 bytes, which is almost always a typo for `256Mi`.
- A request above its limit in the params is rejected, because Kubernetes rejects it too.

A limit can also come from the chart, which the spec check does not see. `inject` therefore checks the combined values again. If a request would be above a limit, it changes nothing and adds a message to the run that says which values clash.

**Why.** Kubernetes only rejects bad quantities when the deployment is patched, after the deploy, and a wrong unit for memory is accepted and kills the container on start. Both would cost a full deploy to find.

## Orchestrator methods

```{note}
Since [change 32](32-carbon-autoscale.md#treatments-wait-for-their-changes), `set_resources` returns right after the patch, and `deployment_resources` waits with `wait_for_rollout`.
```

**Now documented in:** [Architecture](../architecture.md#orchestrators)

`ContainerResources` in `oxn/models/workload.py` holds the `requests` and `limits` of a container, by resource name. The `Orchestrator` interface gets two workload methods:

| Method | Does |
|---|---|
| `get_resources(workload, container=None)` | Returns the requests and limits of a container, by default the main container |
| `set_resources(workload, resources, container=None)` | Sets exactly these requests and limits and waits until every copy of the workload runs with them |

`KubernetesOrchestrator.set_resources` sends a strategic merge patch with only the name and resources of the container, so the steering sidecar and other containers stay as they are. The patch merges the `requests` and `limits` maps, so resources the new values leave out are sent as `null`, which removes them. If there is nothing to set, it sends no patch. It then waits with `_wait_until_rollout_done`, see [change 27](27-deployment-image-treatment.md#orchestrator-methods). The error after its timeout now also names requests that no node has room for and a memory limit the container exceeds.

**Why.** `set_resources` sets exact values instead of merging, so `clean` can restore the state from before with the same method. Resources other than CPU and memory, such as `ephemeral-storage`, pass through unchanged.

**What this breaks.** Other implementations of `Orchestrator` have to implement `get_resources` and `set_resources`.

## Tests

`oxn/tests/unit/test_orchestrator_interface.py` checks that:

- the treatment sets the params on top of the values from before, keeps other resources, and sets the old values back, through the interface only,
- it changes nothing if a request would be above a limit of the chart,
- `clean` does nothing if the resources could not be read,
- `get_resources` reads the main container or a named one and rejects unknown names,
- `set_resources` patches only the named container, removes values left out and waits for the rollout,
- `set_resources` sends no patch when there is nothing to set.

`test_treatment_params.py` checks the quantity formats, numbers without quotes, `256m` memory, empty `requests`, a missing `requests` and `limits`, and requests above limits. `test_runner.py` lists `deployment_resources` as compile-time. `python -m pytest oxn/tests/unit` reports 292 passing tests.

## Known limitations

| Limitation | Status |
|---|---|
| Only CPU and memory. Other resources, such as `ephemeral-storage` or GPUs, keep their values. | Open |
| Only one container per treatment. Changing two needs two treatments, which roll out one after the other. | Open |
| Changing the resources replaces the pods. Kubernetes can resize running pods in place, which this treatment does not use. | By design, it runs before the load |
| Requests that no node has room for, or a memory limit the service exceeds on start, are only noticed when the rollout times out after 300 seconds. | Open |
| A `LimitRange` or `ResourceQuota` in the namespace can reject the values. The error of the API server goes to the treatment's messages. | Open |
| Quantities with exponents, like `1e3`, are rejected. | Open |
