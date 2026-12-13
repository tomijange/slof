# 37. Carbon-aware bounds of a load-based autoscaler

**Compared to GOXN:** `carbon_autoscale` has a mode `hpa` in which every target gets a HorizontalPodAutoscaler that scales by CPU utilization, and the bands of the carbon intensity curve only set its `max_replicas`, as the carbon-aware KEDA operator does. GOXN could not scale along a carbon intensity curve at all. The orchestrator interface can read, set and remove the load-based autoscaler of a workload.

## Summary

[Change 32](32-carbon-autoscale.md) added `carbon_autoscale` as an open-loop scaler: the bands set fixed replicas, requests and limits, whatever the load. That keeps runs reproducible, but real carbon-aware scalers combine the intensity with load-based scaling. Azure's carbon-aware KEDA operator, for example, reads an intensity forecast and sets only the `maxReplicaCount` of a KEDA `ScaledObject`. KEDA's HorizontalPodAutoscaler then scales by load below that cap. A fixed band that runs too few replicas for the load breaks the SLOs, where a load-based scaler would add replicas up to the cap.

Mode `hpa` follows the operator's model without its dependencies. SLOF creates a plain HorizontalPodAutoscaler per target, and the planned band changes set its bounds. The curve, the replay, the steps and the records stay as in mode `replicas`.

| | GOXN | After this change |
|---|---|---|
| Carbon-aware scaling | Not possible | `carbon_autoscale` in mode `replicas`: fixed replicas, requests and limits per band, open loop. In mode `hpa`: a HorizontalPodAutoscaler per target by CPU utilization, with `max_replicas` per band |
| Load-based autoscalers | Not supported | `get_autoscaler`, `set_autoscaler` and `remove_autoscaler` on the orchestrator, HorizontalPodAutoscalers `autoscaling/v2` on Kubernetes |
| What a run of the same spec repeats | Not applicable | Mode `replicas`: the replicas and resources at every time. Mode `hpa`: the bounds at every time, while the replicas between them follow the load |

## Mode hpa

> **Note:** Since [change 44](44-carbon-curve.md), `max_replicas` goes in `settings` or a target, and each band of the treatment patches it.

**Now documented in:** [Experiments: Carbon-aware scaling](../experiments.md#carbon-aware-scaling)

> **Note:** [Change 41](41-hpa-pinned-limits.md) allows `limits` in a band whose `max_replicas` equals the target's `min_replicas`, and a step resizes the running pods for them. `requests` and `replicas` are still rejected.

`CarbonAutoscaleParams` has two new params:

| Param | What it is | Default |
|---|---|---|
| `mode` | `replicas` or `hpa` | `replicas` |
| `hpa.cpu_utilization` | The target mean CPU use of a target's pods in percent of their CPU request. Above 100 is allowed | Required in mode `hpa` |
| `hpa.min_replicas` | The fewest replicas of every target | 1 |
| `hpa.scale_down_stabilization` | How far back the autoscaler looks before it removes replicas, real time. `--time-factor` divides it like the other times | `5m`, the default of Kubernetes |

In mode `hpa`, a band and an override set `max_replicas` instead of `replicas`, `requests` and `limits`, and a target can set `min_replicas` of its own. The spec check requires `max_replicas` for every target in every band, at least the target's `min_replicas`. It rejects `replicas`, `requests` and `limits` in mode `hpa`, and `hpa`, `max_replicas` and `min_replicas` in mode `replicas`.

The treatment works as follows in mode `hpa`:

- **`preconditions`** fail if a target already has an autoscaler, which would fight over its replicas, or if its container has neither a CPU request nor a CPU limit. Kubernetes sets the request of a pod to its limit when only the limit is set, and the autoscaler measures utilization against the request.
- **A step** sets the autoscaler of every target to the bounds of the band and does not wait. The autoscaler applies a lower `max_replicas` at its next decision, about every 15 seconds. It applies a higher one when the load asks for more replicas.
- **`clean`** removes the autoscalers, then scales every target back to its replicas from before and waits for the rollouts.
- **Records** have `replicas` empty, and `min_replicas` and `max_replicas` set. `ready_at` is when the autoscaler got its bounds. The replicas the autoscaler ran are not in the records. Record them with a response, for example `kube_horizontalpodautoscaler_status_current_replicas` of kube-state-metrics.

**Why.** The bounds follow the curve at planned times, so the carbon-aware part stays reproducible and comparable across policies. Only the load-based part varies between runs, as it would in production. Building the autoscaler in SLOF instead of installing KEDA and the operator keeps the replay faster than real time: the operator reads intensities in whole minutes and decides on clock boundaries, so it cannot replay an hour in 15 seconds as `--time-factor 10` does. It keeps the records of every step, and it needs no further components in the cluster. The operator's v0.2.0 dates from 2023 and targets older Kubernetes and KEDA versions.

**What this breaks.** Nothing. Specs without `mode` run in mode `replicas` as before. Records of mode `replicas` get the columns `min_replicas` and `max_replicas`, both empty.

## Autoscalers in the orchestrator

**Now documented in:** [Architecture](../architecture.md)

`Orchestrator` has three new methods, and `AutoscalerSettings` in `oxn/models/workload.py` holds `min_replicas`, `max_replicas`, `cpu_utilization` and `scale_down_stabilization`:

| Method | On Kubernetes |
|---|---|
| `get_autoscaler(workload)` | The first HorizontalPodAutoscaler in the namespace whose `scaleTargetRef` is the deployment, or None |
| `set_autoscaler(workload, settings)` | Creates a HorizontalPodAutoscaler `autoscaling/v2` named after the deployment and labelled `app.kubernetes.io/managed-by: oxn`, or replaces it. It scales by the CPU utilization of the pods, and sets `behavior.scaleDown.stabilizationWindowSeconds` when the settings have one. Refuses if another HorizontalPodAutoscaler scales the deployment |
| `remove_autoscaler(workload)` | Deletes the HorizontalPodAutoscaler `set_autoscaler` created. Leaves others alone |

Like the other methods that change a workload, `set_autoscaler` returns right away.

## Tests

`test_carbon_autoscale.py` covers the checks of mode `hpa`, the bounds of targets and overrides, steps that set every autoscaler without waiting, clean, the preconditions, a failing target and the records. `test_orchestrator_interface.py` covers creating, replacing, reading and removing a HorizontalPodAutoscaler, and leaving one of another owner alone. `test_time_factor.py` covers the faster stabilization window.

## Known limitations

| Limitation | Status |
|---|---|
| The HorizontalPodAutoscaler needs the resource metrics API, usually metrics-server. Without it the autoscaler never scales, and `preconditions` do not check for it. | Open |
| The autoscaler scales by CPU utilization only. Other metrics, KEDA scalers and scale-up behavior are not supported. | Open |
| The replicas the autoscaler ran are not in the records of the treatment, only in responses of the spec. | Open |
| Extra replicas of a gRPC service may get no requests: gRPC clients keep one HTTP/2 connection, which a ClusterIP service does not balance. | By design of Kubernetes services |
| The scale-down stabilization is in real time and scaled by `--time-factor`, but the autoscaler still decides about every 15 seconds and the metrics lag, so a sped-up run scales relatively later. | By design, `--time-factor` is for development |
