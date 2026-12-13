# 43. slof ui

**Compared to GOXN:** `slof ui` serves a local web app to explore the results of an experiment: runs side by side, attainment against costs with the Pareto front, refined SLOs to download, and container logs. GOXN had no view of results beyond a YAML report with t-tests.

## Summary

`slof evaluate` writes a report with fixed figures, and `slof.load` gives every frame to a notebook. Neither lets someone pick two runs, compare them, see where a variant lands in the trade-off and take its refined SLOs to the next experiment without writing code. That loop, compare runs, trade off, refine and rerun, is what SLOF is for. `slof ui` shows it in the browser.

| | GOXN | After this change |
|---|---|---|
| Looking at results | A YAML report per run | `slof evaluate` and `slof.load`, and `slof ui` in the browser |
| Comparing runs | Not possible | Variants side by side, every SLI against its objectives, costs and carbon intensity, with the bands of a treatment shaded |
| Trade-off | Not possible | Attainment of a chosen objective against a chosen cost, the Pareto front, a panel per level of a factor, linked to the timelines |
| Refined SLOs | Not possible | A table per variant and a download of the OpenSLO file |
| Logs | Not stored | The stored container logs of every run, failed ones included, with a filter |

## The command

**Now documented in:** [Experiments: Exploring results in the browser](../experiments.md#exploring-results-in-the-browser)

`slof ui [--db FILE] [--experiment ID] [--host 127.0.0.1] [--port 8050]` takes `--db` like the other `slof` commands and opens the file read-only. It opens the latest experiment unless `--experiment` names one, and the page can switch between them. It serves on `127.0.0.1` by default, so only the machine it runs on reaches it.

Dash and Plotly are the `ui` extra of `setup.cfg`, `pip install -e '.[ui]'`. `slof` imports them only for `slof ui`, so the other commands and `slof.load` work without them, and `slof ui` without them says how to install them. `requirements-dev.txt` pins Dash, so ty and the tests cover the app.

**Why Dash.** The views have to be linked: clicking a variant in the trade-off shows it in the timelines. Dash does that with callbacks in Python on the frames `slof.load` already gives, without a JavaScript build or a second frontend to maintain. Its callbacks are plain functions that the tests call directly. A notebook could show the same frames, but not as one place to explore an experiment without writing code.

## The views

**Now documented in:** [Experiments: Exploring results in the browser](../experiments.md#exploring-results-in-the-browser), [Architecture: Packages](../architecture.md#packages)

The package `slof/ui/` has three modules. `data.py` shapes the frames of `slof.load`, `slof.logs` and `slof.experiments` for each view, without Dash or Plotly. `figures.py` draws the timelines and the trade-off with Plotly, in the colors of `slof.plot`. `app.py` lays out the tabs and wires the callbacks, which only pick inputs and call the other two. Like the rest of `slof`, it does not import `oxn`.

- **Runs**: the warnings of the experiment, the evaluated runs, and every run with status, phase and error.
```{note}
[Change 52](52-current-results-only.md) shades the timelines by the band of `carbon_record`. Since [change 44](44-carbon-curve.md), treatments no longer record a band, so the shading was empty for newer runs.
```

- **Timelines**: one column per chosen variant, one row per SLI, cost and the intensity. Every run is a line, the objectives are dashed lines, and the bands a treatment recorded shade the column.
- **Trade-off**: the lowest attainment of an objective against the mean of a cost per variant, as the front and the refined objectives use it. Filled points are on the front of every objective and cost, a line joins the front of the pair shown. A factor can split it into panels. Clicking a point adds its variant to the timelines and switches to them.
- **Refine**: `refine()` at a chosen margin, for the variants on the front or all, and a download of `refined_slos()` of a variant as the OpenSLO file `slof evaluate` writes.
- **Logs**: the container logs of `slof.logs`, failed runs included, the last 2000 lines matching a regular expression.

The results of an experiment are loaded on first use and kept while the server runs. Callbacks run one at a time on them, as `ExperimentResults` caches what it computes. An error of the evaluation, such as an unknown objective, shows as a message in the view.

## Fix to slof.logs

`slof.logs` gave the members of `RunStatus` as `status`, which compare equal to `"failed"` but print as `RunStatus.FAILED`. It now gives the values.

**What this breaks.** Nothing. `slof ui` is a new command, and the `ui` extra is optional.

## Tests

`test_slof_ui.py` builds the experiment of the evaluation tests, adds bands and a container log of a failed run, and checks the runs table with the failed run, the rows and objective lines of the timelines, band spans, the trade-off with its front and panels, the refined SLOs read back as OpenSLO, the log filter, the figures, the callbacks of the app with their error messages, the linked click, the download, and the command with `--db`, without Dash and without importing `oxn`.

## Known limitations

| Limitation | Status |
|---|---|
| An experiment is loaded once per server, so runs that oxn adds while `slof ui` runs only show after a restart. | Open |
| The timelines of many variants and rows take a few seconds, as costs are computed per request. | Open |
| The trade-off cannot split the variants by the day a treatment replayed when the day is only part of a level's name, as in `carbon_limits_2025-04-04`. | Open |
| It serves with the development server of Dash for one user on one machine, without a login. `--host` can expose it to a network. | By design |
| No figures are exported from the browser beyond Plotly's own PNG button. The report figures stay with `slof evaluate`. | By design |
