# 52. Current results files only

**Compared to GOXN:** `slof` reads results files written by the current `oxn` only, and `slof ui` shades its timelines by the band of the carbon curve in place. GOXN had no results database, so it had nothing to stay compatible with.

## Summary

`slof` kept three ways of reading results files from older versions of `oxn`: a check for the table of OpenSLO files, a fallback that read the carbon intensity from treatment records, and a match on the text `no such table` for the container logs. The evaluations of those files are not kept, so the branches only made the code harder to follow. The shading of the bands in `slof ui` still read the bands from treatment records, which no treatment has written since [change 44](44-carbon-curve.md), so it was empty for every newer run.

| | GOXN | After this change |
|---|---|---|
| Results files without `slo_document` or `container_log` | None | Fail with the error of the database |
| Intensity of a run | None | From `carbon_record` only. A run without a carbon section has none, and a `carbon` cost uses its own `intensity` |
| Bands in the timelines of `slof ui` | None | The `band` of `carbon_record`, also for static variants, which show the band of the curve they replayed |
| `ExperimentResults.carbon()` | None | Every evaluation of `experiment.carbon` with keys, `t`, `trace_time`, `intensity`, `band` and `applied` |

## Older results files

**Now documented in:** [Experiments: Evaluation](../experiments.md#evaluation)

`stored_slo_texts` reads `slo_document` without checking for the table first, `intensity_records` reads only `carbon_record`, and `slof ui` calls `slof.logs` directly. JSON columns, such as the params of a treatment, are read as dicts, as [change 50](50-evaluation-results.md) describes.

**What this breaks.** Results files written before [change 44](44-carbon-curve.md) lose the intensity of their runs. `slof` opens files read-only and adds no tables, so `slof.load` fails on a file from before [change 36](36-slo-evaluation.md) without `slo_document`, and `slof ui` on one from before [change 42](42-container-logs.md) without `container_log`, unless a newer `oxn` has written to the file since, which adds the missing tables.

## Bands in the timelines

**Now documented in:** [Experiments: Exploring results in the browser](../experiments.md#exploring-results-in-the-browser)

`band_segments` takes the `band` of the first run of every variant from `ExperimentResults.carbon()`, the band in place after `min_hold` or of mode `fixed`. Every run of a spec with a carbon section has these records, so static variants get the shading as well.

**Why.** It tells which band the grid was in while a run's SLIs and costs changed, for carbon-aware and static variants alike.

## Known limitations

- A results file from an older `oxn` cannot be evaluated by this `slof`. Run the experiment again, or use the `slof` of its time.
