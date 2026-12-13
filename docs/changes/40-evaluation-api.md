# 40. Evaluation API and figures

**Compared to GOXN:** `slof.load` gives the results of an experiment as pandas frames keyed by run, variant, repetition and factors: the measured data, the SLIs over time, the attainment of every objective, the costs, the trade-off per variant and refined objectives. `slof.plot` draws the SLIs and costs over time, the trade-off between attainment and costs, and the attainment at every threshold. `slof evaluate` writes these as a report with figures. GOXN wrote a YAML report with a Welch t-test per treatment and response, and had no API to read results.

## Summary

[Change 36](36-slo-evaluation.md) added the evaluation as one function, `slof.evaluation.evaluate`. It read the data, judged the runs, optimized the objectives and built the front in one pass, and returned wide tables. A notebook could not get at the steps in between, such as the SLI of a run over time, and there were no figures. Evaluation scripts therefore read the samples themselves and redid what `slof` does inside. The thesis compares runs by their SLIs and costs over time and by the trade-off between SLO compliance and sustainability, and treats the SLOs as written as hypotheses to refine.

| | GOXN | After this change |
|---|---|---|
| Reading results | `store.h5` and the YAML report | `slof.load` and `slof.experiments`: frames that start with `run`, `variant`, `repetition` and one column per factor. Time series have `t`, the seconds since the start of the run's window |
| Measured data | By hand | `runs`, `responses()`, `samples()`, `spans()`, `treatments()`, `records()`, `intensity()`, `loadgen()` |
| SLOs | None | `objectives`, `sli()`, `attainment()`, `attainment_curve()` |
| Costs | None | `costs()`, `cost_series()` as rates, `units` |
| Trade-off | None | `summary()` per run or variant with `on_front`, `slof.pareto` for any frame |
| New SLOs | None | `refine()` and `refined_slos()`, which replace the optimized objectives |
| Figures | None | `slof.plot.timelines`, `tradeoff` and `attainment_curve`, colored and split by the factors of the matrix |
| `slof evaluate` | Not available | `report.md` with figures, `runs.csv`, `variants.csv`, `attainment.csv`, `refined.csv` and `refined/<variant>/slos.yaml` |

## Loading results

**Now documented in:** [Experiments: reading results](../experiments.md#reading-results), [Architecture: evaluation](../architecture.md#evaluation)

`slof.load(database, experiment, slos, config, window)` returns an `ExperimentResults` from `slof/evaluation/results.py`, the latest experiment without an id. Every method returns a frame whose first columns are the keys, so frames can be grouped by a factor, merged on `run` and plotted with any library. The results are read when first asked for and kept. An experiment without SLOs loads too: its measured data and costs work, and the methods that need SLOs say which files to give. `samples_of_runs` in `data.py` reads a response of all runs in one query.

**Why.** A notebook asks many small questions of the same runs: how a SLI moved in one run, which variant used the least energy, what a looser threshold would mean. One function that answers all of them at once answers none of them on its own. Tidy frames with the factors as columns let pandas, matplotlib and seaborn do what they already do well.

## SLOs, costs and the trade-off

**Now documented in:** [Experiments: evaluation](../experiments.md#evaluation), [Experiments: trade-off](../experiments.md#trade-off)

`sli(name)` is an SLI of every run over its window: the value of a `thresholdMetric`, the success ratio of a `ratioMetric`. Steps without events, such as the empty one at the start of a window, are left out. `attainment()` has one row per run and objective. An objective gets a column name, the name of its SLO, or `<slo>#<n>` for SLOs with several objectives. `cost_series(name)` is a cost as a rate over time, such as watts for joules.

`summary(by="variant")` has the mean, lowest and highest attainment of every objective and the mean, lowest and highest of every cost. `on_front` marks the variants no other variant beats with a higher lowest attainment on every objective and lower mean costs. Change 36 built the front from the optimized objectives instead. `slof.pareto(frame, maximize, minimize)` computes the front of any columns, for a panel of one objective and one cost.

`attainment_curve(objective)` computes the attainment of every run of a `thresholdMetric` at thresholds placed at quantiles of the measured values. Where the lowest curve of a variant crosses the target is the tightest threshold the variant meets.

**Why.** The front of change 36 compared optimized targets and thresholds, which are hard to explain and to plot. The lowest attainment against the cost is what a reader of the figure sees, and it holds the SLO in every run, not on average. The curve shows the evidence behind a refined threshold instead of only its value.

## Refined objectives

**Now documented in:** [Experiments: refined objectives](../experiments.md#refined-objectives)

`refine(margin)` and `refined_slos(variant, margin)` replace the optimized objectives and `optimized_slos` of change 36 with the same rules and annotations. "Refined" says what they are: candidates to rerun the experiment with, which `slof.load(..., slos=[...])` can judge another experiment against.

## Figures

**Now documented in:** [Experiments: figures](../experiments.md#figures)

`slof/plot.py` draws with matplotlib and returns the figure. `timelines` puts every SLI, cost and the intensity of the treatment records in a row, and the runs into columns, with the objectives as dashed lines, as the run-by-run comparison of the thesis does. `tradeoff` puts every variant at its mean cost and lowest attainment, one panel per objective and cost, with its runs as bars, the front filled and joined, and the target dashed. `attainment_curve` draws the curve of every run.

Colors follow `hue`, columns follow `columns`: the variant, a factor, factors, or a level per variant for groups the matrix does not name. `timelines` takes `variants` to draw only some. `style_axes` and `reference_line` give figures of your own the same look. Up to eight variants each get a color, and with more the factor with the fewest levels does, while the labels name the variants on the front. The eight colors are a fixed categorical order that stays apart for color-blind readers. `slof` imports matplotlib only when a figure is drawn.

**Why.** A matrix of two factors with seven and two levels gives fourteen variants. Fourteen colors cannot be told apart, but seven columns of two colors can, and they compare what the experiment varied.

## slof evaluate

**Now documented in:** [Experiments: evaluation](../experiments.md#evaluation), [Getting started](../getting-started.md#evaluate-an-experiment)

`slof evaluate` loads the experiment and writes `report.md`, `runs.csv`, `variants.csv`, `attainment.csv`, `refined.csv`, `timelines.png`, `tradeoff.png`, `curve-<objective>.png` for every objective of a `thresholdMetric`, and `refined/<variant>/slos.yaml` for every variant on the front. `--no-figures` leaves the figures out. The options of change 36 stay.

**What this breaks.** `slof.evaluation.evaluate`, `Evaluation` and `optimized_slos` are removed: use `slof.load` and its methods. The files `objectives.csv` and `optimized/<variant>/slos.yaml` are now `refined.csv` and `refined/<variant>/slos.yaml`, and the columns of `variants.csv` changed: factors are named by their axis without `factor.`, costs without `cost.`. The front may hold other variants than before, because it compares the lowest attainment instead of the optimized objectives.

## Tests

`test_slo_evaluation.py` builds a database with the models and checks the frames of `slof.load`: keys and `t`, SLIs by SLI and by SLO name, attainment, costs per run and over time, the summary and its front with and without `require_met`, refined targets and thresholds, the attainment curve, refined SLOs with their annotations, records and treatments, that all figures draw their panels, and that `slof evaluate` writes every file. `slof.pareto` is checked on a frame of its own.

## Known limitations

| Limitation | Status |
|---|---|
| Time series are aligned by the start of each run's window. Runs with windows of different length end at different `t`. | By design |
| `--time-factor` is not undone: `t` is on the timeline of the sped-up run. | Open |
| With many objectives and costs, most variants are on the front of `summary`, because each is best at something. The panels of `tradeoff` show the front of one objective and one cost. | By design |
| Only a `thresholdMetric` has an attainment curve. The threshold of a `ratioMetric` is part of its query. | By design |
| Saving the large figures of an experiment with many variants takes several seconds. | Open |
| The figures are static images. There is no interactive dashboard of the results. | Resolved by [slof ui](43-slof-ui.md) |
