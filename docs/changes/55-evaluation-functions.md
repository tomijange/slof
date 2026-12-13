# 55. Evaluation functions

**Compared to GOXN:** `ExperimentResults` reads and caches the results of an experiment, and modules of functions compute the SLIs, attainment, costs and curves from them. GOXN had no evaluation of SLOs.

## Summary

After [change 51](51-smaller-modules.md), `ExperimentResults` still computed the SLIs, the attainment and its curves, the costs and the replayed curves in its own methods. It was the largest module of `slof`, and its methods mixed reading, caching and computing.

| | GOXN | After this change |
|---|---|---|
| `results.py` | None | 618 lines. Reads, caches and adds the key columns |
| Objectives, SLIs and attainment | None | `attainment.py`: `objectives_of`, `sli_of_run`, `sli_frame`, `attainment_frame` and `attainment_curve` |
| Costs of the runs | None | `costs.of_runs` and `costs.series_of_runs`, next to `aggregate` and `series` |
| Curve each run replayed | None | `curves.replayed_runs` |

## The evaluation

**Now documented in:** [Architecture: Evaluation](../architecture.md#evaluation)

The new functions take the runs and what `ExperimentResults` read, and return a frame with a `run` column. `ExperimentResults` puts the key columns in front with the merge it uses for every frame. The functions get the samples and the SLI data through callables, such as `self._samples`, so they read only what they need and the cache stays in one place.

The public API of `ExperimentResults` does not change. For four experiments of a local results file, every frame, the warnings and the results of `with_curve` had the same values and dtypes before and after.

**Why.** Each function can be read and tested on its own, without a database. `ExperimentResults` is the place to look for what is read and cached, the modules for how it is computed.

## Known limitations

- `results.py` is still the largest module of `slof`. It holds `load`, one documented method per frame, the reading and caching behind them, and `with_curve`.
- `with_curve` still builds its `Weighing` in the class.
