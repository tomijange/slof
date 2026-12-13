"""
Figures of an experiment's results, with matplotlib

    import slof

    exp = slof.load("oxn.sqlite")
    slof.plot.timelines(exp)                                # every SLI and cost over time
    slof.plot.tradeoff(exp, x="carbon", y="users-latency")  # attainment against a cost, one point per variant
    slof.plot.attainment_curve(exp, "users-latency-p95")    # attainment against the threshold of an objective

Every function returns the matplotlib Figure, to show in a notebook or save with fig.savefig. Functions that draw one
panel take ax to draw into a figure of your own.

Colors and columns follow the factors of the matrix, as slof.views picks them for every figure: hue is what gets a
color, "variant", a factor or a list of factors. columns of timelines works the same way. With more variants than
colors, the labels name the variants.
"""

from typing import Dict, List, Mapping, Optional, Sequence, Union

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.lines import Line2D

from slof.evaluation.data import EvaluationError
from slof.evaluation.objectives import ObjectiveInfo
from slof.evaluation.results import ExperimentResults
from slof.views import (
    GRID,
    OTHER,
    REFERENCE,
    SERIES,
    TEXT,
    TEXT_SECONDARY,
    By,
    colors,
    default_hue,
    legend,
    level,
    levels,
    number,
    series,
    timeline_rows,
    title,
    variant_label,
)
from slof.views import tradeoff as views_tradeoff

__all__ = [
    "GRID",
    "LINE_WIDTH",
    "MARKER_SIZE",
    "OTHER",
    "REFERENCE",
    "SERIES",
    "TEXT",
    "TEXT_SECONDARY",
    "By",
    "attainment_curve",
    "colors",
    "default_hue",
    "level",
    "reference_line",
    "style_axes",
    "timelines",
    "tradeoff",
    "variant_label",
]

LINE_WIDTH = 1.5
MARKER_SIZE = 7
MOST_COLUMNS = 6
"""timelines gives every variant a column up to this many variants"""


# --- style -----------------------------------------------------------------------------------------------------------


def _legend(
    exp: ExperimentResults, hue: By, palette: Dict[str, str], variants: Optional[Sequence[str]] = None
) -> List[Line2D]:
    entries = legend(exp, hue, palette, variants)
    return [Line2D([], [], color=color, linewidth=LINE_WIDTH, label=name) for name, color in entries.items()]


def style_axes(ax: Axes) -> None:
    """The look of slof's figures for an axes of your own: no top and right spines, a light grid, text colors"""
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color(TEXT_SECONDARY)
    ax.tick_params(colors=TEXT_SECONDARY, labelcolor=TEXT, labelsize=8)
    ax.grid(True, axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.xaxis.label.set_color(TEXT)
    ax.yaxis.label.set_color(TEXT)
    ax.title.set_color(TEXT)


def reference_line(ax: Axes, value: float, text: str, horizontal: bool = True) -> None:
    """A dashed line for an objective, labeled at its end"""
    if horizontal:
        ax.axhline(value, color=REFERENCE, linestyle="--", linewidth=1)
        where, coordinates, offset, ha, va = (1, value), ("axes fraction", "data"), (-2, 2), "right", "bottom"
    else:
        ax.axvline(value, color=REFERENCE, linestyle="--", linewidth=1)
        where, coordinates, offset, ha, va = (value, 0), ("data", "axes fraction"), (2, 2), "left", "bottom"
    ax.annotate(
        text,
        where,
        xycoords=coordinates,
        xytext=offset,
        textcoords="offset points",
        ha=ha,
        va=va,
        fontsize=7,
        color=TEXT_SECONDARY,
    )


def _figure_of(ax: Axes) -> Figure:
    figure = ax.get_figure(root=True)
    if not isinstance(figure, Figure):
        raise EvaluationError("ax belongs to no figure")
    return figure


# --- timelines -------------------------------------------------------------------------------------------------------


def _default_columns(exp: ExperimentResults) -> By:
    if len(exp.variants) <= MOST_COLUMNS:
        return "variant"
    counts = {axis: len(values) for axis, values in levels(exp).items() if len(values) > 1}
    return max(counts, key=lambda axis: counts[axis]) if counts else "variant"


def timelines(
    exp: ExperimentResults,
    rows: Optional[Sequence[str]] = None,
    columns: Optional[By] = None,
    hue: Optional[By] = None,
    variants: Optional[Sequence[str]] = None,
    width: float = 3.0,
    height: float = 1.8,
) -> Figure:
    """
    SLIs and costs of every run over its window, with the objectives as dashed lines, as in a run-by-run comparison

    rows are SLIs, SLOs (for their SLI), costs and intensity, by default every SLI of the objectives, every cost and
    the intensity of experiment.carbon if the runs replayed one. A cost is drawn as a rate, such as watts for an energy in joules.

    columns splits the runs: "variant", a factor or factors, or "" for one column with all runs. By default every
    variant up to six gets a column, and with more the factor with the most levels does. hue colors the runs inside
    a column, by default by the factors the columns leave out. Every run is one line. Both also take a level per
    variant, such as {"rust,static": "static"}, for groups the matrix does not name. variants draws only those.
    """
    rows = list(rows) if rows is not None else timeline_rows(exp)
    if not rows:
        raise EvaluationError("nothing to draw: the experiment has no SLOs, costs or intensity")
    columns = _default_columns(exp) if columns is None else columns
    if hue is None:
        named = [] if isinstance(columns, Mapping) else [columns] if isinstance(columns, str) else list(columns)
        rest = [axis for axis in exp.factors if axis not in named]
        hue = "variant" if columns == "variant" or not rest or not exp.factors else rest
    palette = colors(exp, hue)
    column_of = level(exp, columns) if columns else {variant: "" for variant in exp.variants}
    drawn = [variant for variant in exp.variants if variants is None or variant in variants]
    if not drawn:
        raise EvaluationError(f"none of the variants {', '.join(variants or [])} is in the experiment")
    headings = list(dict.fromkeys(column_of[variant] for variant in drawn))
    figure, axes = plt.subplots(
        len(rows),
        len(headings),
        figsize=(width * len(headings) + 0.8, height * len(rows) + 0.8),
        sharex=True,
        sharey="row",
        squeeze=False,
        layout="constrained",
    )
    for row_index, row in enumerate(rows):
        data = series(exp, row, drawn)
        frame = data.frame.assign(_column=data.frame["variant"].map(column_of))
        for column_index, heading in enumerate(headings):
            ax = axes[row_index][column_index]
            style_axes(ax)
            for _run, run_frame in frame[frame._column == heading].groupby("run", sort=False):
                color = palette[str(run_frame["variant"].iloc[0])]
                ax.plot(run_frame["minutes"], run_frame["value"], color=color, linewidth=LINE_WIDTH)
            for reference in data.references:
                reference_line(ax, reference.value, reference.text)
            if row_index == 0 and heading:
                ax.set_title(heading, fontsize=9)
            if column_index == 0:
                ax.set_ylabel(data.label.replace(" (", "\n("), fontsize=8)
            if row_index == len(rows) - 1:
                ax.set_xlabel("minutes into the window", fontsize=8)
    if hue != columns:
        handles = _legend(exp, hue, palette, drawn)
        figure.legend(
            handles=handles,
            title=title(hue),
            loc="outside upper center",
            ncols=min(8, len(handles)),
            frameon=False,
            fontsize=8,
            title_fontsize=8,
        )
    return figure


# --- trade-off -------------------------------------------------------------------------------------------------------


def _as_list(value: Union[None, str, Sequence[str]], default: List[str]) -> List[str]:
    if value is None:
        return default
    return [value] if isinstance(value, str) else list(value)


def tradeoff(
    exp: ExperimentResults,
    x: Union[None, str, Sequence[str]] = None,
    y: Union[None, str, Sequence[str]] = None,
    hue: Optional[By] = None,
    labels: Optional[str] = None,
    ax: Optional[Axes] = None,
    width: float = 4.2,
    height: float = 3.2,
) -> Figure:
    """
    The trade-off between objectives and costs: one point per variant, one panel per objective and cost

    x are costs, by default all of them. y are objectives, as columns of summary(), by default all of them. A point
    sits at the mean cost and the lowest attainment of the variant's runs. The bars span the runs: the costs from
    lowest to highest, the attainment up to the highest. Filled points are on the Pareto front of the panel: no other
    variant attains more for less. The gray line joins them, the dashed line is the target. The points are those of
    slof.views.tradeoff, which slof ui draws as well.

    labels names the variants at their points: "all", "front" or "none". By default all of up to eight variants, and
    only those on the front with more.
    """
    xs = _as_list(x, list(exp.units))
    ys = _as_list(y, [info.column for info in exp.objectives])
    if not xs or not ys:
        raise EvaluationError("a trade-off needs at least one cost and one objective")
    if ax is not None and (len(xs) > 1 or len(ys) > 1):
        raise EvaluationError("ax takes one panel: give one x and one y")
    hue = default_hue(exp) if hue is None else hue
    labels = labels or ("all" if len(exp.variants) <= len(SERIES) else "front")
    if labels not in ("all", "front", "none"):
        raise EvaluationError(f"labels is all, front or none, got {labels}")
    palette = colors(exp, hue)
    if ax is None:
        figure, axes = plt.subplots(
            len(ys), len(xs), figsize=(width * len(xs), height * len(ys) + 0.4), squeeze=False, layout="constrained"
        )
    else:
        figure, axes = _figure_of(ax), np.array([[ax]])
    for row, objective in enumerate(ys):
        info = exp.objective(objective)
        for column, cost in enumerate(xs):
            points = views_tradeoff(exp, objective, cost)
            _tradeoff_panel(axes[row][column], points, info, cost, exp.units.get(cost), palette, labels)
    if hue != "variant" or labels == "none":
        handles = [
            Line2D([], [], color=color, marker="o", linestyle="", markersize=MARKER_SIZE, label=name)
            for name, color in legend(exp, hue, palette).items()
        ]
        figure.legend(
            handles=handles,
            title=title(hue),
            loc="outside upper center",
            ncols=min(8, len(handles)),
            frameon=False,
            fontsize=8,
            title_fontsize=8,
        )
    return figure


def _tradeoff_panel(
    ax: Axes,
    points: pd.DataFrame,
    info: ObjectiveInfo,
    cost: str,
    unit: Optional[str],
    palette: Dict[str, str],
    labels: str,
) -> None:
    """One panel of tradeoff from the frame of slof.views.tradeoff"""
    style_axes(ax)
    ax.grid(True, axis="x", color=GRID, linewidth=0.8)
    points = points.dropna(subset=["cost", "attained"])
    for _, point in points.iterrows():
        color = palette.get(point["variant"], OTHER)
        on_front = bool(point["on_view_front"])
        ax.errorbar(
            point["cost"],
            point["attained"],
            xerr=[[point["cost"] - point["cost_min"]], [point["cost_max"] - point["cost"]]],
            yerr=[[0], [point["attained_max"] - point["attained"]]],
            fmt="o",
            color=color,
            markerfacecolor=color if on_front else "white",
            markeredgecolor=color,
            markeredgewidth=LINE_WIDTH,
            markersize=MARKER_SIZE,
            elinewidth=1,
            capsize=0,
            zorder=3 if on_front else 2,
        )
        if labels == "all" or (labels == "front" and on_front):
            ax.annotate(
                point["label"],
                (point["cost"], point["attained"]),
                xytext=(6, -3),
                textcoords="offset points",
                fontsize=7,
                color=TEXT,
            )
    front = points[points["on_view_front"]].sort_values("cost")
    if len(front) > 1:
        ax.plot(front["cost"], front["attained"], color=TEXT_SECONDARY, linewidth=1, zorder=1)
    reference_line(ax, info.target, f"target {number(info.target)}")
    ax.set_xlabel(f"{cost} ({unit})" if unit else cost, fontsize=8)
    ax.set_ylabel(f"{info.column}\nlowest attainment", fontsize=8)


# --- attainment curve ------------------------------------------------------------------------------------------------


def attainment_curve(
    exp: ExperimentResults,
    objective: str,
    thresholds: Union[None, int, Sequence[float]] = None,
    hue: Optional[By] = None,
    xmax: Optional[float] = None,
    ax: Optional[Axes] = None,
) -> Figure:
    """
    The attainment of a thresholdMetric objective at every threshold, one line per run

    Where a variant's lowest line crosses the target is the tightest threshold it meets, the candidate for a refined
    SLO. The dashed lines are the target and the threshold as written. xmax ends the threshold axis, by default at the
    95th percentile of the thresholds or 1.5 times the one as written, whichever is larger, so outliers do not hide
    the thresholds that matter.
    """
    info = exp.objective(objective)
    curve = exp.attainment_curve(objective, thresholds)
    hue = default_hue(exp) if hue is None else hue
    palette = colors(exp, hue)
    if ax is None:
        figure, ax = plt.subplots(figsize=(5.5, 3.4), layout="constrained")
    else:
        figure = _figure_of(ax)
    style_axes(ax)
    for _run, part in curve.groupby("run", sort=False):
        color = palette[str(part["variant"].iloc[0])]
        ax.plot(part["threshold"], part["attained"], color=color, linewidth=LINE_WIDTH)
    reference_line(ax, info.target, f"target {number(info.target)}")
    if info.value is not None:
        reference_line(ax, info.value, f"written {info.op} {number(info.value)}", horizontal=False)
    handles = _legend(exp, hue, palette)
    if len(handles) > 1:
        ax.legend(handles=handles, title=title(hue), frameon=False, fontsize=7, title_fontsize=7, loc="best")
    if not curve.empty:
        if xmax is None:
            xmax = max(float(curve["threshold"].quantile(0.95)), 1.5 * (info.value or 0))
        ax.set_xlim(float(curve["threshold"].min()), xmax)
    ax.set_xlabel(f"threshold of {info.sli} ({info.op})", fontsize=8)
    ax.set_ylabel(f"{info.column}: attainment", fontsize=8)
    ax.set_title(info.label, fontsize=9)
    return figure
