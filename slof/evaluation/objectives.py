"""
How well a run attained an objective, by the budgeting method of its SLO

- Occurrences: good events over all events in the window. For a thresholdMetric, the share of samples that meet
  op value. For raw, the mean success ratio.
- Timeslices: the window is cut into slices of timeSliceWindow from its start. A slice is good when its own ratio, as
  above, reaches timeSliceTarget. The attainment is the share of good slices.
- RatioTimeslices: the mean of the ratios of the slices.

The last slice may be shorter than timeSliceWindow. Slices without data are left out.
"""

import operator
from dataclasses import dataclass
from typing import Callable, Dict, Literal, Optional

import numpy as np
import pandas as pd

from slof.evaluation.indicators import SliData
from slof.openslo import BudgetingMethod, Objective, Operator

OPERATORS: Dict[Operator, Callable] = {"lt": operator.lt, "lte": operator.le, "gt": operator.gt, "gte": operator.ge}


@dataclass(frozen=True)
class ObjectiveInfo:
    """One objective of one SLO, and the column it gets in attainment and summary"""

    slo: str
    index: int
    column: str
    """The SLO's name, or <slo>#<n> for the n-th objective of an SLO with several"""
    label: str
    sli: str
    kind: Literal["ratio", "threshold"]
    budgeting_method: BudgetingMethod
    op: Optional[Operator]
    value: Optional[float]
    """The threshold of a thresholdMetric"""
    target: float
    objective: Objective
    slice_seconds: Optional[float]
    """The time slices on the run's timeline, which --time-factor sped up"""


@dataclass
class Attainment:
    attained: Optional[float]
    """The attainment as a fraction, None without data"""
    target: float
    met: bool
    budget_used: Optional[float]
    """Share of the error budget, 1 - target, used. Above 1 means the objective was missed"""


def _ratio(data: SliData, frame: pd.DataFrame, op: Optional[Operator], value: Optional[float]) -> Optional[float]:
    """The ratio of one slice, or of the whole window"""
    if frame.empty:
        return None
    if data.kind == "counts":
        total = float(frame["total"].sum())
        return min(1.0, float(frame["good"].sum()) / total) if total > 0 else None
    if data.kind == "raw":
        return float(frame["ratio"].mean())
    assert op is not None and value is not None
    return float(OPERATORS[op](frame["value"].to_numpy(dtype=float), value).mean())


def attainment_ratio(
    data: SliData,
    method: BudgetingMethod,
    objective: Objective,
    start: float,
    slice_seconds: Optional[float],
    value: Optional[float] = None,
) -> Optional[float]:
    """
    The attainment of an objective over a run's data, as a fraction

    value replaces the objective's threshold of a thresholdMetric, so the optimizer can try thresholds.
    """
    value = objective.value if value is None else value
    if method == "Occurrences" or slice_seconds is None:
        return _ratio(data, data.frame, objective.op, value)
    slices = np.floor((data.frame["time"] - start) / slice_seconds)
    ratios = [_ratio(data, part, objective.op, value) for _, part in data.frame.groupby(slices)]
    ratios = [ratio for ratio in ratios if ratio is not None]
    if not ratios:
        return None
    if method == "RatioTimeslices":
        return float(np.mean(ratios))
    assert objective.time_slice_target is not None
    return float(np.mean([ratio >= objective.time_slice_target for ratio in ratios]))


def attain(
    data: Optional[SliData],
    method: BudgetingMethod,
    objective: Objective,
    start: float,
    slice_seconds: Optional[float],
) -> Attainment:
    """The attainment of an objective, whether it was met and the error budget it used"""
    target = objective.fraction
    attained = attainment_ratio(data, method, objective, start, slice_seconds) if data is not None else None
    if attained is None:
        return Attainment(None, target, False, None)
    budget_used = (1 - attained) / (1 - target) if target < 1 else None
    return Attainment(attained, target, attained >= target, budget_used)
