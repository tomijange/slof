"""
Figures of an experiment's results, with matplotlib

    import slof

    exp = slof.load("oxn.sqlite")
    slof.plot.timelines(exp)                                # every SLI and cost over time
    slof.plot.tradeoff(exp, x="carbon", y="users-latency")  # attainment against a cost, one point per variant
    slof.plot.attainment_curve(exp, "users-latency-p95")    # attainment against the threshold of an objective

Every function returns the matplotlib Figure, to show in a notebook or save with fig.savefig. Functions that draw one
panel take ax to draw into a figure of your own.

Colors and columns follow the factors of the matrix. hue is what gets a color: "variant", a factor or a list of
factors. With up to eight variants, every variant gets its own color. With more, the factor with the fewest levels
does, and the labels name the variants. columns of timelines works the same way. Eight colors is the most that stay
apart, also for color-blind readers. Levels past the eighth are gray.
"""

from typing import Dict, List, Mapping, Optional, Sequence, Union

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.lines import Line2D

from slof.evaluation.data import EvaluationError
from slof.evaluation.optimize import pareto
from slof.evaluation.results import ExperimentResults, ObjectiveInfo

SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
"""Categorical colors in a fixed order that stays apart for color-blind readers"""
OTHER = "#8a8a8a"
TEXT = "#191919"
TEXT_SECONDARY = "#666666"
GRID = "#e6e6e6"
REFERENCE = "#555555"
"""The dashed lines of objectives, targets and thresholds"""

LINE_WIDTH = 1.5
MARKER_SIZE = 7
MOST_COLUMNS = 6
"""timelines gives every variant a column up to this many variants"""

By = Union[str, Sequence[str], Mapping[str, str]]
"""variant, a factor of the matrix, a list of factors, or a level per variant, for groups the matrix does not name"""


# --- encoding --------------------------------------------------------------------------------------------------------


def variant_label(variant: str) -> str:
    """A short name for a variant: the levels of its factors, such as rust · static, or (no matrix)"""
    if not variant:
        return "(no matrix)"
    return " · ".join(part.split("=", 1)[-1] for part in variant.split(","))


def _factors_of(exp: ExperimentResults) -> Dict[str, Dict[str, object]]:
    return {run.variant: run.factors for run in exp.experiment.runs}


def _levels_of(exp: ExperimentResults) -> Dict[str, List[str]]:
    """The levels of every factor, in the order the experiment ran them"""
    levels: Dict[str, List[str]] = {}
    for factors in _factors_of(exp).values():
        for axis in exp.factors:
            level = str(factors.get(axis))
            levels.setdefault(axis, [])
            if level not in levels[axis]:
                levels[axis].append(level)
    return levels


def level(exp: ExperimentResults, by: By) -> Dict[str, str]:
    """What every variant is called by an encoding: its short name, the levels of the given factors, or by's own"""
    if isinstance(by, Mapping):
        missing = [variant for variant in exp.variants if variant not in by]
        if missing:
            raise EvaluationError(f"no level for the variants {', '.join(missing)}")
        return {variant: str(by[variant]) for variant in exp.variants}
    if by == "variant":
        return {variant: variant_label(variant) for variant in exp.variants}
    axes = [by] if isinstance(by, str) else list(by)
    unknown = [axis for axis in axes if axis not in exp.factors]
    if unknown:
        raise EvaluationError(f"no factor {', '.join(unknown)}, the factors are: {', '.join(exp.factors) or 'none'}")
    factors = _factors_of(exp)
    return {variant: " · ".join(str(factors[variant].get(axis)) for axis in axes) for variant in exp.variants}


def default_hue(exp: ExperimentResults) -> By:
    """variant for up to eight variants, else the factor with the fewest levels, at least two"""
    if len(exp.variants) <= len(SERIES):
        return "variant"
    counts = {axis: len(levels) for axis, levels in _levels_of(exp).items() if 1 < len(levels) <= len(SERIES)}
    return min(counts, key=lambda axis: counts[axis]) if counts else "variant"


def colors(exp: ExperimentResults, hue: Optional[By] = None) -> Dict[str, str]:
    """The color of every variant under hue, by default_hue. Equal levels share a color"""
    names = level(exp, hue if hue is not None else default_hue(exp))
    order = list(dict.fromkeys(names.values()))
    by_level = {name: SERIES[index] if index < len(SERIES) else OTHER for index, name in enumerate(order)}
    return {variant: by_level[name] for variant, name in names.items()}


def _legend(
    exp: ExperimentResults, hue: By, palette: Dict[str, str], variants: Optional[Sequence[str]] = None
) -> List[Line2D]:
    names = level(exp, hue)
    seen: Dict[str, str] = {}
    for variant in variants if variants is not None else exp.variants:
        seen.setdefault(names[variant], palette[variant])
    return [Line2D([], [], color=color, linewidth=LINE_WIDTH, label=name) for name, color in seen.items()]


def _title(by: By) -> str:
    if isinstance(by, Mapping):
        return ""
    return by if isinstance(by, str) else " · ".join(by)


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


def _number(value: float) -> str:
    return f"{value:.3g}"


def _objective_text(info: ObjectiveInfo) -> str:
    if info.kind == "threshold":
        return f"SLO {info.op} {_number(info.value or 0)}"
    return f"target {_number(info.target)}"


# --- timelines -------------------------------------------------------------------------------------------------------


def _default_rows(exp: ExperimentResults) -> List[str]:
    rows = list(dict.fromkeys(info.sli for info in exp.objectives))
    rows += [cost.name for cost in exp.config.costs]
    if not exp.intensity().empty:
        rows.append("intensity")
    return rows


def _series(exp: ExperimentResults, row: str) -> "tuple[pd.DataFrame, str, List[ObjectiveInfo]]":
    """The time series of a row, its y label, and the objectives to draw into it"""
    if row == "intensity":
        return exp.intensity().rename(columns={"intensity": "value"}), "carbon intensity\n(gCO₂eq/kWh)", []
    if row in exp.units:
        unit = exp.units[row]
        cost = next(cost for cost in exp.config.costs if cost.name == row)
        rate = unit if cost.aggregate == "mean" else ("W" if unit == "J" else f"{unit}/s" if unit else "per s")
        return exp.cost_series(row), f"{row}\n({rate})" if rate else row, []
    sli = row
    if exp.slos is None or row not in exp.slos.indicators():
        sli = exp.objective(row).sli
    objectives = [info for info in exp.objectives if info.sli == sli]
    ratio = bool(objectives) and objectives[0].kind == "ratio"
    return exp.sli(sli), f"{sli}\n(success ratio)" if ratio else sli, objectives


def _default_columns(exp: ExperimentResults) -> By:
    if len(exp.variants) <= MOST_COLUMNS:
        return "variant"
    counts = {axis: len(levels) for axis, levels in _levels_of(exp).items() if len(levels) > 1}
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
    the intensity if a treatment recorded one. A cost is drawn as a rate, such as watts for an energy in joules.

    columns splits the runs: "variant", a factor or factors, or "" for one column with all runs. By default every
    variant up to six gets a column, and with more the factor with the most levels does. hue colors the runs inside
    a column, by default by the factors the columns leave out. Every run is one line. Both also take a level per
    variant, such as {"rust,static": "static"}, for groups the matrix does not name. variants draws only those.
    """
    rows = list(rows) if rows is not None else _default_rows(exp)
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
    titles = list(dict.fromkeys(column_of[variant] for variant in drawn))
    figure, axes = plt.subplots(
        len(rows),
        len(titles),
        figsize=(width * len(titles) + 0.8, height * len(rows) + 0.8),
        sharex=True,
        sharey="row",
        squeeze=False,
        layout="constrained",
    )
    for row_index, row in enumerate(rows):
        frame, label, objectives = _series(exp, row)
        frame = frame[frame["variant"].isin(drawn)].assign(_column=frame["variant"].map(column_of))
        for column_index, title in enumerate(titles):
            ax = axes[row_index][column_index]
            style_axes(ax)
            for _run, run_frame in frame[frame._column == title].groupby("run", sort=False):
                run_frame = run_frame.sort_values("t")
                color = palette[str(run_frame["variant"].iloc[0])]
                ax.plot(run_frame["t"] / 60, run_frame["value"], color=color, linewidth=LINE_WIDTH)
            for info in objectives:
                if info.kind == "threshold" and info.value is not None:
                    reference_line(ax, info.value, _objective_text(info))
                elif info.kind == "ratio":
                    reference_line(ax, info.target, _objective_text(info))
            if row_index == 0 and title:
                ax.set_title(title, fontsize=9)
            if column_index == 0:
                ax.set_ylabel(label, fontsize=8)
            if row_index == len(rows) - 1:
                ax.set_xlabel("minutes into the window", fontsize=8)
    if hue != columns:
        handles = _legend(exp, hue, palette, drawn)
        figure.legend(
            handles=handles,
            title=_title(hue),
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
    variant attains more for less. The gray line joins them, the dashed line is the target.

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
    summary = exp.summary(by="variant")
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
            _tradeoff_panel(axes[row][column], summary, info, cost, exp.units.get(cost), palette, labels)
    if hue != "variant" or labels == "none":
        handles = [
            Line2D(
                [], [], color=line.get_color(), marker="o", linestyle="", markersize=MARKER_SIZE, label=line.get_label()
            )
            for line in _legend(exp, hue, palette)
        ]
        figure.legend(
            handles=handles,
            title=_title(hue),
            loc="outside upper center",
            ncols=min(8, len(handles)),
            frameon=False,
            fontsize=8,
            title_fontsize=8,
        )
    return figure


def _tradeoff_panel(
    ax: Axes,
    summary: pd.DataFrame,
    info: ObjectiveInfo,
    cost: str,
    unit: Optional[str],
    palette: Dict[str, str],
    labels: str,
) -> None:
    style_axes(ax)
    ax.grid(True, axis="x", color=GRID, linewidth=0.8)
    y_column = f"{info.column}.min"
    points = summary.dropna(subset=[cost, y_column])
    front = pareto(points, maximize=[y_column], minimize=[cost])
    for index, point in points.iterrows():
        color = palette.get(point["variant"], OTHER)
        on_front = bool(front[index])
        ax.errorbar(
            point[cost],
            point[y_column],
            xerr=[[point[cost] - point[f"{cost}.min"]], [point[f"{cost}.max"] - point[cost]]],
            yerr=[[0], [point[f"{info.column}.max"] - point[y_column]]],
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
                variant_label(point["variant"]),
                (point[cost], point[y_column]),
                xytext=(6, -3),
                textcoords="offset points",
                fontsize=7,
                color=TEXT,
            )
    on_front = points[front].sort_values(cost)
    if len(on_front) > 1:
        ax.plot(on_front[cost], on_front[y_column], color=TEXT_SECONDARY, linewidth=1, zorder=1)
    reference_line(ax, info.target, f"target {_number(info.target)}")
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
    reference_line(ax, info.target, f"target {_number(info.target)}")
    if info.value is not None:
        reference_line(ax, info.value, f"written {info.op} {_number(info.value)}", horizontal=False)
    handles = _legend(exp, hue, palette)
    if len(handles) > 1:
        ax.legend(handles=handles, title=_title(hue), frameon=False, fontsize=7, title_fontsize=7, loc="best")
    if not curve.empty:
        if xmax is None:
            xmax = max(float(curve["threshold"].quantile(0.95)), 1.5 * (info.value or 0))
        ax.set_xlim(float(curve["threshold"].min()), xmax)
    ax.set_xlabel(f"threshold of {info.sli} ({info.op})", fontsize=8)
    ax.set_ylabel(f"{info.column}: attainment", fontsize=8)
    ax.set_title(info.label, fontsize=9)
    return figure
