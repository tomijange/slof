# 41. Limits in pinned bands of mode hpa

**Compared to GOXN:** `carbon_autoscale` in mode `hpa` can set CPU and memory limits in a band whose `max_replicas` equals the target's `min_replicas`, and resizes the running pods in place for it. So a carbon-aware autoscaler can run a service below one full replica in the dirtiest hours. GOXN could not scale along a carbon intensity curve at all.

## Summary

[Change 37](37-carbon-hpa.md) let the bands of mode `hpa` set only `max_replicas`. The fewest replicas a target can have is one, so the dirtiest band of a policy could at most pin every service to one replica with the resources of the static deployment. A static deployment with one replica per service then runs as little as the carbon-aware one in its dirtiest band, and the carbon-aware variant never uses less than the static one. Mode `replicas` can go below that by tightening the limits, as the policy of the shop's evaluation does in its dirtiest band. Mode `hpa` could not, so the two modes were not compared at the same floor.

| | GOXN | After this change |
|---|---|---|
| What a band sets in mode `hpa` | Not possible | `max_replicas`, and `limits` in a band where `max_replicas` equals the target's `min_replicas` |
| What a step does in mode `hpa` | Not applicable | Sets the bounds of every autoscaler, then resizes the running pods to the limits of the band, or back to the ones from before |
| Lowest state of a policy | Not applicable | Mode `replicas` and mode `hpa` can both reach the fewest replicas with tighter limits |

## Pinned bands

> **Note:** Since [change 44](44-carbon-curve.md), a pinned band is a band of the treatment whose params set `max_replicas` equal to `min_replicas`, and the change of params resizes the pods.

**Now documented in:** [Experiments: Mode hpa](../experiments.md#mode-hpa)

A band, or a target's override of it, may set `limits` in mode `hpa` if its `max_replicas` equals the target's `min_replicas`. The autoscaler then has no room: it runs exactly that many replicas. The spec check rejects limits in any other band with a message that names the target and the band, and still rejects `replicas` and `requests` in mode `hpa`.

A step sets the bounds of every autoscaler first, then resizes the running pods of every target in place, as [change 38](38-in-place-resize.md) does in mode `replicas`. In a band with limits, the pods get them. In a band without, the pods get back the resources they had before the treatment. Pods that have the resources already are skipped, so a policy without limits resizes nothing. `ready_at` of a target is when its pods run with the resources. `clean` removes the autoscalers, scales back and resizes back, as before.

**Why.** A carbon-aware policy should be able to use less than the static deployment, or it can only cost more. The fewest replicas plus tighter limits is the floor that both modes can share. Limits only make sense when the autoscaler cannot scale: it measures the CPU use against the request, and starts new pods with the template's resources, which a step would have to chase. With `max_replicas` equal to `min_replicas`, it starts no new pod. Requests stay out, because the autoscaler measures the utilization against them, and changing them would move its target.

**What this breaks.** Nothing. Specs that were valid stay valid. Mode `hpa` with `requests` now fails with "mode hpa sets max_replicas and limits, not replicas or requests", where it said that it sets only `max_replicas`.

## Tests

`test_carbon_autoscale.py` checks that limits in a band that is not pinned and requests in any band are rejected, and that a step into a pinned band resizes the pods to its limits and the next step resizes them back.

## Known limitations

| Limitation | Status |
|---|---|
| A pod that Kubernetes replaces in a pinned band, for example after a failed liveness probe under tight limits, starts with the template's resources until the next step. | Open |
| A pinned band can only change limits, not requests. A limit below a request of the chart leaves the target's pods unchanged and adds a message to the run. | By design |
