# 49. One source for the figures

**Compared to GOXN:** the figures of `slof.plot` and the views of `slof ui` take the names, colors, timeline rows and trade-off of an experiment from one module, `slof.views`. GOXN had neither figures nor a UI.

## Summary

`slof.plot` (matplotlib) and `slof ui` (Plotly) each built what they show. The rows of the timelines, the y labels with the rate of a cost, the reference lines of the objectives and the Pareto front of a trade-off panel were written twice, and had started to differ: only `slof ui` marked the sweet spots and accepted a baseline. `slof ui` also took its colors from `slof.plot`, so the web app loaded matplotlib.

`slof.views` now holds all of it, without a plotting library. Both draw from it.

| | GOXN | After this change |
|---|---|---|
| Names and colors of variants | None | `slof.views`: `variant_label`, `level`, `default_hue`, `colors`, `legend` |
| A row of the timelines | None | `slof.views.series`, with its label and reference lines |
| The points of a trade-off panel | None | `slof.views.tradeoff`, with the front of the panel, the sweet spots and `attained_max` for the bars |
| Libraries `slof ui` loads | None | Dash and Plotly, not matplotlib |

## One module for both

**Now documented in:** [Experiments: Figures](../experiments.md#figures), [Architecture](../architecture.md)

`slof/views.py` takes an `ExperimentResults` and returns names, colors and frames:

- `variant_label`, `level`, `levels`, `default_hue`, `colors`, `legend` and `title`: how a variant is named and colored under a `hue`, and the entries of a legend. The palette constants `SERIES`, `OTHER`, `TEXT`, `TEXT_SECONDARY`, `GRID` and `REFERENCE` moved with them. `slof.plot` still exports the names notebooks import from it.
- `timeline_rows` and `series`: the rows of the timelines, and one row as a frame with `minutes`, its label and a `Reference` per objective. A row may name an SLI, an SLO or objective for its SLI, a cost or `intensity`, in both front ends.
- `knee` and `tradeoff`: one row per variant with its lowest, mean and highest attainment, its costs, the front of the panel and the sweet spots. `slof.plot.tradeoff` draws a panel from this frame, so its front is the one `slof ui` shows.

`slof.ui.data` keeps what only the web app needs: the experiment and run tables, the bands of the timelines, the refined objectives and the logs. `test_the_ui_and_views_import_without_matplotlib` checks that `slof.views` and `slof.ui.app` do not load matplotlib.

**Why.** Two copies of a view drift, and they had: the same experiment could show different points on the front in a notebook and in the browser. One copy keeps them the same and leaves the front ends only the drawing.

**What this breaks.** Code that imported `series`, `timeline_rows`, `tradeoff`, `knee`, `Series`, `Reference` or `INTENSITY` from `slof.ui.data` imports them from `slof.views`.

## Known limitations

- The figures of `slof.plot` do not mark the sweet spots or compare to a baseline, though the frame they draw has both.
