"""
The SLIs of the runs and how well they attained the objectives of their SLOs, as frames with a run column

ExperimentResults reads the samples and caches the SLI data, these functions shape them, and it adds the key columns.
"""

from typing import Callable, Dict, List, Optional, Sequence, Union

import numpy as np
import pandas as pd

from slof.evaluation.data import EvaluationError, RunWindow
from slof.evaluation.indicators import SliData, sli_data
from slof.evaluation.objectives import ObjectiveInfo, attain, attainment_ratio
from slof.openslo import SloSet, duration_seconds, source_response

ATTAINMENT = ["slo", "objective", "label", "attained", "target", "met", "budget_used"]
"""The columns of attainment after the keys"""


def objectives_of(slos: Optional[SloSet], time_factor: float) -> List[ObjectiveInfo]:
    """Every objective of every SLO, in the order of the files. Time slices are divided by the time factor"""
    if slos is None:
        return []
    result = []
    for name, slo in slos.slos.items():
        indicator = slos.indicator(slo)
        several = len(slo.spec.objectives) > 1
        for index, objective in enumerate(slo.spec.objectives):
            window = objective.time_slice_window
            result.append(
                ObjectiveInfo(
                    slo=name,
                    index=index,
                    column=f"{name}#{index + 1}" if several else name,
                    label=objective.label(index),
                    sli=indicator.metadata.name,
                    kind="threshold" if indicator.spec.threshold_metric is not None else "ratio",
                    budgeting_method=slo.spec.budgeting_method,
                    op=objective.op,
                    value=objective.value,
                    target=objective.fraction,
                    objective=objective,
                    slice_seconds=duration_seconds(window) / (time_factor or 1) if window else None,
                )
            )
    return result


def sli_of_run(slos: SloSet, sli: str, run: RunWindow, samples: Callable[[str], pd.DataFrame]) -> Optional[SliData]:
    """
    The data of an SLI in the window of a run, None if the run recorded no samples for it

    samples gives the samples of a response for every run, as data.samples_of_runs reads them.
    """
    indicators = slos.indicators()
    if sli not in indicators:
        raise EvaluationError(f"no SLI {sli}, the SLIs are: {', '.join(indicators)}")
    indicator = indicators[sli]
    frames: Dict[str, pd.DataFrame] = {}
    for role, source in indicator.spec.sources():
        frame = samples(source_response(sli, role, source))
        frames[role] = frame[frame["run"] == run.id]
    return sli_data(indicator, frames, run.start, run.end)


def sli_frame(datas: Dict[int, Optional[SliData]]) -> pd.DataFrame:
    """
    An SLI by run over time: run, timestamp and value, and good and total for a ratioMetric of events

    value is the measured value of a thresholdMetric and the success ratio of a ratioMetric.
    """
    frames = []
    for run_id, data in datas.items():
        if data is None or data.empty:
            continue
        frame = data.frame.rename(columns={"time": "timestamp"})
        if data.kind == "counts":
            # a step without events, such as the empty one at the start of the window, has no ratio
            frame = frame[frame["total"] > 0]
            frame = frame.assign(value=(frame["good"] / frame["total"]).clip(upper=1))
        elif data.kind == "raw":
            frame = frame.rename(columns={"ratio": "value"})
        frames.append(frame.assign(run=run_id))
    return pd.concat(frames) if frames else pd.DataFrame(columns=["run", "timestamp", "value"])


def attainment_frame(
    runs: Sequence[RunWindow],
    objectives: Sequence[ObjectiveInfo],
    sli: Callable[[RunWindow, str], Optional[SliData]],
) -> pd.DataFrame:
    """Every run against every objective: run and the ATTAINMENT columns. sli gives the data of an SLI in a run"""
    rows = []
    for run in runs:
        for info in objectives:
            result = attain(sli(run, info.sli), info.budgeting_method, info.objective, run.start, info.slice_seconds)
            rows.append(
                {
                    "run": run.id,
                    "slo": info.slo,
                    "objective": info.column,
                    "label": info.label,
                    "attained": result.attained,
                    "target": result.target,
                    "met": result.met,
                    "budget_used": result.budget_used,
                }
            )
    return pd.DataFrame(rows, columns=["run"] + ATTAINMENT)


def attainment_curve(
    info: ObjectiveInfo,
    runs: Sequence[RunWindow],
    datas: Dict[int, Optional[SliData]],
    thresholds: Union[None, int, Sequence[float]] = None,
) -> pd.DataFrame:
    """
    How the attainment of a thresholdMetric objective changes with its threshold: run, threshold, attained

    thresholds are the values to try, or how many to place at quantiles of the observed values, 50 by default. The
    threshold as written is always among them. datas holds the SLI data of every run.
    """
    if info.kind != "threshold":
        raise EvaluationError(
            f"{info.column} has a ratioMetric: its threshold is part of the query, so only a thresholdMetric "
            "has an attainment curve"
        )
    columns = ["run", "threshold", "attained"]
    if thresholds is None or isinstance(thresholds, int):
        observed = np.concatenate(
            [data.frame["value"].to_numpy(dtype=float) for data in datas.values() if data is not None] or [np.array([])]
        )
        observed = observed[np.isfinite(observed)]
        if observed.size == 0:
            return pd.DataFrame(columns=columns)
        # quantiles put the thresholds where the values are, so a few outliers do not stretch them
        values = np.quantile(observed, np.linspace(0, 1, thresholds or 50))
    else:
        values = np.asarray(thresholds, dtype=float)
    values = np.unique(np.append(values, [info.value] if info.value is not None else []))
    rows = []
    for run in runs:
        data = datas[run.id]
        if data is None:
            continue
        for value in values:
            attained = attainment_ratio(
                data, info.budgeting_method, info.objective, run.start, info.slice_seconds, value=float(value)
            )
            rows.append({"run": run.id, "threshold": float(value), "attained": attained})
    return pd.DataFrame(rows, columns=columns)
