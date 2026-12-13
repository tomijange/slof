"""Reads what evaluation needs from the results database: the experiment, its runs with their windows, and samples"""

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pandas as pd
from sqlalchemy import Engine, inspect, select
from sqlalchemy.orm import Session

from slof.evaluation.config import Window
from slof.models import CarbonRecord, Experiment, MetricSample, Run, RunStatus, SloDocument, Treatment, TreatmentRecord


class EvaluationError(ValueError):
    """The database lacks what an evaluation needs"""


@dataclass
class RunWindow:
    """A completed run and the window it is evaluated over"""

    id: int
    number: int
    repetition: int
    variant: str
    factors: Dict[str, Any]
    start: float
    end: float
    treatments: List[str] = field(default_factory=list)
    """The load-stage treatments the window covers"""

    @property
    def seconds(self) -> float:
        return self.end - self.start


@dataclass
class ExperimentData:
    id: int
    spec_path: str
    spec_yaml: str
    time_factor: float
    runs_per_variant: int
    runs: List[RunWindow]
    skipped: List[str]
    """Runs that are not evaluated, with the reason"""
    slo_texts: Dict[str, str]
    """The stored OpenSLO files, by path"""


def stored_slo_texts(engine: Engine, experiment_id: int) -> Dict[str, str]:
    """The OpenSLO files stored with an experiment, by path. Files written before SLOF stored them have no such table"""
    if not inspect(engine).has_table(SloDocument.__tablename__):
        return {}
    with Session(engine) as session:
        documents = session.scalars(select(SloDocument).where(SloDocument.experiment_id == experiment_id)).all()
        return {document.path: document.yaml for document in documents}


def latest_experiment(engine: Engine) -> int:
    with Session(engine) as session:
        experiment_id = session.scalar(select(Experiment.id).order_by(Experiment.id.desc()).limit(1))
    if experiment_id is None:
        raise EvaluationError("the database holds no experiment")
    return experiment_id


def _window(run: Run, treatments: List[Treatment], window: Window) -> Optional[RunWindow]:
    if run.load_start is None or run.load_end is None:
        return None
    start, end, names = run.load_start, run.load_end, []
    if window == "treatment":
        load = [t for t in treatments if t.stage == "load" and t.started_at is not None]
        if load:
            start = min(t.started_at for t in load if t.started_at is not None)
            end = max(t.ended_at if t.ended_at is not None else run.load_end for t in load)
            names = [t.name for t in load]
    if end <= start:
        return None
    return RunWindow(
        id=run.id,
        number=run.number,
        repetition=run.repetition,
        variant=run.variant,
        factors=dict(run.factors),
        start=start,
        end=end,
        treatments=names,
    )


def load_experiment(engine: Engine, experiment_id: int, window: Window) -> ExperimentData:
    """The experiment with its completed runs. Runs that failed or have no load window are skipped and listed"""
    with Session(engine) as session:
        experiment = session.get(Experiment, experiment_id)
        if experiment is None:
            raise EvaluationError(f"the database holds no experiment {experiment_id}")
        runs, skipped = [], []
        for run in experiment.runs:
            if run.status != RunStatus.COMPLETED:
                skipped.append(f"run {run.id} ({run.variant or 'no matrix'}): {run.status.value}")
                continue
            evaluated = _window(run, list(run.treatments), window)
            if evaluated is None:
                skipped.append(f"run {run.id} ({run.variant or 'no matrix'}): no load window")
                continue
            runs.append(evaluated)
        return ExperimentData(
            id=experiment.id,
            spec_path=experiment.spec_path,
            spec_yaml=experiment.spec_yaml,
            time_factor=experiment.time_factor,
            runs_per_variant=experiment.runs_per_variant,
            runs=runs,
            skipped=skipped,
            slo_texts=stored_slo_texts(engine, experiment_id),
        )


def samples(engine: Engine, run_id: int, response: str) -> pd.DataFrame:
    """The samples of a metric response: timestamp, value, labels (a dict). Empty if the run did not record it"""
    return samples_of_runs(engine, [run_id], response).drop(columns="run")


def samples_of_runs(engine: Engine, run_ids: List[int], response: str) -> pd.DataFrame:
    """The samples of a metric response in several runs, in one query: run, timestamp, value, labels (a dict)"""
    query = select(
        MetricSample.run_id.label("run"), MetricSample.timestamp, MetricSample.value, MetricSample.labels
    ).where(MetricSample.run_id.in_(run_ids), MetricSample.response_name == response)
    frame = pd.read_sql(query, engine)
    frame["labels"] = frame["labels"].map(lambda labels: json.loads(labels) if isinstance(labels, str) else labels)
    return frame.sort_values(["run", "timestamp"], kind="stable").reset_index(drop=True)


def carbon_records(engine: Engine, run_ids: List[int]) -> pd.DataFrame:
    """
    The evaluations of experiment.carbon of several runs, in one query: run, timestamp, trace_time, intensity and
    applied, whether treatments with bands took the band of a change there
    """
    query = select(
        CarbonRecord.run_id.label("run"),
        CarbonRecord.timestamp,
        CarbonRecord.trace_time,
        CarbonRecord.intensity,
        CarbonRecord.applied_at,
    ).where(CarbonRecord.run_id.in_(run_ids))
    frame = pd.read_sql(query, engine)
    frame["applied"] = frame["applied_at"].notna()
    frame = frame.drop(columns=["applied_at"])
    return frame.sort_values(["run", "timestamp"], kind="stable").reset_index(drop=True)


def intensity_records(engine: Engine, run_id: int) -> pd.DataFrame:
    """
    timestamp and intensity the run replayed: its evaluations of experiment.carbon, or in experiments from before the
    carbon section, the treatment records that carry an intensity, such as carbon_autoscale's
    """
    with Session(engine) as session:
        carbon = session.execute(
            select(CarbonRecord.timestamp, CarbonRecord.intensity)
            .where(CarbonRecord.run_id == run_id)
            .order_by(CarbonRecord.timestamp)
        ).all()
    if carbon:
        return pd.DataFrame([{"timestamp": t, "intensity": i} for t, i in carbon], columns=["timestamp", "intensity"])
    with Session(engine) as session:
        rows = session.execute(
            select(TreatmentRecord.timestamp, TreatmentRecord.data).where(TreatmentRecord.run_id == run_id)
        ).all()
    records = []
    for timestamp, data in rows:
        data = json.loads(data) if isinstance(data, str) else data
        if isinstance(data, dict) and isinstance(data.get("intensity"), (int, float)):
            records.append({"timestamp": timestamp, "intensity": float(data["intensity"])})
    frame = pd.DataFrame(records, columns=["timestamp", "intensity"])
    # all targets of one evaluation share its intensity
    return frame.drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
