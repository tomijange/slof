"""
The Dash app of slof ui: one page with tabs for the runs, their timelines, the trade-off and the refined SLOs

slof.ui.layout builds the page. The callbacks here only pick inputs and call slof.ui.data and slof.ui.figures, so
what they show is tested without a browser. The results of an experiment are loaded once, on first use, and kept for the life of the server.
"""

import functools
import threading
from typing import Any, Callable, Dict, List, Optional

import dash
import pandas as pd
from dash import Dash, Input, Output, State, html
from sqlalchemy import Engine

from slof import views
from slof.evaluation import DEFAULT_MARGIN, ExperimentResults, load
from slof.evaluation.data import EvaluationError, latest_experiment
from slof.openslo import OpenSloError
from slof.ui import data, figures, layout
from slof.ui.layout import NOTE, OWN, error_div, table

MOST_DEFAULT_VARIANTS = 2
"""How many variants the timelines show before the user picks some"""
MOST_TIMELINE_VARIANTS = 4
"""How many variants clicking points in the trade-off keeps in the timelines, the last ones clicked"""


class Results:
    """The results of the experiments of one database, loaded on first use. Callbacks may run in parallel"""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.lock = threading.RLock()
        """ExperimentResults caches what it computes, so one callback at a time uses them"""
        self._loaded: Dict[int, ExperimentResults] = {}
        self._weighed: Dict[tuple, ExperimentResults] = {}
        self._logs: Dict[int, pd.DataFrame] = {}

    def get(self, experiment: int, curve: Optional[str] = None) -> ExperimentResults:
        """The results of an experiment, with every run's carbon weighed with curve, or its own for None or OWN"""
        if experiment not in self._loaded:
            self._loaded[experiment] = load(self.engine, experiment)
        own = self._loaded[experiment]
        # a curve of the experiment picked before stays picked for a moment when another experiment is picked
        if curve in (None, OWN) or curve not in own.curves:
            return own
        if (experiment, curve) not in self._weighed:
            self._weighed[(experiment, curve)] = own.with_curve(curve)
        return self._weighed[(experiment, curve)]

    def logs(self, experiment: int) -> pd.DataFrame:
        if experiment not in self._logs:
            self._logs[experiment] = data.experiment_logs(self.engine, experiment)
        return self._logs[experiment]


def _guarded(on_error: Callable[[str], Any]) -> Callable:
    """Run a callback under the lock, and show EvaluationError and OpenSloError as messages instead of failing"""

    def decorate(callback: Callable) -> Callable:
        @functools.wraps(callback)
        def wrapper(self: "App", *args: Any) -> Any:
            with self.results.lock:
                try:
                    return callback(self, *args)
                except (EvaluationError, OpenSloError) as error:
                    return on_error(str(error))

        return wrapper

    return decorate


class App:
    """The Dash app on the results of one database"""

    def __init__(self, engine: Engine, experiment: Optional[int] = None, title: str = "") -> None:
        self.results = Results(engine)
        options = data.experiment_options(engine)
        if not options:
            raise EvaluationError("the database holds no experiment")
        chosen = experiment if experiment is not None else latest_experiment(engine)
        if chosen not in [option["value"] for option in options]:
            raise EvaluationError(f"no experiment {chosen} in the database")
        self.dash = Dash(__name__, title="SLOF results", suppress_callback_exceptions=False)
        self.dash.layout = layout.page(options, chosen, title)
        self._callbacks()

    # --- callbacks -----------------------------------------------------------------------------------------------------

    def _callbacks(self) -> None:
        app = self.dash
        app.callback(
            Output("curve", "options"),
            Output("curve", "value"),
            Input("experiment", "value"),
        )(self.select_curves)
        app.callback(
            Output("warnings", "children"),
            Output("runs", "children"),
            Output("variants", "options"),
            Output("variants", "value"),
            Output("rows", "options"),
            Output("rows", "value"),
            Output("objective", "options"),
            Output("objective", "value"),
            Output("cost", "options"),
            Output("cost", "value"),
            Output("facet", "options"),
            Output("facet", "value"),
            Output("refine-variant", "options"),
            Output("refine-variant", "value"),
            Output("log", "options"),
            Output("log", "value"),
            Output("baseline", "options"),
            Output("baseline", "value"),
            Input("experiment", "value"),
            Input("curve", "value"),
        )(self.select_experiment)
        app.callback(
            Output("timelines", "figure"),
            Input("experiment", "value"),
            Input("curve", "value"),
            Input("variants", "value"),
            Input("rows", "value"),
        )(self.timelines)
        app.callback(
            Output("tradeoff", "figure"),
            Input("experiment", "value"),
            Input("curve", "value"),
            Input("objective", "value"),
            Input("cost", "value"),
            Input("facet", "value"),
            Input("require-met", "value"),
            Input("baseline", "value"),
        )(self.tradeoff)
        app.callback(
            Output("variants", "value", allow_duplicate=True),
            Output("tabs", "value"),
            Input("tradeoff", "clickData"),
            State("variants", "value"),
            prevent_initial_call=True,
        )(self.pick_from_tradeoff)
        app.callback(
            Output("refined", "children"),
            Input("experiment", "value"),
            Input("curve", "value"),
            Input("front-only", "value"),
            Input("margin", "value"),
            Input("require-met", "value"),
        )(self.refined)
        app.callback(
            Output("download", "data"),
            Input("download-button", "n_clicks"),
            State("experiment", "value"),
            State("curve", "value"),
            State("refine-variant", "value"),
            State("margin", "value"),
            prevent_initial_call=True,
        )(self.download)
        app.callback(
            Output("log-count", "children"),
            Output("log-text", "children"),
            Input("experiment", "value"),
            Input("log", "value"),
            Input("log-pattern", "value"),
        )(self.log)

    def select_curves(self, experiment: int) -> tuple:
        """The curves the runs of an experiment replayed, to weigh every run's carbon with one of them"""
        own = {"label": "the curve each run replayed", "value": OWN}
        with self.results.lock:
            try:
                curves = self.results.get(experiment).curves
            except (EvaluationError, OpenSloError):
                return [own], OWN
        return [own] + [{"label": curve, "value": curve} for curve in curves], OWN

    def select_experiment(self, experiment: int, curve: Optional[str] = OWN) -> tuple:
        """Fill the runs tab and the choices of every other tab for an experiment and the curve its carbon uses"""
        with self.results.lock:
            runs = data.run_table(self.results.engine, experiment)
            log_options = data.log_options(self.results.logs(experiment))
            first_log = log_options[0]["value"] if log_options else None
            try:
                exp = self.results.get(experiment, curve)
            except (EvaluationError, OpenSloError) as error:
                nothing: tuple = ([], [], [], None, [], None, [], None, [], None)
                return (error_div(str(error)), table(runs), *nothing, log_options, first_log, [], None)
            warnings = [html.Li(warning) for warning in exp.warnings]
            evaluated = exp.runs[[column for column in exp.runs.columns if column not in ("start", "end")]]
            runs_tab = [
                html.H4(f"Runs evaluated over the {exp.config.window} window"),
                table(evaluated.assign(variant=evaluated["variant"].map(views.variant_label))),
                html.H4("Every run, failed ones included"),
                table(runs),
            ]
            variants = [{"label": views.variant_label(variant), "value": variant} for variant in exp.variants]
            rows = views.timeline_rows(exp)
            objectives = [{"label": f"{info.column}: {info.label}", "value": info.column} for info in exp.objectives]
            costs = list(exp.units)
            factors = [factor for factor in exp.factors if factor not in ("variant",)]
            front = exp.front() if exp.objectives else []
            refine_choice = front[0] if front else (exp.variants[0] if exp.variants else None)
            return (
                html.Ul(warnings, style=NOTE) if warnings else None,
                runs_tab,
                variants,
                exp.variants[:MOST_DEFAULT_VARIANTS],
                rows,
                rows,
                objectives,
                objectives[0]["value"] if objectives else None,
                costs,
                costs[0] if costs else None,
                factors,
                None,
                variants,
                refine_choice,
                log_options,
                first_log,
                variants,
                # the first variant to run is the baseline in most specs
                exp.variants[0] if exp.variants else None,
            )

    @_guarded(figures.empty)
    def timelines(
        self, experiment: int, curve: Optional[str], variants: Optional[List[str]], rows: Optional[List[str]]
    ) -> Any:
        return figures.timelines(self.results.get(experiment, curve), variants or [], rows or [])

    @_guarded(figures.empty)
    def tradeoff(
        self,
        experiment: int,
        curve: Optional[str],
        objective: Optional[str],
        cost: Optional[str],
        facet: Optional[str],
        met: List[str],
        baseline: Optional[str] = None,
    ) -> Any:
        exp = self.results.get(experiment, curve)
        if not exp.objectives:
            return figures.empty(f"Experiment {experiment} has no SLOs to trade off")
        if objective is None or cost is None:
            return figures.empty("Pick an objective and a cost")
        if baseline is not None and baseline not in exp.variants:
            baseline = None
        frame = views.tradeoff(exp, objective, cost, facet=facet, require_met="met" in (met or []), baseline=baseline)
        return figures.tradeoff(exp, frame, exp.objective(objective), cost, facet, baseline)

    def pick_from_tradeoff(self, click: Optional[dict], variants: Optional[List[str]]) -> tuple:
        """Add the variant of a clicked point to the timelines and show them"""
        return pick(click, variants)

    @_guarded(error_div)
    def refined(
        self, experiment: int, curve: Optional[str], front_only: List[str], margin: Optional[float], met: List[str]
    ) -> Any:
        exp = self.results.get(experiment, curve)
        if not exp.objectives:
            return error_div(f"Experiment {experiment} has no SLOs to refine")
        margin = DEFAULT_MARGIN if margin is None else float(margin)
        frame = data.refined(exp, margin, front_only="front" in (front_only or []), require_met="met" in (met or []))
        if frame.empty:
            return html.P("No variant to refine", style=NOTE)
        return table(frame)

    @_guarded(lambda message: None)
    def download(
        self, _clicks: int, experiment: int, curve: Optional[str], variant: Optional[str], margin: Optional[float]
    ) -> Any:
        if variant is None:
            return dash.no_update
        name, text = data.refined_file(
            self.results.get(experiment, curve), variant, DEFAULT_MARGIN if margin is None else float(margin)
        )
        return {"content": text, "filename": name, "type": "application/yaml"}

    @_guarded(lambda message: (message, ""))
    def log(self, experiment: int, index: Optional[int], pattern: Optional[str]) -> tuple:
        frame = self.results.logs(experiment)
        if frame.empty:
            return "No container logs stored for this experiment, see logs in the spec", ""
        if index is None:
            return "Pick a log", ""
        text, count = data.log_lines(frame, index, pattern or "")
        shown = min(count, data.MOST_LOG_LINES)
        return f"{count} lines{' match' if pattern else ''}, showing the last {shown}", text


def pick(click: Optional[dict], variants: Optional[List[str]]) -> tuple:
    """The timeline variants after clicking a point of the trade-off: the clicked one last, at most a few"""
    points = (click or {}).get("points") or []
    if not points or not points[0].get("customdata"):
        return dash.no_update, dash.no_update
    variant = points[0]["customdata"][0]
    chosen = [existing for existing in (variants or []) if existing != variant] + [variant]
    return chosen[-MOST_TIMELINE_VARIANTS:], "timelines"


def create(engine: Engine, experiment: Optional[int] = None, title: str = "") -> Dash:
    """The Dash app on the results of a database, opened with slof.connect, showing experiment or the latest"""
    return App(engine, experiment, title).dash
