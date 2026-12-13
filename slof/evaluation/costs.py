"""The costs of a run over its evaluation window, see slof.evaluation.config.Cost"""

from typing import Callable, Optional, Sequence

import numpy as np
import pandas as pd

from slof.evaluation.config import Cost
from slof.evaluation.data import RunWindow
from slof.evaluation.indicators import _labels_key, counter_steps

JOULES_PER_KWH = 3.6e6


def intensity_at(records: pd.DataFrame, times: np.ndarray) -> np.ndarray:
    """The intensity in force at each time: that of the last record at or before it, the first before any record"""
    record_times = records["timestamp"].to_numpy(dtype=float)
    positions = np.searchsorted(record_times, times, side="right") - 1
    return records["intensity"].to_numpy(dtype=float)[np.clip(positions, 0, len(record_times) - 1)]


def gauge_steps(frame: pd.DataFrame, start: float, end: float) -> pd.DataFrame:
    """
    A gauge of a rate per second integrated between consecutive samples in [start, end], summed over its series, in
    the columns of counter_steps: since, time and increase

    Each step gets the mean of its two samples times its seconds, such as joules for watts. The last sample before
    start is the base of the first step, which counts for its part after start.
    """
    steps = []
    for _, series in frame.dropna(subset=["value"]).groupby(frame["labels"].map(_labels_key), sort=False):
        series = series.sort_values("timestamp")
        before = series[series.timestamp < start].tail(1)
        series = pd.concat([before, series[(series.timestamp >= start) & (series.timestamp <= end)]])
        if len(series) < 2:
            continue
        times = series.timestamp.to_numpy(dtype=float)
        values = series["value"].to_numpy(dtype=float)
        since = np.maximum(times[:-1], start)
        inside = np.clip(times[1:] - since, 0, None)
        steps.append(
            pd.DataFrame({"since": since, "time": times[1:], "increase": (values[:-1] + values[1:]) / 2 * inside})
        )
    if not steps:
        return pd.DataFrame(columns=["since", "time", "increase"], dtype=float)
    return pd.concat(steps).groupby("time", as_index=False).agg(since=("since", "min"), increase=("increase", "sum"))


def steps_of(cost: Cost, frame: pd.DataFrame, start: float, end: float) -> pd.DataFrame:
    """The steps of an increase or carbon cost: of a counter, or of a gauge integrated over time"""
    return gauge_steps(frame, start, end) if cost.gauge else counter_steps(frame, start, end)


def aggregate(cost: Cost, frame: pd.DataFrame, start: float, end: float, intensity: pd.DataFrame) -> Optional[float]:
    """
    The cost of one run from the samples of its response

    intensity holds timestamp and intensity of the run's treatment records, empty if it has none. None if the response
    recorded nothing in the window, or for carbon if neither the records nor the cost give an intensity.
    """
    if cost.aggregate == "mean":
        window = frame.dropna(subset=["value"])
        window = window[(window.timestamp >= start) & (window.timestamp <= end)]
        if window.empty:
            return None
        return float(window.groupby("timestamp")["value"].sum().mean())
    steps = steps_of(cost, frame, start, end)
    if steps.empty:
        return None
    if cost.aggregate == "increase":
        return float(steps["increase"].sum())
    if intensity.empty:
        if cost.intensity is None:
            return None
        return float(steps["increase"].sum()) / JOULES_PER_KWH * cost.intensity
    # the intensity in force while a step's energy was used, at the middle of the step
    middles = (steps["since"].to_numpy(dtype=float) + steps["time"].to_numpy(dtype=float)) / 2
    return float((steps["increase"].to_numpy(dtype=float) * intensity_at(intensity, middles)).sum() / JOULES_PER_KWH)


def series(
    cost: Cost, frame: pd.DataFrame, start: float, end: float, intensity: pd.DataFrame
) -> Optional[pd.DataFrame]:
    """
    The cost of one run over time, inside [start, end]: timestamp and value

    value is the rate of an increase or carbon cost per second, such as watts for joules, and the gauge summed over
    its series for a mean cost. Summed over the window, rate times step gives aggregate. None for carbon if neither
    intensity nor the cost give an intensity.
    """
    if cost.aggregate == "mean":
        inside = frame.dropna(subset=["value"])
        inside = inside[(inside.timestamp >= start) & (inside.timestamp <= end)]
        return inside.groupby("timestamp", as_index=False)["value"].sum()
    steps = steps_of(cost, frame, start, end)
    seconds = (steps["time"] - steps["since"]).where(lambda s: s > 0)
    rate = steps["increase"] / seconds
    if cost.aggregate == "carbon":
        if not intensity.empty:
            middles = ((steps["since"] + steps["time"]) / 2).to_numpy(dtype=float)
            rate = rate * intensity_at(intensity, middles) / JOULES_PER_KWH
        elif cost.intensity is not None:
            rate = rate * cost.intensity / JOULES_PER_KWH
        else:
            return None
    return pd.DataFrame({"timestamp": steps["time"], "value": rate})


Intensity = Callable[[int], pd.DataFrame]
"""The intensity records a run's carbon is weighed with, by run id"""


def _intensity_of(cost: Cost, run_id: int, intensity: Intensity) -> pd.DataFrame:
    return intensity(run_id) if cost.aggregate == "carbon" else pd.DataFrame()


def of_runs(
    costs: Sequence[Cost], runs: Sequence[RunWindow], samples: Callable[[Cost], pd.DataFrame], intensity: Intensity
) -> pd.DataFrame:
    """
    Every cost of every run over its window: run and one column per cost

    samples gives the samples of a cost's response for every run, intensity is only read for carbon costs.
    """
    rows = []
    for run in runs:
        row = {"run": run.id}
        for cost in costs:
            frame = samples(cost)
            row[cost.name] = aggregate(
                cost, frame[frame["run"] == run.id], run.start, run.end, _intensity_of(cost, run.id, intensity)
            )
        rows.append(row)
    return pd.DataFrame(rows, columns=["run"] + [cost.name for cost in costs])


def series_of_runs(cost: Cost, runs: Sequence[RunWindow], samples: pd.DataFrame, intensity: Intensity) -> pd.DataFrame:
    """A cost of every run over time, inside the run's window: run, timestamp and value, see series"""
    frames = []
    for run in runs:
        frame = samples[samples["run"] == run.id]
        rates = series(cost, frame, run.start, run.end, _intensity_of(cost, run.id, intensity))
        if rates is not None:
            frames.append(rates.assign(run=run.id))
    return pd.concat(frames) if frames else pd.DataFrame(columns=["run", "timestamp", "value"])
