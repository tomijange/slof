"""
The frames behind the views of slof ui, without Dash or Plotly

Every function takes what slof.load, slof.logs and slof.experiments give and shapes it for one view, so the views
can be tested without a browser. The timelines and the trade-off come from slof.views, which slof.plot draws as well.
"""

import datetime
import re
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from slof.evaluation import ExperimentResults, experiments, logs
from slof.evaluation.data import EvaluationError
from slof.evaluation.report import variant_folder
from slof.models import Run
from slof.openslo import dump
from slof.views import variant_label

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
