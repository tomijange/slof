# 36. SLOs and evaluation

**Compared to GOXN:** a spec can name its SLOs as OpenSLO v1 files. `oxn` records the queries of their SLIs and stores the files with the experiment. `slof evaluate` evaluates every run against them and against costs such as energy and carbon, and derives optimized SLOs: the tightest objectives each variant met, for the variants on the Pareto front of objectives against costs. GOXN had no notion of SLOs. Its evaluation was a Welch t-test per treatment and response.

## Summary

[Change 34](34-sqlite-results.md) moved evaluation out of `oxn` and left it to separate code. Each evaluation was a script with the SLOs written into it as response names and thresholds. Now the SLOs are data: OpenSLO documents that the spec references and the database keeps. The `slof` package evaluates them, and the result is again OpenSLO, so a variant's SLOs can be used outside SLOF.

| | GOXN | After this change |
|---|---|---|
| SLOs | None | OpenSLO v1 files in `experiment.slos`, checked while the spec is parsed |
| Recording SLIs | By hand, as responses | `oxn` adds a response `sli:<sli>:<role>` for every query of an SLI |
| What the database keeps | `store.h5`, no spec | The spec, and since this change the OpenSLO files in `slo_document` |
| Evaluation | A Welch t-test per treatment and response in the report | `slof evaluate`: attainment per run and objective by budgeting method, costs, optimized objectives per variant, Pareto front |
| Costs | None | `experiment.evaluation.costs`: counter increase, gauge mean or carbon, each with its own query or a response of the spec |
| Result | `reports/report_<timestamp>.yaml` | `report.md`, CSV files and `optimized/<variant>/slos.yaml` per variant on the front |
| Commands | `oxn` | `oxn` and `slof` |

## OpenSLO models

**Now documented in:** [Experiments: SLOs](../experiments.md#slos)

`slof/openslo.py` holds pydantic models of the OpenSLO v1 kinds `SLO`, `SLI`, `DataSource` and `Service`, camelCase in YAML as OpenSLO writes it. They check the rules of v1: exactly one of `indicator` and `indicatorRef`, of `thresholdMetric` and `ratioMetric`, and of `target` and `targetPercent`, `op` and `value` only with a threshold metric, the time slice fields per budgeting method, names after RFC 1123, duration shorthands and one `timeWindow`. `SloSet` loads multi-document files, resolves `indicatorRef` and `metricSourceRef`, and rejects names defined twice. `dump` writes SLOs back as OpenSLO.

A metric source has the type `Prometheus`. Its `spec` holds `query`, or `response` to name a recorded response instead, and `target` to pick a Prometheus of the spec. `response` and `target` are SLOF's own keys.

**Why.** OpenSLO is a vendor-neutral format for SLOs, so SLOs written for SLOF can come from and go to other tools. The models live in `slof`, so the evaluation reads them without `oxn`, and `oxn` imports them to check a spec.

## The slos section

**Now documented in:** [Experiments: SLOs](../experiments.md#slos), [Architecture: startup](../architecture.md#startup)

`experiment.slos` names the files, relative to the spec, and the `step`, `left_window` and `right_window` of the responses `oxn` adds for them. A validator of `Experiment` loads the files and appends a `MetricResponseDescription` per query of an SLI, named `sli:<sli>:<role>`. The observer, the database, the live dashboard and `--time-factor` treat them like any other metric response. An SLI that names a `response` of the spec adds nothing. The target comes from the metric source, its `DataSource`, or the only Prometheus of `services`. The engine stores the text of every file in the new table `slo_document`.

**Why.** Recording the SLIs as ordinary responses needs no change to the run. Storing the files means the evaluation works from the database alone, after the SUE and its Prometheus are gone.

## The evaluation section

**Now documented in:** [Experiments: the evaluation section](../experiments.md#the-evaluation-section)

`experiment.evaluation` sets the `window` of every run, the load-stage treatments or the whole load, and the `costs`. A cost carries its PromQL `query` and `target`, which `oxn` records as the response `cost:<name>` at the `step`, `left_window` and `right_window` of the section, like the queries of SLIs. Costs with the same query and target share one response. Instead of a query, a cost can name a metric `response` of the spec. It aggregates the samples: `increase` of a counter, `mean` of a gauge, or `carbon`, the increase of joules times the intensity in the run's treatment records. A step in which a counter dropped gets the rate of the steps around it, because Kepler's sum over pods drops whenever a pod goes away. The model is `EvaluationConfig` in `slof/evaluation/config.py`. `responses` is now optional: a spec needs it only for what neither an SLI nor a cost records.

**Why.** A cost is part of the evaluation, so it belongs next to it in the spec. With its query there, a cost does not need a response elsewhere in the spec that only exists for it.

## slof evaluate

**Now documented in:** [Experiments: evaluation](../experiments.md#evaluation), [Architecture: evaluation](../architecture.md#evaluation), [Getting started](../getting-started.md#evaluate-an-experiment)

The `slof` command, installed next to `oxn`, has two subcommands. Both read `oxn.sqlite` in the working directory, or the file given with `--db`, like `oxn` writes it. The default, `DEFAULT_DATABASE`, moves from `oxn/common/settings.py` to `slof/database.py`, so both commands share it and `connect()` without a path opens it. `slof experiments` lists the experiments and runs of a database. `slof evaluate` evaluates one experiment:

- **Attainment.** Every objective of every completed run, over its window, by the budgeting method: `Occurrences`, `Timeslices` or `RatioTimeslices`. Ratio SLIs count events, from counters or from rates times the step. Threshold SLIs compare every sample. `--time-factor` divides `timeSliceWindow` by the factor.
- **Optimized objectives.** Per variant, the `target` of a ratio SLI becomes the lowest attainment of its runs minus a margin, and the `value` of a threshold SLI becomes the tightest threshold every run meets at the written target.
- **Front.** The variants that no other variant beats on every objective and cost at once. `--require-met` keeps only the variants that met every objective as written.
- **Output.** `report.md`, `runs.csv`, `objectives.csv`, `variants.csv` and, per variant on the front, its SLOs with the optimized objectives and annotations that name the experiment, the factors, the attainment and the costs.

`--slos` and `--config` replace the stored files and section, so runs recorded before this change can be evaluated with SLIs that name their responses. The same evaluation is `slof.evaluation.evaluate` for notebooks.

> **Note:** [Change 40](40-evaluation-api.md) replaces `slof.evaluation.evaluate` with `slof.load`, renames the optimized objectives to refined ones, builds the front from the lowest attainment against the costs, and adds figures. The files are now `refined.csv` and `refined/<variant>/slos.yaml` instead of `objectives.csv` and `optimized/<variant>/slos.yaml`.

**Why.** An SLO is a trade-off: a stricter one costs more resources, energy and carbon. Running each configuration as a variant and deriving the SLOs it can promise turns that trade-off into a choice between a few OpenSLO files.

## Example spec

`experiments/recommendation_k8_slos.yml` runs the telemetry settings of `recommendation_k8_minimal.yml` with the SLOs in `experiments/slos/shop.yaml`, availability and p95 latency as the Locust users saw them, and energy and CPU as costs. Its SLIs and costs carry all its queries, so it has no `responses` section.

## Tests

`test_openslo.py` covers the rules of v1, references, data sources, rejected kinds and writing an SLO back. `test_slo_spec.py` covers the derived responses, their targets and windows under `--time-factor`, reserved names, SLIs that name responses, costs with queries, shared and with targets, and costs of unknown responses. `test_slo_evaluation.py` covers counter resets, the budgeting methods, costs with and without intensity, the optimized targets and thresholds, the front, and `slof evaluate` and `slof experiments` on a database built with the models.

## Known limitations

| Limitation | Status |
|---|---|
| Composite SLOs, alert policies and metric sources other than Prometheus are rejected. OpenSLO v2alpha is not read. | Open |
| The `timeWindow` of an SLO is not used. Attainment is measured over a run, which is far shorter. | By design |
| A threshold SLI keeps its `target` and only its `value` is optimized, a ratio SLI only its `target`. | By design |
| The optimized objectives come from the lowest attainment of the runs and a fixed margin, not from a confidence interval. With one run per variant they say nothing about the spread. | Open |
| Ratio SLIs with `counter: false` assume that their queries return rates per second. | Open |
| `carbon` takes the intensity from treatment records only, or a constant. A static variant cannot be weighed with the curve of a treated one. | Resolved by [change 44](44-carbon-curve.md#the-carbon-section): `experiment.carbon` records the curve in every variant, `mode: fixed` for static ones |
| A sum over pods that includes a stale series of a pod from an earlier run, such as a Locust master, drops when that series goes stale. The step across the drop gets the rate around it, which hides the error instead of reporting it. | Open |
