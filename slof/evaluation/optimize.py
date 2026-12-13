"""
The tightest objectives a variant reliably meets, and the variants on the Pareto front of objectives against costs

Per variant, over all its runs:

- ratioMetric: the target becomes the lowest attainment of the runs minus a margin, rounded down to a grid of
  TARGET_GRID and kept below 1, as OpenSLO requires.
- thresholdMetric: the target stays, and the value becomes the tightest threshold at which every run still reaches
  the target, rounded to two significant digits away from tight: up for lt and lte, down for gt and gte.

The front holds the variants no other variant beats on every objective and every cost at once. A variant that ties
another on every dimension stays on the front too.
"""

import math
from typing import Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from slof.evaluation.indicators import SliData
from slof.evaluation.objectives import attainment_ratio
from slof.openslo import BudgetingMethod, Objective

TARGET_GRID = 0.0005
"""Step of optimized targets, so targets read like 0.9935 instead of 0.99351"""


def optimize_target(attained: Sequence[Optional[float]], margin: float) -> Optional[float]:
    """The target every run met with margin to spare, on the grid. None if a run has no attainment"""
    if not attained or any(value is None for value in attained):
        return None
    lowest = min(value for value in attained if value is not None) - margin
    target = math.floor(round(lowest / TARGET_GRID, 9)) * TARGET_GRID
    return round(min(max(target, 0.0), 1 - TARGET_GRID), 6)


def _significant_step(value: float) -> float:
    """The step of the second significant digit of value"""
    return 10 ** (math.floor(math.log10(abs(value))) - 1) if value != 0 else 0.01


def round_away_from_tight(value: float, op: str) -> float:
    """value at two significant digits: up for lt and lte, where higher is looser, down for gt and gte"""
    if not math.isfinite(value):
        return value
    scale = _significant_step(value)
    steps = round(value / scale, 9)
    rounded = (math.ceil(steps) if op in ("lt", "lte") else math.floor(steps)) * scale
    return float(f"{rounded:.12g}")


def optimize_value(
    datas: Sequence[Optional[SliData]],
    starts: Sequence[float],
    method: BudgetingMethod,
    objective: Objective,
    slice_seconds: Optional[float],
) -> Optional[float]:
    """
    The tightest threshold of a thresholdMetric at which every run reaches the objective's target

    The candidates are the observed values. The attainment only grows as the threshold loosens, so a binary search
    finds the tightest one. None without data, or if no threshold reaches the target in every run.
    """
    if not datas or any(data is None or data.empty for data in datas):
        return None
    op = objective.op
    assert op is not None
    candidates = np.unique(np.concatenate([data.frame["value"].to_numpy(dtype=float) for data in datas if data]))
    candidates = candidates[np.isfinite(candidates)]
    if candidates.size == 0:
        return None
    loosening = op in ("lt", "lte")
    # ordered from tightest to loosest. A strict operator needs a threshold just past the value to count it as good
    ordered = candidates if loosening else candidates[::-1]
    direction = math.inf if loosening else -math.inf

    def threshold(index: int) -> float:
        value = float(ordered[index])
        return math.nextafter(value, direction) if op in ("lt", "gt") else value

    def meets(value: float) -> bool:
        for data, start in zip(datas, starts):
            assert data is not None
            attained = attainment_ratio(data, method, objective, start, slice_seconds, value=value)
            if attained is None or attained < objective.fraction:
                return False
        return True

    if not meets(threshold(len(ordered) - 1)):
        return None
    low, high = 0, len(ordered) - 1
    while low < high:
        middle = (low + high) // 2
        if meets(threshold(middle)):
            high = middle
        else:
            low = middle + 1
    found = threshold(low)
    rounded = round_away_from_tight(found, op)
    if not meets(rounded):
        # rounding landed on a sample value, which a strict operator does not count as good
        step = _significant_step(rounded)
        rounded = round_away_from_tight(rounded + step if loosening else rounded - step, op)
    return rounded


def pareto_front(points: Dict[str, List[Optional[float]]], higher_is_better: List[bool]) -> List[str]:
    """
    The keys of points no other point dominates

    Every point has one value per dimension. A missing value is the worst possible. A point dominates another if it is
    at least as good in every dimension and better in one.
    """

    def oriented(values: List[Optional[float]]) -> List[float]:
        return [
            (value if better else -value) if value is not None and math.isfinite(value) else -math.inf
            for value, better in zip(values, higher_is_better)
        ]

    def dominates(a: List[float], b: List[float]) -> bool:
        return all(x >= y for x, y in zip(a, b)) and any(x > y for x, y in zip(a, b))

    scores = {key: oriented(values) for key, values in points.items()}
    return [key for key, score in scores.items() if not any(dominates(other, score) for other in scores.values())]


def pareto(frame: pd.DataFrame, maximize: Sequence[str] = (), minimize: Sequence[str] = ()) -> pd.Series:
    """
    Whether each row of frame is on the Pareto front of the given columns, as a boolean Series on frame's index

    A row is on the front if no other row is at least as good in every column and better in one. A missing value is
    the worst possible. Works on any frame, such as summary(by="variant") or a table of your own.
    """
    columns = list(maximize) + list(minimize)
    if not columns:
        return pd.Series(True, index=frame.index)
    points: Dict[str, List[Optional[float]]] = {
        str(index): [None if pd.isna(value) else float(value) for value in row]
        for index, row in zip(frame.index, frame[columns].itertuples(index=False))
    }
    front = set(pareto_front(points, [True] * len(maximize) + [False] * len(minimize)))
    return pd.Series([str(index) in front for index in frame.index], index=frame.index, name="on_front")
