"""
What the figures of an experiment show, as names, colors and frames, without a plotting library

slof.plot draws them with matplotlib and slof ui with Plotly. Both take them from here, so a variant has the same
name, color and Pareto front in a notebook, in the figures of slof evaluate and in the browser.

hue is what gets a color: "variant", a factor or a list of factors. With up to eight variants, every variant gets its
own color. With more, the factor with the fewest levels does. Eight colors is the most that stay apart, also for
color-blind readers. Levels past the eighth are gray.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Union

import pandas as pd

from slof.evaluation.data import EvaluationError
from slof.evaluation.optimize import pareto
from slof.evaluation.results import ExperimentResults

SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
"""Categorical colors in a fixed order that stays apart for color-blind readers"""
OTHER = "#8a8a8a"
TEXT = "#191919"
TEXT_SECONDARY = "#666666"
GRID = "#e6e6e6"
REFERENCE = "#555555"
"""The dashed lines of objectives, targets and thresholds"""

INTENSITY = "intensity"
"""The row of timelines with the carbon intensity the runs are weighed with"""

By = Union[str, Sequence[str], Mapping[str, str]]
"""variant, a factor of the matrix, a list of factors, or a level per variant, for groups the matrix does not name"""


def number(value: float) -> str:
    """A value in the text of a figure, with three significant digits"""
    return f"{value:.3g}"


# --- names and colors ------------------------------------------------------------------------------------------------


def variant_label(variant: str) -> str:
    """A short name for a variant: the levels of its factors, such as rust · static, or (no matrix)"""
    if not variant:
        return "(no matrix)"
    return " · ".join(part.split("=", 1)[-1] for part in variant.split(","))


def _factors_of(exp: ExperimentResults) -> Dict[str, Dict[str, object]]:
    return {run.variant: run.factors for run in exp.experiment.runs}


def levels(exp: ExperimentResults) -> Dict[str, List[str]]:
    """The levels of every factor, in the order the experiment ran them"""
    result: Dict[str, List[str]] = {axis: [] for axis in exp.factors}
    for factors in _factors_of(exp).values():
        for axis in exp.factors:
            value = str(factors.get(axis))
            if value not in result[axis]:
                result[axis].append(value)
    return result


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


def title(by: By) -> str:
    """The title of a legend by an encoding"""
    if isinstance(by, Mapping):
        return ""
    return by if isinstance(by, str) else " · ".join(by)


def default_hue(exp: ExperimentResults) -> By:
    """variant for up to eight variants, else the factor with the fewest levels, at least two"""
    if len(exp.variants) <= len(SERIES):
        return "variant"
    counts = {axis: len(values) for axis, values in levels(exp).items() if 1 < len(values) <= len(SERIES)}
    return min(counts, key=lambda axis: counts[axis]) if counts else "variant"


def colors(exp: ExperimentResults, hue: Optional[By] = None) -> Dict[str, str]:
    """The color of every variant under hue, by default_hue. Equal levels share a color"""
    names = level(exp, hue if hue is not None else default_hue(exp))
    order = list(dict.fromkeys(names.values()))
    by_level = {name: SERIES[index] if index < len(SERIES) else OTHER for index, name in enumerate(order)}
    return {variant: by_level[name] for variant, name in names.items()}


def legend(
    exp: ExperimentResults, hue: By, palette: Dict[str, str], variants: Optional[Sequence[str]] = None
) -> Dict[str, str]:
    """The entries of a legend under hue, name and color, for variants, every variant by default"""
    names = level(exp, hue)
    entries: Dict[str, str] = {}
    for variant in variants if variants is not None else exp.variants:
        entries.setdefault(names[variant], palette[variant])
    return entries


# --- timelines -------------------------------------------------------------------------------------------------------


@dataclass
class Reference:
    """A dashed line in a row of the timelines: the threshold or target of an objective"""

    value: float
    text: str


@dataclass
class Series:
    """One row of the timelines: every run's values over the minutes of its window, and the lines to compare with"""

    row: str
    label: str
    """The y label, with the unit in parentheses"""
    frame: pd.DataFrame
    """keys, t, minutes and value"""
    references: List[Reference] = field(default_factory=list)


def timeline_rows(exp: ExperimentResults) -> List[str]:
    """The rows timelines can show: every SLI of the objectives, every cost and the intensity if one was recorded"""
    rows = list(dict.fromkeys(info.sli for info in exp.objectives))
    rows += [cost.name for cost in exp.config.costs]
    if not exp.intensity().empty:
        rows.append(INTENSITY)
    return rows


def _sli_of(exp: ExperimentResults, row: str) -> str:
    """The SLI a row names: an SLI, or an SLO or objective for its SLI"""
    if exp.slos is not None and row in exp.slos.indicators():
        return row
    try:
        return exp.objective(row).sli
    except EvaluationError:
        raise EvaluationError(f"no row {row}, the rows are: {', '.join(timeline_rows(exp))}") from None


def series(exp: ExperimentResults, row: str, variants: Optional[Sequence[str]] = None) -> Series:
    """
    The values of one row of the timelines for the runs of variants, every variant by default

    row is an SLI, an SLO or objective for its SLI, a cost or intensity. A cost is a rate, such as watts for an energy
    in joules. An SLI gets a reference line per objective: the threshold of a thresholdMetric, the target of a ratio.
    """
    references: List[Reference] = []
    if row == INTENSITY:
        frame, label = exp.intensity().rename(columns={INTENSITY: "value"}), "carbon intensity (gCO₂eq/kWh)"
    elif row in exp.units:
        unit = exp.units[row]
        cost = next(cost for cost in exp.config.costs if cost.name == row)
        rate = unit if cost.aggregate == "mean" else ("W" if unit == "J" else f"{unit}/s" if unit else "per s")
        frame, label = exp.cost_series(row), f"{row} ({rate})" if rate else row
    else:
        sli = _sli_of(exp, row)
        objectives = [info for info in exp.objectives if info.sli == sli]
        for info in objectives:
            if info.kind == "threshold" and info.value is not None:
                references.append(Reference(info.value, f"SLO {info.op} {number(info.value)}"))
            elif info.kind == "ratio":
                references.append(Reference(info.target, f"target {number(info.target)}"))
        ratio = bool(objectives) and objectives[0].kind == "ratio"
        frame, label = exp.sli(sli), f"{sli} (success ratio)" if ratio else sli
    if variants is not None:
        frame = frame[frame["variant"].isin(variants)]
    frame = frame.assign(minutes=frame["t"] / 60).sort_values(["run", "t"]).reset_index(drop=True)
    return Series(row=row, label=label, frame=frame, references=references)


# --- trade-off -------------------------------------------------------------------------------------------------------


def knee(cost: Sequence[float], attained: Sequence[float]) -> Optional[int]:
    """
    The position of the knee of a front, given by its points in the order of their cost: the point that keeps the
    largest share of the front's range of attainment for the smallest share of its range of cost. Both ranges are
    scaled to 0..1, and the knee is where attainment exceeds cost the most, so above the line from the cheapest to the
    best point. None for fewer than 3 points, or if no point is above that line
    """
    if len(cost) < 3:
        return None
    x = pd.Series(cost, dtype=float)
    y = pd.Series(attained, dtype=float)
    if x.max() == x.min() or y.max() == y.min():
        return None
    gain = (y - y.min()) / (y.max() - y.min()) - (x - x.min()) / (x.max() - x.min())
    best = int(gain.to_numpy().argmax())
    return best if gain.iloc[best] > 1e-9 else None


def tradeoff(
    exp: ExperimentResults,
    objective: str,
    cost: str,
    facet: Optional[str] = None,
    require_met: bool = False,
    baseline: Optional[str] = None,
) -> pd.DataFrame:
    """
    One row per variant: variant, label, facet, runs, the lowest, mean and highest attainment of objective, the mean,
    lowest and highest cost, met, on_front (of every objective and cost) and on_view_front, the front of this
    objective against this cost inside its facet. Per facet, cheapest_met marks the cheapest variant whose lowest
    attainment reaches the objective's target, and knee the knee of the view front, see knee: the sweet spots

    facet is a factor that splits the variants into panels, such as the recommendation service. The lowest attainment
    is what the front and refined objectives use, so it is what the view plots. With a baseline variant, saved,
    saved_min and saved_max are the cost saved against its mean cost in percent, from the mean, lowest and highest
    cost, and attained_change the lowest attainment less the baseline's
    """
    info = exp.objective(objective)
    if cost not in exp.units:
        raise EvaluationError(f"no cost {cost}, the costs are: {', '.join(exp.units) or 'none'}")
    if facet is not None and facet not in exp.factors:
        raise EvaluationError(f"no factor {facet}, the factors are: {', '.join(exp.factors) or 'none'}")
    variants = exp.summary(by="variant", require_met=require_met)
    columns = ["variant", "label", "facet", "runs", "attained", "attained_mean", "attained_max"]
    columns += ["cost", "cost_min", "cost_max", "met", "on_front", "on_view_front", "cheapest_met", "knee"]
    if baseline is not None:
        columns += ["saved", "saved_min", "saved_max", "attained_change"]
    if variants.empty:
        # typed, so a mask of a flag selects rows of the empty frame and not columns
        flags = ("met", "on_front", "on_view_front", "cheapest_met", "knee")
        return pd.DataFrame(columns=columns).astype({flag: bool for flag in flags})
    column = info.column
    frame = pd.DataFrame(
        {
            "variant": variants["variant"],
            "label": variants["variant"].map(variant_label),
            "facet": variants[facet].astype(str) if facet is not None else "",
            "runs": variants["runs"],
            "attained": variants[f"{column}.min"],
            "attained_mean": variants[column],
            "attained_max": variants[f"{column}.max"],
            "cost": variants[cost],
            "cost_min": variants[f"{cost}.min"],
            "cost_max": variants[f"{cost}.max"],
            "met": variants["met"],
            "on_front": variants["on_front"],
        }
    )
    frame["on_view_front"] = False
    frame["cheapest_met"] = False
    frame["knee"] = False
    for _, part in frame.groupby("facet", sort=False):
        candidates = part[part["met"]] if require_met else part
        candidates = candidates.dropna(subset=["attained", "cost"])
        if candidates.empty:
            continue
        front = pareto(candidates, maximize=["attained"], minimize=["cost"])
        frame.loc[front[front].index, "on_view_front"] = True
        meeting = candidates[candidates["attained"] >= info.target]
        if not meeting.empty:
            frame.loc[meeting["cost"].idxmin(), "cheapest_met"] = True
        ordered = candidates[front].sort_values(["cost", "attained"])
        position = knee(ordered["cost"].tolist(), ordered["attained"].tolist())
        if position is not None:
            frame.loc[ordered.index[position], "knee"] = True
    if baseline is not None:
        if baseline not in set(frame["variant"]):
            raise EvaluationError(f"no variant {baseline} to compare with, it may have been left out by the curve")
        base = frame.loc[frame["variant"] == baseline].iloc[0]
        if pd.isna(base["cost"]) or base["cost"] == 0:
            raise EvaluationError(f"{variant_label(baseline)} has no {cost} to compare with")
        frame["saved"] = (base["cost"] - frame["cost"]) / base["cost"] * 100
        frame["saved_min"] = (base["cost"] - frame["cost_max"]) / base["cost"] * 100
        frame["saved_max"] = (base["cost"] - frame["cost_min"]) / base["cost"] * 100
        frame["attained_change"] = frame["attained"] - base["attained"]
    return frame.reset_index(drop=True)[columns]
