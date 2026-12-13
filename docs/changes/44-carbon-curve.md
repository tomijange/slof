# 44. Carbon curve of the spec

**Compared to GOXN:** a spec can replay a carbon intensity curve with `experiment.carbon` and sort it into bands. Any treatment that can change its params in place follows it with one patch of its params per band, and a fixed mode holds one band while it still records the curve. GOXN had no carbon intensity and no treatment that changed during a run by an outside signal.

## Summary

Since [change 32](32-carbon-autoscale.md), the curve, the bands and the plan of band changes lived inside `carbon_autoscale`. No other treatment could follow the curve without copying that code, and a static variant had no curve at all, so the evaluation could not weigh its energy with the intensity a carbon-aware variant saw. The curve now belongs to the spec. Treatments get `bands` next to their `params`, and the runner gives them the params of each band when it changes. `carbon_autoscale` keeps its scaling and drops the curve and the policy.

| | GOXN | After this change |
|---|---|---|
| Carbon intensity | None | `experiment.carbon`: a curve from points or a CSV file, replayed over the run, with band bounds and `mode: follow` or `fixed` |
| Treatments that follow it | None | Any with `follows_carbon`, with `bands` next to `params`: one JSON merge patch of the params per band. Of the built-in ones, `carbon_autoscale` |
| Static variants | Not applicable | `mode: fixed` holds one band all run and records the same curve, so every variant has an intensity |
| Records | Not applicable | Every evaluation of the bands in the new `carbon_record` table. `carbon_autoscale` records what each target runs with per change |
| `carbon_autoscale` params | Not applicable | One state: `targets` as a mapping by label, `settings` for every target, `mode` and `hpa`. No `intensity`, `policy` or `overrides` |

## The carbon section

**Now documented in:** [Experiments: Carbon curve and bands](../experiments.md#carbon-curve-and-bands)

`experiment.carbon` takes `intensity`, `replay_over`, `evaluate_every` and `min_hold` as `carbon_autoscale` did, with the same checks while the spec is parsed. `bands` lists the upper bounds of the bands, so n bounds make n + 1 bands. The old policy put each bound on its band as `below`. The bounds are now one list, because several treatments share them.

`mode: follow` changes the band where the curve crosses a bound, as before. `mode: fixed` with `band: <index>` holds that band all run. It still plans every evaluation, with the band the intensity would want in `wanted_band`, so a fixed variant records the same intensity as a following one.

The model, `CarbonSchedule` in the new `oxn/models/carbon.py`, also holds the curve and the CSV reading, moved from `carbon_autoscale.py`.

**Why.** The curve is a condition of the experiment, like the load, not a part of one treatment. With it in the spec, a scaling treatment and a telemetry treatment can follow the same bands in one variant, and static variants can be compared with carbon-aware ones under the same intensity.

## Bands of a treatment

**Now documented in:** [Experiments: Carbon curve and bands](../experiments.md#carbon-curve-and-bands), [Experiments: Steps and records of own treatments](../experiments.md#steps-and-records-of-own-treatments)

A treatment entry takes `bands`, one entry per band of `carbon`. Each is a JSON merge patch (RFC 7386) of `params`: mappings merge, `null` removes a key, anything else replaces it. `merge_patch` in `oxn/common/utils.py` builds the params of every band before the spec model validates them, so a bad band fails before the deploy with its index in the error.

The spec model also checks that:

- the treatment can follow the curve, by `follows_carbon` of its class,
- the number of bands matches `carbon`,
- the treatment runs in the load stage without `wait` or `duration`, as the replay decides its time,
- the bands fit together, by the class method `check_bands` of the treatment.

`Treatment` gets `follows_carbon`, `change_params(params)`, which validates new params, calls `apply_params` and stores them, and `check_bands`. A treatment that follows the curve implements `apply_params`. `TreatmentRegistry.build` gives a treatment with bands the params of band 0.

**Why.** A patch per band keeps the bands short: a band names only what differs. Validating every band like `params` keeps the promise that a bad spec fails before anything is deployed.

## The replay

**Now documented in:** [Architecture: One experiment run](../architecture.md#one-experiment-run)

The runner starts the replay at the first load treatment with bands. It injects every treatment with bands with the params of the first band, gives each of them the params of the new band at every change, and cleans them after `replay_over`, the last one first. Load treatments before it run first, the others after the replay. Without a treatment with bands, the runner only records the curve from the start of the load stage.

```{note}
[Change 52](52-current-results-only.md) removes the fallback to treatment records. Runs from before this change have no intensity.
```

`ExperimentRunner.carbon_records()` returns one row per evaluation until the end of the load treatments. The engine stores them in the new `carbon_record` table (`CarbonRecord` in `slof/models.py`): `timestamp`, `trace_time`, `intensity`, `wanted_band`, `band`, `change` and `applied_at`. `intensity_records` in `slof/evaluation/data.py` reads them for the `carbon` cost, and falls back to the treatment records of runs from before this change.

`--time-factor` speeds up `replay_over`, `evaluate_every` and `min_hold` of `carbon`, and the params of every band like `params`.

## carbon_autoscale

**Now documented in:** [Experiments: Carbon-aware scaling](../experiments.md#carbon-aware-scaling), [Experiments: Mode hpa](../experiments.md#mode-hpa)

The params describe one state. `targets` is a mapping from label to what the target runs with on top of `settings`, which replaces both the shared band and the per-band `overrides`. A band patches `settings` for every target or one target by its label. `check_bands` rejects bands with other targets or another `mode` than band 0, because a band change only changes settings.

`inject` reads every target and applies the params, and `apply_params` applies those of the next band, in the same waves as the steps before: scale down, scale up, resize in place. In mode `hpa`, a change sets the bounds of every autoscaler and resizes pinned targets. `steps()` is gone.

Records have one row per change and target, with what the target runs with and `ready_at`. `intensity`, `band` and the other columns of the evaluation moved to `carbon_record`.

Without `bands`, `carbon_autoscale` applies its params once, like `deployment_resources` for several deployments, in either stage.

**What this breaks.** Specs with `carbon_autoscale` have to move `intensity`, `replay_over`, `evaluate_every` and `min_hold` to `experiment.carbon`, turn the `below` values of the policy into `carbon.bands`, write `targets` as a mapping, and put the policy into `bands`. A static variant that ran `carbon_autoscale` with one band becomes `mode: fixed`. Results from before the change still load, their intensity comes from the treatment records.

## Tests

`test_carbon.py` covers the curve and its file, the bounds, the evaluations with `min_hold` and mode `fixed`, `merge_patch`, the checks of `bands` in the spec, and the runner: band changes at their offsets for two treatments with bands, a fixed band, recording without such a treatment, and the carbon records until the end. `test_carbon_autoscale.py` covers the new params, `check_bands`, `inject` and `change_params` in both modes, `clean` and the records. `test_time_factor.py` speeds up `carbon` and the bands. `test_database.py` stores carbon records and reads the intensity from them and from older treatment records.

## Known limitations

| Limitation | Status |
|---|---|
| One curve per spec. Treatments cannot follow different curves or bounds. | By design |
| The treatments with bands change one after the other at a band change, so the last one changes later by the time the others take. | Open |
| Load treatments cannot run during the replay. A fault on top of a carbon-aware policy is not possible. | Open, as in [change 32](32-carbon-autoscale.md#known-limitations) |
| `oxn plan` does not list the planned band changes. | Open |
| `carbon_autoscale` resizes the running pods of every target at each change even when no band sets resources. The resize changes nothing then and is not waited for. | By design |
