"""
The frames behind the views of slof ui, without Dash or Plotly

Every function takes what slof.load, slof.logs and slof.experiments give and shapes it for one view, so the views
can be tested without a browser.
"""

import datetime
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from slof.evaluation import ExperimentResults, experiments, logs, pareto
from slof.evaluation.data import EvaluationError
from slof.evaluation.report import variant_folder
from slof.models import Run
from slof.openslo import dump
from slof.plot import variant_label

INTENSITY = "intensity"
"""The row of timelines with the carbon intensity a treatment recorded"""
MOST_LOG_LINES = 2000
"""How many lines of a log the logs view shows at most, the last ones"""


def _time(timestamp: Optional[float]) -> str:
    if timestamp is None or pd.isna(timestamp):
        return ""
    return datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")


# --- experiments and runs ----------------------------------------------------------------------------------------------


def experiment_options(engine: Engine) -> List[Dict[str, object]]:
    """One option per experiment of the database, the latest first: label and value, the id"""
    frame = experiments(engine)
    options: List[Dict[str, object]] = []
    for _, row in frame.iloc[::-1].iterrows():
        counts = ", ".join(
            f"{int(row[status])} {status}"
            for status in ("completed", "failed", "interrupted", "running")
            if status in row and not pd.isna(row[status])
        )
        factor = f", time factor {row['time_factor']:g}" if row["time_factor"] != 1 else ""
        spec = str(row["spec_path"]).rsplit("/", 1)[-1]
        label = f"{row['experiment']}: {spec}, {row['started_at']:%Y-%m-%d %H:%M}, {counts or 'no runs'}{factor}"
        options.append({"label": label, "value": int(row["experiment"])})
    return options


def run_table(engine: Engine, experiment: int) -> pd.DataFrame:
    """Every run of an experiment, also failed ones: run, number, repetition, variant, status, phase, error, times"""
    with Session(engine) as session:
        runs = session.scalars(select(Run).where(Run.experiment_id == experiment).order_by(Run.number)).all()
        rows = [
            {
                "run": run.id,
                "number": run.number,
                "repetition": run.repetition,
                "variant": variant_label(run.variant),
                "status": run.status.value,
                "phase": run.phase or "",
                "error": run.error or "",
                "started (UTC)": _time(run.started_at),
                "load (min)": round((run.load_end - run.load_start) / 60, 1)
                if run.load_start is not None and run.load_end is not None
                else None,
            }
            for run in runs
        ]
    columns = ["run", "number", "repetition", "variant", "status", "phase", "error", "started (UTC)", "load (min)"]
    return pd.DataFrame(rows, columns=columns)


# --- timelines ---------------------------------------------------------------------------------------------------------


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


def _number(value: float) -> str:
    return f"{value:.3g}"


def series(exp: ExperimentResults, row: str, variants: Optional[Sequence[str]] = None) -> Series:
    """The values of one row of the timelines for the runs of variants, every variant by default"""
    references: List[Reference] = []
    if row == INTENSITY:
        frame, label = exp.intensity().rename(columns={INTENSITY: "value"}), "carbon intensity (gCO₂eq/kWh)"
    elif row in exp.units:
        unit = exp.units[row]
        cost = next(cost for cost in exp.config.costs if cost.name == row)
        rate = unit if cost.aggregate == "mean" else ("W" if unit == "J" else f"{unit}/s" if unit else "per s")
        frame, label = exp.cost_series(row), f"{row} ({rate})" if rate else row
    else:
        objectives = [info for info in exp.objectives if info.sli == row]
        if not objectives:
            raise EvaluationError(f"no row {row}, the rows are: {', '.join(timeline_rows(exp))}")
        frame = exp.sli(row)
        ratio = objectives[0].kind == "ratio"
        label = f"{row} (success ratio)" if ratio else row
        for info in objectives:
            if info.kind == "threshold" and info.value is not None:
                references.append(Reference(info.value, f"SLO {info.op} {_number(info.value)}"))
            elif info.kind == "ratio":
                references.append(Reference(info.target, f"target {_number(info.target)}"))
    if variants is not None:
        frame = frame[frame["variant"].isin(variants)]
    frame = frame.assign(minutes=frame["t"] / 60).sort_values(["run", "t"]).reset_index(drop=True)
    return Series(row=row, label=label, frame=frame, references=references)


def band_segments(exp: ExperimentResults, variants: Sequence[str]) -> pd.DataFrame:
    """
    The bands a treatment recorded, such as those of carbon_autoscale, as spans of minutes per variant: variant, band,
    start and end. From the first run of every variant, as its repetitions replay the same curve
    """
    columns = ["variant", "band", "start", "end"]
    records = exp.records()
    if records.empty or "band" not in records:
        return pd.DataFrame(columns=columns)
    rows = []
    for variant in variants:
        part = records[(records["variant"] == variant) & records["band"].notna()]
        if part.empty:
            continue
        part = part[part["run"] == part["run"].min()]
        # every target is in the same band, so one band per evaluation
        steps = part.groupby("t", sort=True)["band"].max()
        end = float(exp.runs.loc[exp.runs["run"] == part["run"].iloc[0], "seconds"].iloc[0])
        times, bands = list(steps.index), list(steps.values)
        start = 0
        for index in range(1, len(times) + 1):
            if index == len(times) or bands[index] != bands[start]:
                stop = times[index] if index < len(times) else end
                rows.append(
                    {"variant": variant, "band": int(bands[start]), "start": times[start] / 60, "end": stop / 60}
                )
                start = index
    return pd.DataFrame(rows, columns=columns)


# --- trade-off ---------------------------------------------------------------------------------------------------------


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
    One row per variant: variant, label, facet, runs, the lowest and mean attainment of objective, the mean, lowest
    and highest cost, met, on_front (of every objective and cost) and on_view_front, the front of this objective
    against this cost inside its facet. Per facet, cheapest_met marks the cheapest variant whose lowest attainment
    reaches the objective's target, and knee the knee of the view front, see knee: the sweet spots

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
    columns = ["variant", "label", "facet", "runs", "attained", "attained_mean", "cost", "cost_min", "cost_max", "met"]
    columns += ["on_front", "on_view_front", "cheapest_met", "knee"]
    if baseline is not None:
        columns += ["saved", "saved_min", "saved_max", "attained_change"]
    if variants.empty:
        return pd.DataFrame(columns=columns)
    column = info.column
    frame = pd.DataFrame(
        {
            "variant": variants["variant"],
            "label": variants["variant"].map(variant_label),
            "facet": variants[facet].astype(str) if facet is not None else "",
            "runs": variants["runs"],
            "attained": variants[f"{column}.min"],
            "attained_mean": variants[column],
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


# --- refine ------------------------------------------------------------------------------------------------------------


def refined(exp: ExperimentResults, margin: float, front_only: bool = True, require_met: bool = False) -> pd.DataFrame:
    """
    The refined objectives of refine(), one row per variant and objective, of the variants on the front by default:
    variant, objective, lowest attainment, met, as written and refined
    """
    table = exp.refine(margin)
    columns = ["variant", "objective", "lowest attainment", "met", "as written", "refined"]
    if table.empty:
        return pd.DataFrame(columns=columns)
    if front_only:
        table = table[table["variant"].isin(exp.front(require_met=require_met))]

    def text(op: Optional[str], value: Optional[float], target: float) -> str:
        if value is None or pd.isna(value):
            return f"target {target:g}"
        return f"{op} {value:g}, target {target:g}"

    rows = [
        {
            "variant": variant_label(row["variant"]),
            "objective": row["objective"],
            "lowest attainment": row["attained_min"],
            "met": "yes" if row["met"] else "no",
            "as written": text(row["op"], row["value"], row["target"]),
            "refined": text(row["op"], row["refined_value"], row["refined_target"])
            if row["kind"] == "threshold"
            else text(None, None, row["refined_target"]),
        }
        for _, row in table.iterrows()
    ]
    return pd.DataFrame(rows, columns=columns)


def refined_file(exp: ExperimentResults, variant: str, margin: float) -> Tuple[str, str]:
    """The name and OpenSLO text of the SLOs refined for a variant, as slof evaluate writes them"""
    return f"slos-{variant_folder(variant)}.yaml", dump(exp.refined_slos(variant, margin))


# --- logs --------------------------------------------------------------------------------------------------------------


def log_options(frame: pd.DataFrame) -> List[Dict[str, object]]:
    """One option per stored container log of slof.logs: label and value, its position in frame"""
    options: List[Dict[str, object]] = []
    for position, row in enumerate(frame.to_dict("records")):
        previous = ", before the restart" if row["previous"] else ""
        label = (
            f"run {row['run']} ({row['status']}) {variant_label(str(row['variant']))}: "
            f"{row['pod']}/{row['container']}{previous}"
        )
        options.append({"label": label, "value": position})
    return options


def log_lines(frame: pd.DataFrame, position: int, pattern: str = "", most: int = MOST_LOG_LINES) -> Tuple[str, int]:
    """
    The lines of the container log at position in frame that match pattern, a regular expression, case ignored, at
    most the last most lines. Returns the text and how many lines matched
    """
    if not 0 <= position < len(frame):
        raise EvaluationError(f"no log {position}")
    lines = str(frame["text"].iloc[position]).splitlines()
    if pattern:
        try:
            expression = re.compile(pattern, re.IGNORECASE)
        except re.error as error:
            raise EvaluationError(f"not a regular expression: {error}") from error
        lines = [line for line in lines if expression.search(line)]
    return "\n".join(lines[-most:]), len(lines)


def experiment_logs(engine: Engine, experiment: int) -> pd.DataFrame:
    """slof.logs of an experiment, empty for a database written before oxn stored logs"""
    try:
        return logs(engine, experiment)
    except Exception as error:  # an older file without the table
        if "no such table" in str(error):
            return pd.DataFrame(columns=["run", "variant", "status", "pod", "container", "previous", "text"])
        raise
