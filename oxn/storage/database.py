"""
Purpose: Stores what experiments measure in the SQLite database of SLOF results.
Functionality: Records experiments with their OpenSLO files and runs, and writes responses, treatments, the records of treatments, the
    request statistics of the load generator and container logs as rows of the models in slof.models.
Connection: The Engine writes every run through it. Evaluation reads the database with the slof package, not oxn.
"""

import logging
from typing import Any, Dict, Iterable, List, Optional, Sequence

import pandas as pd
from sqlalchemy import insert, update
from sqlalchemy.orm import Session

from oxn.common.utils import utc_timestamp
from oxn.models.workload import ContainerLog
from oxn.observability.responses import MetricResponseVariable, TraceResponseVariable
from slof.database import connect
from slof.models import (
    CarbonRecord,
    Experiment,
    LoadgenStat,
    Log,
    MetricSample,
    Response,
    ResponseType,
    Run,
    RunStatus,
    SloDocument,
    Span,
    Treatment,
    TreatmentRecord,
)

logger = logging.getLogger(__name__)


def _number(value: Any) -> Optional[float]:
    """A metric value as a float, None if Prometheus sent something that is not a number"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if number != number else number


class Database:
    """
    The SQLite file oxn writes experiments, runs and what they measured to

    Creates the file and its tables if they do not exist, and appends to them otherwise. Every method is its own
    transaction, so an interrupted series keeps the runs it finished.
    """

    def __init__(self, path: str):
        self.path = path
        self.engine = connect(path)

    def close(self) -> None:
        self.engine.dispose()

    def start_experiment(
        self,
        spec_path: str,
        spec_yaml: str,
        runs_per_variant: int,
        only: Sequence[str],
        time_factor: float,
        slo_texts: Optional[Dict[str, str]] = None,
    ) -> int:
        """Record a new experiment with the text of its OpenSLO files by path, and return its id"""
        experiment = Experiment(
            spec_path=spec_path,
            spec_yaml=spec_yaml,
            runs_per_variant=runs_per_variant,
            only=list(only),
            time_factor=time_factor,
            started_at=utc_timestamp(),
        )
        with Session(self.engine) as session, session.begin():
            session.add(experiment)
            session.flush()
            session.add_all(
                SloDocument(experiment_id=experiment.id, path=path, yaml=text)
                for path, text in (slo_texts or {}).items()
            )
            return experiment.id

    def end_experiment(self, experiment_id: int) -> None:
        with Session(self.engine) as session, session.begin():
            session.execute(update(Experiment).where(Experiment.id == experiment_id).values(ended_at=utc_timestamp()))

    def start_run(self, experiment_id: int, number: int, repetition: int, variant: str, factors: Dict[str, Any]) -> int:
        """Record a new run with the status running and return its id"""
        run = Run(
            experiment_id=experiment_id,
            number=number,
            repetition=repetition,
            variant=variant,
            factors=factors,
            status=RunStatus.RUNNING,
            started_at=utc_timestamp(),
        )
        with Session(self.engine) as session, session.begin():
            session.add(run)
            session.flush()
            return run.id

    def set_load(self, run_id: int, load_start: Optional[float], load_end: Optional[float]) -> None:
        """Record when the load generator started and stopped"""
        with Session(self.engine) as session, session.begin():
            session.execute(update(Run).where(Run.id == run_id).values(load_start=load_start, load_end=load_end))

    def end_run(self, run_id: int, status: RunStatus, phase: Optional[str] = None, error: Optional[str] = None) -> None:
        """Record how a run ended, and for a failed or interrupted run, in which phase"""
        with Session(self.engine) as session, session.begin():
            session.execute(
                update(Run)
                .where(Run.id == run_id)
                .values(status=status, phase=phase, error=error, ended_at=utc_timestamp())
            )

    def write_treatments(self, run_id: int, rows: Iterable[Dict[str, Any]]) -> None:
        """Record the treatments of a run: name, action, stage, params, started_at and ended_at"""
        with Session(self.engine) as session, session.begin():
            session.add_all(Treatment(run_id=run_id, **row) for row in rows)

    def write_treatment_records(self, run_id: int, treatment: str, records: pd.DataFrame) -> int:
        """Store what a treatment recorded, one row per record with its timestamp and the other columns as data"""
        others = [column for column in records.columns if column != "timestamp"]
        rows = [
            {"run_id": run_id, "treatment_name": treatment, "timestamp": float(timestamp), "data": data}
            for timestamp, data in zip(records["timestamp"], records[others].to_dict("records"))
        ]
        self._insert(TreatmentRecord, rows)
        return len(rows)

    def write_response(self, run_id: int, response: MetricResponseVariable | TraceResponseVariable) -> int:
        """Store the observed data of a response: samples of a metric, spans of a trace. Returns the rows written"""
        assert response.data is not None
        if isinstance(response, MetricResponseVariable):
            kind, model, rows = ResponseType.METRIC, MetricSample, self._metric_rows(run_id, response)
        else:
            kind, model, rows = ResponseType.TRACE, Span, self._span_rows(run_id, response)
        with Session(self.engine) as session, session.begin():
            session.add(
                Response(
                    run_id=run_id,
                    name=response.name,
                    type=kind,
                    observed_from=response.start,
                    observed_to=response.end,
                    rows=len(rows),
                )
            )
            session.flush()
            if rows:
                session.execute(insert(model), rows)
        return len(rows)

    @staticmethod
    def _metric_rows(run_id: int, response: MetricResponseVariable) -> List[Dict[str, Any]]:
        frame = response.data
        assert frame is not None
        labels = [column for column in frame.columns if column not in ("timestamp", response.metric_name)]
        return [
            {
                "run_id": run_id,
                "response_name": response.name,
                "timestamp": float(timestamp),
                "value": _number(value),
                "labels": label_values,
            }
            for timestamp, value, label_values in zip(
                frame["timestamp"], frame[response.metric_name], frame[labels].to_dict("records")
            )
        ]

    @staticmethod
    def _span_rows(run_id: int, response: TraceResponseVariable) -> List[Dict[str, Any]]:
        frame = response.data
        assert frame is not None
        return [
            {
                "run_id": run_id,
                "response_name": response.name,
                "trace_id": trace_id,
                "span_id": span_id,
                "operation": operation,
                "service": service,
                "start_us": int(start),
                "duration_us": int(duration),
            }
            for trace_id, span_id, operation, service, start, duration in zip(
                frame["trace_id"],
                frame["span_id"],
                frame["operation"],
                frame["service_name"],
                frame["start_time"],
                frame["duration"],
            )
        ]

    def write_loadgen_stats(self, run_id: int, stats: Iterable[Dict[str, Any]]) -> int:
        """Store the request statistics of the load generator, one row per endpoint and method"""
        rows = [
            {
                "run_id": run_id,
                "method": entry.get("method"),
                "name": entry["name"],
                "requests": entry["num_requests"],
                "failures": entry["num_failures"],
                "avg_response_time": _number(entry.get("avg_response_time")),
                "min_response_time": _number(entry.get("min_response_time")),
                "max_response_time": _number(entry.get("max_response_time")),
                "median_response_time": _number(entry.get("median_response_time")),
            }
            for entry in stats
        ]
        self._insert(LoadgenStat, rows)
        return len(rows)

    def write_carbon_records(self, run_id: int, records: pd.DataFrame) -> int:
        """Store the evaluations of the carbon curve of a run, see ExperimentRunner.carbon_records"""
        rows = [
            {
                "run_id": run_id,
                "timestamp": float(row["timestamp"]),
                "trace_time": float(row["trace_time"]),
                "intensity": float(row["intensity"]),
                "wanted_band": int(row["wanted_band"]),
                "band": int(row["band"]),
                "change": bool(row["change"]),
                "applied_at": _number(row["applied_at"]),
            }
            for row in records.to_dict("records")
        ]
        self._insert(CarbonRecord, rows)
        return len(rows)

    def write_logs(self, run_id: int, logs: Iterable[ContainerLog]) -> int:
        """Store container logs of a run, one row per container and run of it. Returns the rows written"""
        captured_at = utc_timestamp()
        rows = [
            {
                "run_id": run_id,
                "namespace": log.namespace,
                "pod": log.instance,
                "container": log.container,
                "previous": log.previous,
                "captured_at": captured_at,
                "text": log.text,
            }
            for log in logs
        ]
        self._insert(Log, rows)
        return len(rows)

    def _insert(self, model: type, rows: List[Dict[str, Any]]) -> None:
        """Insert many rows of a model in one statement"""
        if not rows:
            return
        with Session(self.engine) as session, session.begin():
            session.execute(insert(model), rows)
