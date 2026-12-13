"""
Reads what evaluation needs from the results database: the experiment, its runs with their windows, and what the
runs recorded. Every query of slof.evaluation is here, results.py only shapes the frames
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pandas as pd
from sqlalchemy import Engine, func, inspect, select
from sqlalchemy.orm import Session

from slof.evaluation.config import Window
from slof.models import (
    CarbonRecord,
    Experiment,
    LoadgenStat,
    Log,
    MetricSample,
    Response,
    Run,
    RunStatus,
    SloDocument,
    Span,
    Treatment,
    TreatmentRecord,
)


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
        if isinstance(data, dict) and isinstance(data.get("intensity"), (int, float)):
            records.append({"timestamp": timestamp, "intensity": float(data["intensity"])})
    frame = pd.DataFrame(records, columns=["timestamp", "intensity"])
    # all targets of one evaluation share its intensity
    return frame.drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)


def experiment_rows(engine: Engine) -> pd.DataFrame:
    """One row per experiment: experiment, spec_path, started_at, time_factor, runs_per_variant, runs per status"""
    with Session(engine) as session:
        counts: Dict[int, Dict[str, int]] = {}
        for experiment_id, status, count in session.execute(
            select(Run.experiment_id, Run.status, func.count()).group_by(Run.experiment_id, Run.status)
        ):
            counts.setdefault(experiment_id, {})[status.value] = count
        rows = [
            {
                "experiment": experiment.id,
                "spec_path": experiment.spec_path,
                "started_at": pd.Timestamp(experiment.started_at, unit="s", tz="UTC"),
                "time_factor": experiment.time_factor,
                "runs_per_variant": experiment.runs_per_variant,
                **counts.get(experiment.id, {}),
            }
            for experiment in session.scalars(select(Experiment).order_by(Experiment.id))
        ]
    return pd.DataFrame(rows)


def logs_of_experiment(engine: Engine, experiment_id: int) -> pd.DataFrame:
    """
    The container logs of every run of an experiment: run, variant, status, namespace, pod, container, previous,
    captured_at and text
    """
    query = (
        select(
            Log.run_id.label("run"),
            Run.variant,
            Run.status,
            Log.namespace,
            Log.pod,
            Log.container,
            Log.previous,
            Log.captured_at,
            Log.text,
        )
        .join(Run, Run.id == Log.run_id)
        .where(Run.experiment_id == experiment_id)
        .order_by(Log.run_id, Log.namespace, Log.pod, Log.container, Log.previous.desc())
    )
    frame = pd.read_sql(query, engine)
    # the members of RunStatus are str already, so astype(str) would keep them and print RunStatus.FAILED
    frame["status"] = frame["status"].map(lambda status: getattr(status, "value", status))
    frame["previous"] = frame["previous"].astype(bool)
    return frame


def responses_of_runs(engine: Engine, run_ids: List[int]) -> pd.DataFrame:
    """Every response the runs captured: response, type, runs that have it, rows over all runs"""
    query = (
        select(
            Response.name.label("response"),
            Response.type,
            func.count(Response.run_id).label("runs"),
            func.sum(Response.rows).label("rows"),
        )
        .where(Response.run_id.in_(run_ids))
        .group_by(Response.name, Response.type)
        .order_by(Response.name)
    )
    frame = pd.read_sql(query, engine)
    frame["type"] = frame["type"].astype(str)
    return frame


def spans_of_runs(engine: Engine, run_ids: List[int], response: str) -> pd.DataFrame:
    """The spans of a trace response: run, trace_id, span_id, operation, service, start_us, duration_us, timestamp"""
    query = select(
        Span.run_id.label("run"),
        Span.trace_id,
        Span.span_id,
        Span.operation,
        Span.service,
        Span.start_us,
        Span.duration_us,
    ).where(Span.run_id.in_(run_ids), Span.response_name == response)
    frame = pd.read_sql(query, engine)
    frame["timestamp"] = frame["start_us"] / 1e6
    return frame


def treatments_of_runs(engine: Engine, run_ids: List[int]) -> pd.DataFrame:
    """Every treatment of the runs: run, treatment, action, stage, params (a dict), started_at, ended_at"""
    query = select(
        Treatment.run_id.label("run"),
        Treatment.name.label("treatment"),
        Treatment.action,
        Treatment.stage,
        Treatment.params,
        Treatment.started_at,
        Treatment.ended_at,
    ).where(Treatment.run_id.in_(run_ids))
    return pd.read_sql(query, engine)


def records_of_runs(engine: Engine, run_ids: List[int], treatment: Optional[str] = None) -> pd.DataFrame:
    """What the treatments of the runs recorded: run, treatment, timestamp, data (a dict), by run and time"""
    query = select(
        TreatmentRecord.run_id.label("run"),
        TreatmentRecord.treatment_name.label("treatment"),
        TreatmentRecord.timestamp,
        TreatmentRecord.data,
    ).where(TreatmentRecord.run_id.in_(run_ids))
    if treatment is not None:
        query = query.where(TreatmentRecord.treatment_name == treatment)
    return pd.read_sql(query.order_by(TreatmentRecord.run_id, TreatmentRecord.timestamp), engine)


def loadgen_of_runs(engine: Engine, run_ids: List[int]) -> pd.DataFrame:
    """The request statistics of the load generator per endpoint: run, method, name, requests, failures, times"""
    query = select(
        LoadgenStat.run_id.label("run"),
        LoadgenStat.method,
        LoadgenStat.name,
        LoadgenStat.requests,
        LoadgenStat.failures,
        LoadgenStat.avg_response_time,
        LoadgenStat.min_response_time,
        LoadgenStat.max_response_time,
        LoadgenStat.median_response_time,
    ).where(LoadgenStat.run_id.in_(run_ids))
    return pd.read_sql(query, engine)
