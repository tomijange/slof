# 33. Time factor

**Compared to GOXN:** `--time-factor N` runs the timeline of every run N times faster than the spec says, for `oxn <spec>` and `oxn plan`. It is meant for development only. GOXN always runs a spec at the times it gives.

## Summary

A spec describes runs of an hour or more. To try a new spec, a treatment or a cluster, all of that time had to pass, or the spec had to be copied and shortened by hand. `--time-factor` divides the times on the timeline of a run by a factor after the spec is parsed. The spec file stays as written. The times of the SUE stay too, so a delay of 45 ms is still 45 ms.

The option is meant for development only: to check a spec, a treatment or a cluster quickly. The SUE does not run faster, so the results of a sped-up run are not comparable to those of a full run. A run with a factor logs a warning that says so.

| | GOXN | After this change |
|---|---|---|
| Length of a run | The times of the spec | The times of the spec divided by `--time-factor`, default 1 |
| Which times | | `loadgen.run_time`, `wait` and `duration` of treatments, `left_window` and `right_window` of responses, and times that treatment params plan steps by, such as `replay_over`, `evaluate_every` and `min_hold` of `carbon_autoscale` |
| Which times stay | | Times of the SUE such as `delay_time` or a metrics export interval, the `step` of responses, deployment timeouts, `--timeout` and the trace times of `carbon_autoscale` |
| Records | | `time_factor` in the report and in the metadata of every stored response |

## The option

**Now documented in:** [Experiments](../experiments.md#running-an-experiment)

`oxn <spec>` and `oxn plan <spec>` take `--time-factor FACTOR`, a number above 0. `load_variants` in `oxn/core/validation.py` takes `time_factor` and applies `speed_up` from `oxn/core/time_factor.py` to every variant after it is parsed. `speed_up` returns a copy of the spec with the times divided. `scale_time_string` in `oxn/common/utils.py` writes the result in whole microseconds with the largest units, so `1h` at factor 10 becomes `6m`. A time above 0 stays at least `1us`.

`oxn plan` adds the factor to its first line and shows the faster load times. `--print` still prints the specs as written. The engine logs a warning with the factor when it loads the spec, which says that the option is meant for development.

```text
$ oxn plan experiments/test.yml --time-factor 10
experiments/test.yml: no matrix, 1 run, 36s of load plus deployment and teardown, 10 times faster than the spec
```

**Why.** Most errors of a new spec show up in the first minutes: wrong labels, rollouts that time out, responses without data. A short run finds them without a second spec that can drift from the first. Dividing every time on the timeline by the same factor keeps the run in shape: treatments start at the same share of the load, and the windows still cover them.

## Treatment params

> **Note:** Since [change 44](44-carbon-curve.md), the replay times are in `experiment.carbon`, which `--time-factor` speeds up, and the params of every band are sped up like `params`.

**Now documented in:** [Experiments](../experiments.md#steps-and-records-of-own-treatments)

`TreatmentParams` gets `sped_up(factor)`, which returns the params for a faster run. By default the params stay as they are, because most times in params belong to the SUE. `CarbonAutoscaleParams` divides `replay_over`, `evaluate_every` and `min_hold`, so the same window of the trace is replayed faster and the bands change at the same points of the trace.

**Why.** Only the treatment knows which of its times are on the timeline of the run.

## Records

**Now documented in:** [Experiments](../experiments.md#results)

```{note}
Since [change 34](34-sqlite-results.md), `time_factor` is a column of the `experiment` table in the database. There is no report and no metadata per response.
```

With a factor other than 1, the report has `time_factor` at the top. The metadata of every stored response has `time_factor`, 1 for a normal run. The experiment key does not change, so runs with and without a factor share the key and the experiment hash.

**Why.** The times in the report and the store are real times. Without the factor, a short run cannot be told from a full one.

## Tests

`oxn/tests/unit/test_time_factor.py` covers `scale_time_string`, `speed_up` on the timeline and on the params of `delay` and `carbon_autoscale`, and the option.

## Known limitations

| Limitation | Status |
|---|---|
| The SUE does not run faster. Rollouts, restarts, warm-up and the scrape interval take as long as before, so at a high factor they fill a larger share of the run, and a step of `carbon_autoscale` can start late. | By design |
| The `step` of responses stays, so a short run has fewer samples per response. | Open |
| Runs with a factor share the experiment key with full runs. The evaluation has to filter by `time_factor` in the metadata. | Fixed in [change 34](34-sqlite-results.md#identifiers): every call of `oxn` is its own experiment with its `time_factor` |
| Treatments of `--extend` keep their times unless they override `sped_up`. | By design |
