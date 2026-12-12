"""
Turns the stored samples of an SLI into what its objectives are evaluated on, for one run and window

- ratioMetric with good or bad and total: good and total events per step. With counter: true, the queries return
  counters and the events are what they grew by. Otherwise they return rates per second, such as sum(rate(...)), and
  the events are the rate times the step.
- ratioMetric with raw: the success ratio per sample. A failure ratio is turned into a success ratio.
- thresholdMetric: the value per sample. Every sample of every series is one occurrence.

A query that returns several series is summed over them, except a thresholdMetric and raw, whose samples stay apart.
"""

from dataclasses import dataclass
from typing import Dict, Literal, Optional

import numpy as np
import pandas as pd

from slof.openslo import InlineSli


@dataclass
class SliData:
    kind: Literal["counts", "raw", "threshold"]
    frame: pd.DataFrame
    """counts: time, good, total. raw: time, ratio. threshold: time, value. time is in seconds since the epoch"""

    @property
    def empty(self) -> bool:
        return self.frame.empty


def _labels_key(labels: object) -> str:
    return repr(sorted(labels.items())) if isinstance(labels, dict) else ""


def counter_steps(frame: pd.DataFrame, start: float, end: float) -> pd.DataFrame:
    """
    What a counter grew by between consecutive samples in [start, end], summed over its series: since and time (the
    start and end of the step) and increase

    The last sample before start is the base of the first step, which counts for its part after start. A step where a series dropped, because the pod that
    counted went away or restarted, gets the rate interpolated from the steps around it instead of the drop.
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
        seconds = np.diff(times)
        increase = np.diff(values)
        rate = pd.Series(np.where(increase >= 0, increase / np.where(seconds > 0, seconds, np.nan), np.nan))
        rate = rate.interpolate(limit_direction="both").fillna(0.0)
        # the step from the base sample only counts for the part of it inside the window
        since = np.maximum(times[:-1], start)
        inside = np.clip(times[1:] - since, 0, None)
        steps.append(pd.DataFrame({"since": since, "time": times[1:], "increase": rate.to_numpy() * inside}))
    if not steps:
        return pd.DataFrame(columns=["since", "time", "increase"], dtype=float)
    return pd.concat(steps).groupby("time", as_index=False).agg(since=("since", "min"), increase=("increase", "sum"))


def rate_steps(frame: pd.DataFrame, start: float, end: float) -> pd.DataFrame:
    """Events of a rate per second in [start, end], summed over its series: time and increase, the rate times the step"""
    frame = frame.dropna(subset=["value"])
    frame = frame[(frame.timestamp >= start) & (frame.timestamp <= end)]
    if frame.empty:
        return pd.DataFrame(columns=["time", "increase"], dtype=float)
    summed = frame.groupby("timestamp", as_index=False)["value"].sum()
    times = summed.timestamp.to_numpy(dtype=float)
    seconds = np.diff(times)
    step = float(np.median(seconds)) if len(seconds) else end - start
    durations = np.concatenate([[step], seconds])
    return pd.DataFrame({"time": times, "increase": summed["value"].to_numpy(dtype=float) * durations})


def _in_window(frame: pd.DataFrame, start: float, end: float) -> pd.DataFrame:
    frame = frame.dropna(subset=["value"])
    return frame[(frame.timestamp >= start) & (frame.timestamp <= end)]


def sli_data(indicator: InlineSli, frames: Dict[str, pd.DataFrame], start: float, end: float) -> Optional[SliData]:
    """
    The data of an SLI over [start, end] from the samples of its queries, given by role: value, good, bad, total, raw

    None if a query recorded no samples at all in the run, for example because its response is missing.
    """
    if any(frame.empty for frame in frames.values()):
        return None
    spec = indicator.spec
    if spec.threshold_metric is not None:
        values = _in_window(frames["value"], start, end)
        return SliData("threshold", pd.DataFrame({"time": values.timestamp.to_numpy(), "value": values["value"]}))
    ratio = spec.ratio_metric
    assert ratio is not None
    if ratio.raw is not None:
        raw = _in_window(frames["raw"], start, end)
        success = raw["value"].clip(0, 1)
        if ratio.raw_type == "failure":
            success = 1 - success
        return SliData("raw", pd.DataFrame({"time": raw.timestamp.to_numpy(), "ratio": success.to_numpy()}))
    steps = counter_steps if ratio.counter else rate_steps
    total = steps(frames["total"], start, end).rename(columns={"increase": "total"})
    role = "good" if ratio.good is not None else "bad"
    events = steps(frames[role], start, end).rename(columns={"increase": role})
    merged = total.merge(events, on="time", how="outer").fillna(0.0).sort_values("time")
    if role == "bad":
        merged["good"] = merged["total"] - merged["bad"]
    merged["good"] = merged["good"].clip(lower=0)
    return SliData("counts", merged[["time", "good", "total"]].reset_index(drop=True))
