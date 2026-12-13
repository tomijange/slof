"""
The Plotly figures of slof ui: timelines of runs side by side, and the trade-off of attainment against a cost

They draw the frames and colors of slof.views, as slof.plot does, so a variant has the same color and front as in
the figures of slof evaluate.
"""

from typing import Dict, List, Optional, Sequence

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from slof.evaluation import ExperimentResults
from slof.evaluation.objectives import ObjectiveInfo
from slof.ui.data import band_segments
from slof.views import GRID, OTHER, REFERENCE, TEXT, colors, default_hue, series, variant_label

ROW_HEIGHT = 170
"""Pixels per row of the timelines"""
BAND_OPACITY = 0.06
"""How much darker every band of a treatment shades the timelines than the one below it"""


def _layout(figure: go.Figure, height: int) -> go.Figure:
    figure.update_layout(
        height=height,
        margin={"l": 70, "r": 20, "t": 60, "b": 50},
        plot_bgcolor="white",
        paper_bgcolor="white",
        font={"color": TEXT, "size": 12},
        hovermode="closest",
    )
    figure.update_xaxes(gridcolor=GRID, zeroline=False, showline=True, linecolor=GRID)
    figure.update_yaxes(gridcolor=GRID, zeroline=False, showline=True, linecolor=GRID)
    return figure


def empty(message: str) -> go.Figure:
    """A figure without data that says why"""
    figure = go.Figure()
    figure.add_annotation(text=message, showarrow=False, font={"size": 14, "color": REFERENCE})
    figure.update_xaxes(visible=False)
    figure.update_yaxes(visible=False)
    return _layout(figure, 300)


def timelines(exp: ExperimentResults, variants: Sequence[str], rows: Sequence[str]) -> go.Figure:
    """
    One column per variant, one row per SLI, cost or the intensity, every run a line over the minutes of its window

    The objectives of an SLI are dashed lines. Where a treatment recorded bands, such as carbon_autoscale, the column
    is shaded by band, darker for a higher one.
    """
    variants = [variant for variant in exp.variants if variant in variants]
    if not variants or not rows:
        return empty("Pick at least one variant and one row")
    palette = colors(exp, default_hue(exp))
    titles = [variant_label(variant) if index == 0 else "" for index in range(len(rows)) for variant in variants]
    figure = make_subplots(
        rows=len(rows),
        cols=len(variants),
        shared_xaxes=True,
        shared_yaxes=True,
        vertical_spacing=min(0.04, 0.3 / len(rows)),
        horizontal_spacing=0.02,
        subplot_titles=titles,
    )
    for row_index, row in enumerate(rows, start=1):
        data = series(exp, row, variants)
        for column_index, variant in enumerate(variants, start=1):
            part = data.frame[data.frame["variant"] == variant]
            for run, run_frame in part.groupby("run", sort=False):
                figure.add_trace(
                    go.Scatter(
                        x=run_frame["minutes"],
                        y=run_frame["value"],
                        mode="lines",
                        line={"color": palette.get(variant, OTHER), "width": 1.5},
                        name=f"run {run}",
                        showlegend=False,
                        hovertemplate=f"run {run}<br>%{{x:.1f}} min<br>%{{y:.4g}}<extra>{variant_label(variant)}</extra>",
                    ),
                    row=row_index,
                    col=column_index,
                )
            for reference in data.references:
                figure.add_hline(
                    y=reference.value,
                    line={"color": REFERENCE, "dash": "dash", "width": 1},
                    annotation_text=reference.text if column_index == len(variants) else None,
                    annotation_font={"size": 10, "color": REFERENCE},
                    row=row_index,
                    col=column_index,
                )
        figure.update_yaxes(title_text=data.label.replace(" (", "<br>("), title_font={"size": 11}, row=row_index, col=1)
    bands = band_segments(exp, variants)
    for _, segment in bands.iterrows():
        if segment["band"] <= 0:
            continue
        figure.add_vrect(
            x0=segment["start"],
            x1=segment["end"],
            fillcolor=REFERENCE,
            opacity=min(0.5, BAND_OPACITY * segment["band"]),
            line_width=0,
            layer="below",
            row="all",
            col=variants.index(segment["variant"]) + 1,
        )
    figure.update_xaxes(title_text="minutes into the window", row=len(rows))
    return _layout(figure, ROW_HEIGHT * len(rows) + 110)


def _sweet_spot_text(row: pd.Series) -> str:
    """The label of a sweet spot of the trade-off, empty for the other points"""
    names = []
    if row["knee"]:
        names.append("sweet spot")
    if row["cheapest_met"]:
        names.append("cheapest that meets the target")
    return ", ".join(names)


def tradeoff(
    exp: ExperimentResults,
    frame: pd.DataFrame,
    info: ObjectiveInfo,
    cost: str,
    facet: Optional[str],
    baseline: Optional[str] = None,
) -> go.Figure:
    """
    The lowest attainment of an objective against the mean of a cost, one point per variant, a panel per level of
    facet. The bars span the cost of the variant's runs. Filled points are on the Pareto front of every objective
    and cost, the line joins the front of this objective and cost. Clicking a point gives its variant as customdata

    With a baseline, the x axis is the cost saved against the baseline in percent, so further right is cheaper, and
    the baseline is at 0. Stars mark the sweet spots of tradeoff: the knee of the front, and the cheapest variant that
    meets the target, both labelled.
    """
    if frame.empty:
        return empty("No variant to compare")
    palette = colors(exp, default_hue(exp))
    facets: List[str] = list(dict.fromkeys(frame["facet"]))
    figure = make_subplots(
        rows=1,
        cols=len(facets),
        shared_yaxes=True,
        horizontal_spacing=0.04,
        subplot_titles=[f"{facet} = {level}" for level in facets] if facet else None,
    )
    shown: Dict[str, bool] = {}
    unit = exp.units.get(cost)
    relative = baseline is not None and "saved" in frame
    x, low, high = ("saved", "saved_min", "saved_max") if relative else ("cost", "cost_min", "cost_max")
    for column, level in enumerate(facets, start=1):
        part = frame[frame["facet"] == level]
        for _, row in part.iterrows():
            variant = row["variant"]
            color = palette.get(variant, OTHER)
            spot = _sweet_spot_text(row)
            if relative:
                change = row["attained_change"]
                compared = (
                    f"{cost} saved: %{{x:.1f}}% ({row['cost']:.4g}{f' {unit}' if unit else ''})<br>"
                    f"lowest attainment: %{{y:.5g}} ({change * 100:+.2f} points)<br>"
                )
            else:
                compared = f"{cost}: %{{x:.4g}}{f' {unit}' if unit else ''}<br>lowest attainment: %{{y:.5g}}<br>"
            figure.add_trace(
                go.Scatter(
                    x=[row[x]],
                    y=[row["attained"]],
                    mode="markers+text" if spot else "markers",
                    text=[spot] if spot else None,
                    textposition="top center",
                    textfont={"size": 11, "color": TEXT},
                    marker={
                        "size": 20 if spot else 13,
                        "color": color if row["on_front"] else "white",
                        "line": {"color": color, "width": 2},
                        "symbol": "star" if spot else ("circle" if row["met"] else "diamond"),
                    },
                    error_x={
                        "type": "data",
                        "symmetric": False,
                        "array": [row[high] - row[x]],
                        "arrayminus": [row[x] - row[low]],
                        "color": color,
                        "thickness": 1,
                    },
                    name=row["label"],
                    legendgroup=variant,
                    showlegend=not shown.get(variant, False),
                    customdata=[[variant]],
                    hovertemplate=(
                        f"<b>{row['label']}</b>{f' ({spot})' if spot else ''}<br>{compared}"
                        f"mean attainment: {row['attained_mean']:.5g}<br>"
                        f"runs: {row['runs']}, met all: {'yes' if row['met'] else 'no'}, "
                        f"on the front: {'yes' if row['on_front'] else 'no'}<extra></extra>"
                    ),
                ),
                row=1,
                col=column,
            )
            shown[variant] = True
        front = part[part["on_view_front"]].sort_values(x)
        if len(front) > 1:
            figure.add_trace(
                go.Scatter(
                    x=front[x],
                    y=front["attained"],
                    mode="lines",
                    line={"color": REFERENCE, "width": 1},
                    hoverinfo="skip",
                    showlegend=False,
                ),
                row=1,
                col=column,
            )
        figure.add_hline(
            y=info.target,
            line={"color": REFERENCE, "dash": "dash", "width": 1},
            annotation_text=f"target {info.target:g}" if column == len(facets) else None,
            annotation_font={"size": 10, "color": REFERENCE},
            row=1,
            col=column,
        )
        if relative:
            figure.add_vline(
                x=0,
                line={"color": REFERENCE, "dash": "dot", "width": 1},
                annotation_text=variant_label(str(baseline)) if column == 1 else None,
                annotation_font={"size": 10, "color": REFERENCE},
                row=1,
                col=column,
            )
            title = f"{cost} saved against {variant_label(str(baseline))} (%)"
        else:
            title = f"{cost} ({unit})" if unit else cost
        figure.update_xaxes(title_text=title, row=1, col=column)
    figure.update_yaxes(title_text=f"lowest attainment<br>{info.column}", row=1, col=1)
    figure.update_layout(legend={"title": {"text": "variant"}, "font": {"size": 11}})
    return _layout(figure, 560)
