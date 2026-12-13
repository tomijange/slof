"""
The page of slof ui: the controls and the empty outputs of every tab, and the styles the callbacks render with

Every id here is an input or output of a callback in slof.ui.app. Nothing here reads results.
"""

import math
from typing import Any, Dict, List

import pandas as pd
from dash import dcc, html

from slof.evaluation import DEFAULT_MARGIN

OWN = "own"
"""The choice of the curve selector that weighs every run with the curve it replayed itself"""

PAGE = {"fontFamily": "system-ui, sans-serif", "maxWidth": "1500px", "margin": "0 auto", "padding": "0 16px"}
CONTROLS = {"display": "flex", "gap": "12px", "flexWrap": "wrap", "alignItems": "center", "margin": "12px 0"}
FIELD = {"minWidth": "260px", "flex": "1"}
NOTE = {"color": "#666666", "fontSize": "13px"}
ERROR = {"color": "#b00020", "margin": "12px 0"}
TABLE = {"borderCollapse": "collapse", "fontSize": "13px", "width": "100%"}
CELL = {"borderBottom": "1px solid #e6e6e6", "padding": "4px 8px", "textAlign": "left", "verticalAlign": "top"}
LOG = {"fontSize": "12px", "background": "#f7f7f7", "padding": "8px", "maxHeight": "70vh", "overflow": "auto"}


def _cell(value: Any) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def table(frame: pd.DataFrame) -> html.Table:
    """An HTML table of a frame, numbers with six significant digits"""
    header = html.Tr([html.Th(column, style=CELL) for column in frame.columns])
    rows = [html.Tr([html.Td(_cell(value), style=CELL) for value in row]) for row in frame.itertuples(index=False)]
    return html.Table([html.Thead(header), html.Tbody(rows)], style=TABLE)


def error_div(message: str) -> html.Div:
    return html.Div(message, style=ERROR)


def _dropdown(id: str, label: str, multi: bool = False, clearable: bool = False) -> html.Div:
    return html.Div([html.Label(label, style=NOTE), dcc.Dropdown(id=id, multi=multi, clearable=clearable)], style=FIELD)


def _runs_tab() -> dcc.Tab:
    return dcc.Tab(label="Runs", value="runs", children=[html.Div(id="runs")])


def _timelines_tab() -> dcc.Tab:
    return dcc.Tab(
        label="Timelines",
        value="timelines",
        children=[
            html.Div(
                [_dropdown("variants", "variants, side by side", multi=True), _dropdown("rows", "rows", multi=True)],
                style=CONTROLS,
            ),
            html.P(
                "Every run of a variant is a line over the minutes of its window. Dashed lines are the "
                "objectives. Shading marks the band of the carbon curve in place, darker for a higher one.",
                style=NOTE,
            ),
            dcc.Loading(dcc.Graph(id="timelines", config={"displaylogo": False})),
        ],
    )


def _tradeoff_tab() -> dcc.Tab:
    met = {"label": " only variants that met every objective are on the front", "value": "met"}
    return dcc.Tab(
        label="Trade-off",
        value="tradeoff",
        children=[
            html.Div(
                [
                    _dropdown("objective", "objective"),
                    _dropdown("cost", "cost"),
                    _dropdown("baseline", "compared to", clearable=True),
                    _dropdown("facet", "panel per level of", clearable=True),
                    dcc.Checklist(id="require-met", options=[met], value=[]),
                ],
                style=CONTROLS,
            ),
            html.P(
                "One point per variant at its lowest attainment and its mean cost, bars span the cost of its "
                "runs. Compared to a variant, the cost is what a variant saves against it, so further right is "
                "cheaper. Filled points are on the Pareto front of every objective and cost, the line joins the "
                "front of this pair, diamonds missed an objective. Stars are the sweet spots: the knee of the "
                "front, which keeps the most attainment for the least cost, and the cheapest variant that meets "
                "the target. Click a point to see its variant in the timelines.",
                style=NOTE,
            ),
            dcc.Loading(dcc.Graph(id="tradeoff", config={"displaylogo": False})),
        ],
    )


def _refine_tab() -> dcc.Tab:
    front = {"label": " only the variants on the front", "value": "front"}
    return dcc.Tab(
        label="Refine",
        value="refine",
        children=[
            html.Div(
                [
                    dcc.Checklist(id="front-only", options=[front], value=["front"]),
                    html.Label("margin", style=NOTE),
                    dcc.Input(id="margin", type="number", value=DEFAULT_MARGIN, min=0, max=0.999, step=0.0005),
                ],
                style=CONTROLS,
            ),
            html.P(
                "The tightest objectives every run of a variant met: for a ratio, the lowest attainment less the "
                "margin, for a threshold, the tightest threshold that reaches the target. Download the SLOs of a "
                "variant with them, and judge the next experiment against them with slof evaluate --slos.",
                style=NOTE,
            ),
            html.Div(
                [
                    _dropdown("refine-variant", "variant"),
                    html.Button("Download refined SLOs", id="download-button", n_clicks=0),
                    dcc.Download(id="download"),
                ],
                style=CONTROLS,
            ),
            html.Div(id="refined"),
        ],
    )


def _logs_tab() -> dcc.Tab:
    pattern = dcc.Input(
        id="log-pattern", type="text", debounce=True, placeholder="regular expression", style={"width": "100%"}
    )
    return dcc.Tab(
        label="Logs",
        value="logs",
        children=[
            html.Div(
                [
                    _dropdown("log", "container log, failed runs included"),
                    html.Div([html.Label("lines matching", style=NOTE), pattern], style=FIELD),
                ],
                style=CONTROLS,
            ),
            html.Div(id="log-count", style=NOTE),
            html.Pre(id="log-text", style=LOG),
        ],
    )


def page(options: List[Dict[str, object]], chosen: int, title: str) -> html.Div:
    """The whole page: the experiment and curve to show, the warnings and the tabs"""
    experiment = dcc.Dropdown(id="experiment", options=options, value=chosen, clearable=False)
    curve = dcc.Dropdown(id="curve", value=OWN, clearable=False)
    return html.Div(
        [
            html.H2("SLOF results"),
            html.Div(title, style=NOTE),
            html.Div(
                [
                    html.Div([html.Label("experiment", style=NOTE), experiment], style=FIELD),
                    html.Div([html.Label("carbon weighed with the intensity of", style=NOTE), curve], style=FIELD),
                ],
                style=CONTROLS,
            ),
            html.Div(id="warnings"),
            dcc.Tabs(
                id="tabs",
                value="runs",
                children=[_runs_tab(), _timelines_tab(), _tradeoff_tab(), _refine_tab(), _logs_tab()],
            ),
        ],
        style=PAGE,
    )
