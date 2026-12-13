# 46. Costs from a gauge of power

**Compared to GOXN:** a cost of the evaluation can integrate a gauge over time, such as a power in watts, into energy and carbon. GOXN had no costs.

## Summary

Kepler splits only the active power of a node among its pods, by their CPU time. The idle power of the node, which it draws for being on at all, belongs to no pod. So the energy of the SUE follows the CPU-seconds of its work, and treatments that change only what the SUE reserves, such as CPU limits or replicas, cannot lower it. Cloud tenants pay for what they reserve, and an operator powers the capacity it reserves. A cost that charges the SUE a share of the idle power by its reservation shows that. Such a share is a gauge, idle watts times a ratio, and PromQL cannot turn a gauge into a counter. Costs only took counters for `increase` and `carbon`. With `gauge: true` they integrate the gauge instead.

| | GOXN | After this change |
|---|---|---|
| Costs | None | `increase`, `carbon` and `mean` of a query or response |
| `increase` and `carbon` | | Of a counter, or with `gauge: true` of a gauge of a rate per second, integrated over time |
| Energy of reserved capacity | | A cost of a power gauge, such as the node's idle watts times the SUE's share of its CPU |

## Gauge costs

**Now documented in:** [Experiments: Evaluation](../experiments.md#evaluation)

`gauge: true` on a cost with `aggregate: increase` or `carbon` reads its query as a rate per second. `gauge_steps` gives each step between two samples the mean of the samples times the step's seconds, summed over the series, in the frame `counter_steps` returns. The step from the last sample before the window counts for its part inside. So `carbon` weighs each step with the intensity in force at its middle, as for a counter. `cost_series` returns the gauge's values as the rate. `gauge` with `mean` is rejected, because `mean` already takes a gauge.

**Why.** A recording rule could integrate the gauge in Prometheus, but it would have to exist on the cluster before the run. A gauge in the spec needs nothing deployed.

## Known limitations

- The integral is only as fine as the `step` of the evaluation section, 30 s by default. A reservation that changes between two samples is interpolated linearly.
- A sample missing inside the window bridges the gap with the mean of the samples around it.
