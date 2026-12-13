"""
Which part of the carbon intensity curve each run replayed, and the intensity of another part on a run's timeline

A spec's experiment.carbon replays a window of an intensity trace, such as one day, and every run stores each
evaluation in carbon_record: its real time, trace_time, the seconds into the window, and the intensity. A run whose
treatments only record the curve does the same whatever day it replays, so its energy can be weighed with the curve
of another day afterwards: at each of its evaluations, the intensity the other day has at the same trace_time. A run
whose treatments follow the bands acts on its day, so only the day it replayed weighs it.

The day of a run is intensity.start of the stored spec, with the placeholders of the matrix resolved from the run's
factors, as oxn resolves them. slof does not import oxn, so this repeats the small part of it that resolves a value.
"""

import datetime
import re
from typing import Any, Dict, Optional, Sequence

import numpy as np
import pandas as pd

from slof.evaluation.data import RunWindow

PLACEHOLDER = re.compile(r"\$\{\{\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_-]+)*)\s*\}\}")
"""A placeholder like ${{ setup.day }}, as oxn.core.matrix matches it"""
TRACE_START = "start of the trace"
"""The label of the curve of a spec whose intensity has no start"""


def _text(value: Any) -> str:
    """A scalar as YAML gives it, in a level name or a longer string: timestamps in ISO form"""
    if isinstance(value, datetime.datetime):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, datetime.date):
        return value.isoformat()
    return str(value)


def _level(matrix: Dict[str, Any], axis: str, factors: Dict[str, Any]) -> Any:
    """What the placeholder of an axis stands for in a run: its level's value, or the level itself for a list axis"""
    if axis not in factors:
        raise KeyError(axis)
    level = factors[axis]
    levels = matrix.get(axis)
    if isinstance(levels, dict) and _text(level) in {_text(name) for name in levels}:
        return next(value for name, value in levels.items() if _text(name) == _text(level))
    return level


def resolve(value: Any, matrix: Dict[str, Any], factors: Dict[str, Any]) -> Any:
    """
    value with the placeholders of the matrix replaced by what they stand for in a run with factors. A placeholder
    that is the whole value gives the value as it is, one inside a longer string its text. KeyError if a placeholder
    names an axis or a path the run does not have
    """
    if not isinstance(value, str):
        return value

    def lookup(path: str) -> Any:
        axis, *keys = path.split(".")
        found = _level(matrix, axis, factors)
        for key in keys:
            if not isinstance(found, dict) or key not in found:
                raise KeyError(path)
            found = found[key]
        return found

    whole = PLACEHOLDER.fullmatch(value.strip())
    if whole:
        return lookup(whole.group(1))
    return PLACEHOLDER.sub(lambda match: _text(lookup(match.group(1))), value)


def label(start: Any) -> str:
    """The name of a replayed curve by its start: the date alone for a start at midnight"""
    if start is None:
        return TRACE_START
    text = _text(start)
    try:
        time = pd.Timestamp(text)
    except ValueError:
        return text
    if time.hour == time.minute == time.second == 0 and time.microsecond == 0:
        return time.strftime("%Y-%m-%d")
    return text


def replayed(spec: Dict[str, Any], factors: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    The curve a run with factors replayed, by the stored spec: label, and follow, whether its bands follow the
    intensity, mode follow, or hold, mode fixed. None for a spec without a carbon section
    """
    experiment = spec.get("experiment") if isinstance(spec, dict) else None
    carbon = experiment.get("carbon") if isinstance(experiment, dict) else None
    if not isinstance(carbon, dict):
        return None
    matrix = spec.get("matrix") or {}
    intensity = carbon.get("intensity") or {}
    try:
        start = resolve(intensity.get("start"), matrix, factors)
        mode = resolve(carbon.get("mode", "follow"), matrix, factors)
    except KeyError:
        return None
    return {"curve": label(start), "follow": (mode or "follow") == "follow"}


def replayed_runs(spec: Dict[str, Any], runs: Sequence[RunWindow], records: pd.DataFrame) -> pd.DataFrame:
    """
    The curve every run replayed: run, curve and follows, whether its treatments followed the bands of the curve

    records are the carbon records of the runs, as data.carbon_records reads them. A run without records is left out.
    """
    applied = set(records.loc[records["applied"], "run"])
    recorded = set(records["run"])
    rows = []
    for run in runs:
        curve = replayed(spec, run.factors)
        if curve is None or run.id not in recorded:
            continue
        rows.append({"run": run.id, "curve": curve["curve"], "follows": curve["follow"] and run.id in applied})
    return pd.DataFrame(rows, columns=["run", "curve", "follows"])


def weighed_with(own: pd.DataFrame, reference: pd.DataFrame) -> pd.DataFrame:
    """
    The intensity of the reference curve on a run's timeline: at each timestamp of own, the intensity reference has
    at own's trace_time, the last evaluation at or before it. own and reference have timestamp, trace_time and
    intensity. Returns timestamp and intensity, empty if either is
    """
    if own.empty or reference.empty:
        return pd.DataFrame(columns=["timestamp", "intensity"])
    reference = reference.sort_values("trace_time")
    times = reference["trace_time"].to_numpy(dtype=float)
    positions = np.searchsorted(times, own["trace_time"].to_numpy(dtype=float), side="right") - 1
    values = reference["intensity"].to_numpy(dtype=float)[np.clip(positions, 0, len(times) - 1)]
    return pd.DataFrame({"timestamp": own["timestamp"].to_numpy(dtype=float), "intensity": values}).reset_index(
        drop=True
    )
