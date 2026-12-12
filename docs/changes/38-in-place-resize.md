# 38. In-place resize in carbon-aware scaling

**Compared to GOXN:** `carbon_autoscale` changes the requests and limits of the running pods in place, through their resize subresource, so a band change restarts no pod. GOXN could not scale along a carbon intensity curve, and it changed resources only in the pod template, which replaces every pod. The orchestrator can resize the running copies of a workload and wait for the resize.

## Summary

[Change 32](32-carbon-autoscale.md) changed resources by patching the pod template of each deployment, as `deployment_resources` does before the load. During the load, that rolls out new pods at every band change. A new pod starts cold. A Java service such as the demo's ad service needs its full CPU limit for about a minute after a start, and in static runs every failed request fell into that first minute. The carbon-aware variants that changed limits per band, and so restarted seven services at every band change, reached a success ratio of only 0.88 to 0.93. Kubernetes 1.35 resizes the CPU and memory of a running container without a restart, so a band change no longer has to replace pods.

| | GOXN | After this change |
|---|---|---|
| Resources during the load | Not possible | `carbon_autoscale` resizes the running pods in place. No pod restarts, the pod template keeps its resources |
| Resources before the load | Not possible | `deployment_resources` patches the pod template, as since [change 30](30-deployment-resources-treatment.md) |
| Order of a band change | Not applicable | Scale down, scale up, then resize the running pods, including the ones the scaling up started |
| Waiting for a resize | Not applicable | `wait_for_resize` waits until the kubelet applied the resources, and fails at once if the node cannot fit them |

## Resizing in place

**Now documented in:** [Experiments: Carbon-aware scaling](../experiments.md#carbon-aware-scaling)

A step of `carbon_autoscale` in mode `replicas` changes its targets in three waves: the targets that scale down, then the ones that scale up, then the resources of every target that a band gives resources. The third wave calls `resize_instances` on each target. Pods that already run with the resources are left alone, so a band that keeps a target's resources waits for nothing. The pods the scaling up just started run with the resources of the template, and the third wave resizes them too. `clean` uses the same waves to bring back the replicas from before and resizes every pod back to the resources of the template.

The spec and the records do not change. `ready_at` of a target is when its pods run with the new resources.

**Why.** A band change during the load should change what the band changes, the CPU a service may use, not restart the service. A restart adds cold starts, lost connections and failed requests to the effect of the policy, and makes a policy that changes resources look worse than one that changes replicas for reasons that have nothing to do with the resources. The template stays as the chart deployed it, which is also what `clean` returns to. Before the load, `deployment_resources` still patches the template: there, the change should hold for every pod the deployment ever starts, and the pods restart before the load anyway.

**What this breaks.** Specs stay valid. Clusters older than Kubernetes 1.33 have in-place resize off by default, and a band that changes resources there fails its resize, which adds a message to the run. Results of `carbon_autoscale` with resource changes from before this change are not comparable: those runs restarted pods at every band change.

## The orchestrator

**Now documented in:** [Architecture](../architecture.md)

| Method | On Kubernetes |
|---|---|
| `resize_instances(workload, resources, container)` | Patches the `resize` subresource of every running pod of the deployment that is not being deleted, with a strategic merge patch of the container's requests and limits. Pods whose container has the same quantities already, such as `1` and `1000m` CPU, are skipped. Returns how many pods it patched. A rejected resize, for example one that would change the QoS class, raises an `OrchestratorException` |
| `wait_for_resize(workload, reason)` | Polls the running pods every second until none has the condition `PodResizePending` or `PodResizeInProgress` and the CPU and memory in the status of every container equal its spec. Fails at once on `PodResizePending` with reason `Infeasible`, and after 300 seconds otherwise |

`set_resources` now also compares quantities, so `1000m` against `1` no longer patches the template and rolls out the pods.

## Tests

`test_carbon_autoscale.py` checks the order of the waves, that the resize follows the scaling up, that `clean` resizes back, and that targets whose pods have the resources already are not waited for. `test_orchestrator_interface.py` checks that only running pods without the resources are patched and the template is not, that a rejected resize names the pod, that waiting ends when the status has the resources, that an infeasible resize fails without waiting, and that `set_resources` skips the same quantities.

## Known limitations

| Limitation | Status |
|---|---|
| A pod that Kubernetes replaces during the replay, for example after its node fails, starts with the resources of the template until the next step that resizes it. | By design, the template is the state to return to |
| A resize cannot change the QoS class of a pod. A band cannot give equal requests and limits to a pod that had lower requests, or the other way round. | By design of Kubernetes |
| Containers whose `resizePolicy` asks for a restart on a resource change still restart. The demo's chart sets no `resizePolicy`, so nothing restarts. | Open |
| Lowering a memory limit below what a container uses is not applied until it uses less, and `wait_for_resize` waits for it up to 300 seconds. | Open |
