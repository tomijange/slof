# 50. Evaluation results without side effects

**Compared to GOXN:** `slof.load` returns results whose warnings are the same whatever was read first, whose queries all live in `slof/evaluation/data.py`, and whose summary works for an experiment without evaluated runs. GOXN had no evaluation of SLOs.

## Summary

`ExperimentResults` had grown to 900 lines. It ran some queries itself and left others to `data.py`, with no rule for which went where. `warnings` was a list the cached computations appended to, so what it held depended on which frames had been read before: right after `slof.load`, it named no missing SLI or cost. `with_curve` built new results and then set their private fields. And `summary` raised a `KeyError` for an experiment whose runs had all failed, so the report, the figures and `slof ui` failed with it.

| | GOXN | After this change |
|---|---|---|
| Queries of the evaluation | None | All in `data.py`. `results.py` shapes frames only |
| `warnings` | None | A property that reads the SLIs and costs of every run, the same list whatever was read first |
| Results of `with_curve` | None | Built with a `Weighing`: the curve, the run that replayed it and the results they came from |
| Experiment without evaluated runs | None | Empty summaries, an empty front and empty trade-off panels |
| JSON columns read as text | None | Read as dicts, as the models declare them |

## Queries in one module

**Now documented in:** [Architecture](../architecture.md)

`responses`, `spans`, `treatments`, `records`, `loadgen`, `experiments` and `logs` call `responses_of_runs`, `spans_of_runs`, `treatments_of_runs`, `records_of_runs`, `loadgen_of_runs`, `experiment_rows` and `logs_of_experiment` in `data.py`. `experiment_rows` counts the runs of every experiment in one query instead of one per experiment. The params of treatments, the data of treatment records and the labels of samples are JSON columns that SQLAlchemy returns as dicts, so the code that parsed them from text is gone.

**Why.** One module that reads and one that shapes is easier to follow and to test. A new frame needs a query in `data.py` and its keys in `results.py`.

## Warnings

**Now documented in:** [Experiments: Evaluation](../experiments.md#evaluation)

`warnings` is a property. The notes known when the results are built come first: a time factor, skipped runs, a single run per variant, the curve of `with_curve`. Then every run without samples for an SLI of the objectives, and every run without a cost, in the order of the runs. Reading them reads the SLIs and costs of every run. The report and the CLI read those anyway. The runs tab of `slof ui` now reads them when an experiment is opened, about 1.5 s for 14 runs, and the other tabs reuse them.

**Why.** What the report, the CLI, the runs tab and a notebook listed depended on what each had read before. The runs tab, which shows the warnings first, named no missing SLI or cost. Results should not depend on the order of the calls.

**What this breaks.** `warnings` can no longer be appended to.

## with_curve

**Now documented in:** [Experiments: Weighing with another day](../experiments.md#weighing-with-another-day)

`ExperimentResults` takes an optional `Weighing` with the curve, the carbon records of the run that replayed it, the results it came from, and how many runs were weighed and left out. `with_curve` builds it and passes it in, and `curve` reads it. `with_curve(None)` and `with_curve` of another curve start from the results it came from, as before.

## Experiments without evaluated runs

`summary` gives every objective a column even when no run was evaluated, so `summary(by="variant")`, `front()`, `slof.views.tradeoff` and `slof.plot.tradeoff` give empty results instead of failing. The empty trade-off frame keeps its flags typed as bool.

## Known limitations

- Reading `warnings` reads the samples of every SLI and cost, which takes seconds for a large experiment if nothing read them before.
