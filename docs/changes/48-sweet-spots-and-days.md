# 48. Sweet spots and other days

**Compared to GOXN:** the trade-off of `slof ui` shows what every variant saves against a baseline and marks the sweet spots, and the carbon of runs can be weighed with another day of the intensity curve than the one they replayed. GOXN had neither costs nor a UI.

## Summary

The evaluation is to find the sweet spot: a configuration that saves much carbon for SLOs that get a little worse, or none. The trade-off of `slof ui` plotted absolute costs, so how much a variant saves against the baseline had to be read off two axis labels, and nothing named the point worth choosing. And an experiment that replays several days of the carbon intensity had to run every static variant once per day, though a static variant does the same on any day and only its carbon differs.

| | GOXN | After this change |
|---|---|---|
| Trade-off in the UI | None | Absolute, or what every variant saves against a chosen variant in percent, with the change in attainment |
| Sweet spots | | The knee of the front and the cheapest variant that meets the target, marked with stars |
| Carbon of another day | | `with_curve(day)` weighs every run that did not follow the bands with that day, and leaves out runs that followed another one. The UI picks the day for every tab |
| Which day a run replayed | | `replayed()` and `curves`, from `intensity.start` of the spec with the matrix resolved |

## Savings and sweet spots

**Now documented in:** [Experiments: Exploring results in the browser](../experiments.md#exploring-results-in-the-browser)

The trade-off tab has a "compared to" choice, by default the first variant that ran, which is the baseline in most specs. The x axis then is the cost a variant saves against it in percent, from its mean cost, with bars from the lowest and highest cost of its runs. A dotted line marks the baseline at 0. The hover adds the change of the lowest attainment in points.

```{note}
[Change 49](49-one-source-for-figures.md) moves `tradeoff` and `knee` from `slof.ui.data` to `slof.views`.
```

`slof.ui.data.tradeoff` marks two sweet spots per panel:

- `cheapest_met`: the cheapest variant whose lowest attainment reaches the objective's target. It keeps the SLO as written for the least cost.
- `knee`: on the front of the objective against the cost, the point that keeps the largest share of the front's range of attainment for the smallest share of its range of cost. Both ranges are scaled to 0..1, and the knee is where attainment exceeds cost the most. A front of fewer than 3 points, or one where no point lies above the line from its cheapest to its best point, has none.

Both get a star and a label. With `require_met`, both come from the variants that met every objective.

**Why.** The knee names "much less cost for a little less attainment" without a weight between the two, which any single score would need. The cheapest variant that meets the target is the answer if the SLO is to stay as written. Shown together, they say what loosening the SLO to the knee would save.

## Weighing with another day

**Now documented in:** [Experiments: Weighing with another day](../experiments.md#weighing-with-another-day)

`ExperimentResults.replayed()` gives every run with carbon records the curve it replayed and whether it followed it. The curve is `intensity.start` of the stored spec, named by its date for a start at midnight. A placeholder of the matrix in it is resolved from the run's factors, as `oxn` resolves it. `slof.evaluation.curves` repeats that small part, as `slof` does not import `oxn`. A run followed the curve if a band was applied in it and its `carbon.mode`, resolved the same way, is `follow`. A run in mode `fixed` gets its band applied once too, so the database alone cannot tell the two apart.

`with_curve(curve)` returns new results. A run that did not follow the bands gets, at each of its carbon records, the intensity of a run that replayed the curve at the same `trace_time`. Runs that followed another curve are left out. Every cost with `aggregate: carbon` and `intensity()` use it. `slof ui` has a choice of the curve next to the experiment, which every tab uses.

**Why.** Static runs no longer have to run once per day of the curve. In a spec where only the carbon-aware variants run per day, `with_curve` gives the full trade-off of every day.

## Known limitations

- `with_curve` assumes every run of the experiment replays its window the same way, with the same `replay_over`, `length` and `evaluate_every`, as one spec does.
- A curve is named by its start. Two variants that replay the same start from different files or columns count as one curve.
- The knee is a property of the points measured: one variant more or less can move it.
