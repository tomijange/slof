"""The costs of a run over its evaluation window, see slof.evaluation.config.Cost"""

from typing import Optional

import numpy as np
import pandas as pd

from slof.evaluation.config import Cost
from slof.evaluation.indicators import counter_steps

JOULES_PER_KWH = 3.6e6


def intensity_at(records: pd.DataFrame, times: np.ndarray) -> np.ndarray:
    """The intensity in force at each time: that of the last record at or before it, the first before any record"""
    record_times = records["timestamp"].to_numpy(dtype=float)
    positions = np.searchsorted(record_times, times, side="right") - 1
    return records["intensity"].to_numpy(dtype=float)[np.clip(positions, 0, len(record_times) - 1)]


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
    steps = counter_steps(frame, start, end)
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
