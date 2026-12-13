"""
The tables of the results database, as SQLAlchemy models

An Experiment is one call of oxn with a spec. A Run is one execution of one variant of that spec. SQLite numbers
both. Everything a run measured belongs to it: its treatments with their records, its responses with their metric
samples or spans, the request statistics of the load generator, and the container logs the spec asked for.

Times are UTC unix timestamps in seconds, except the microseconds of spans. JSON columns hold dicts or lists.

The relationships load lazily, which suits a few runs. For many samples or spans, read them with pandas instead:
pandas.read_sql(select(MetricSample).where(...), engine).
"""

import enum
from typing import Any, Dict, List, Optional

from sqlalchemy import JSON, Enum, ForeignKey, ForeignKeyConstraint, Index, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    type_annotation_map = {Dict[str, Any]: JSON, List[str]: JSON}


def _enum(enum_class: type[enum.Enum]) -> Enum:
    """Store the values of an enum, like completed, as text"""
    return Enum(enum_class, values_callable=lambda members: [m.value for m in members], native_enum=False, length=16)


class RunStatus(str, enum.Enum):
    RUNNING = "running"
    """The run started and has not ended, or its process was killed"""
    COMPLETED = "completed"
    FAILED = "failed"
    """An OxnException stopped the run, see Run.phase and Run.error"""
    INTERRUPTED = "interrupted"
    """ctrl-c or an error oxn did not expect stopped the run"""


class ResponseType(str, enum.Enum):
    METRIC = "metric"
    TRACE = "trace"


class Experiment(Base):
    """One call of oxn with a spec"""

    __tablename__ = "experiment"

    id: Mapped[int] = mapped_column(primary_key=True)
    spec_path: Mapped[str]
    """Absolute path of the spec file"""
    spec_yaml: Mapped[str] = mapped_column(Text)
    """Text of the spec file"""
    runs_per_variant: Mapped[int]
    """--times"""
    only: Mapped[List[str]]
    """--only selections like sampling=10.0"""
    time_factor: Mapped[float]
    """--time-factor, 1 for a normal run"""
    started_at: Mapped[float]
    ended_at: Mapped[Optional[float]]

    runs: Mapped[List["Run"]] = relationship(back_populates="experiment", order_by="Run.number")
    slo_documents: Mapped[List["SloDocument"]] = relationship(back_populates="experiment")


class SloDocument(Base):
    """An OpenSLO file the spec of an experiment referenced, see experiment.slos in the spec"""

    __tablename__ = "slo_document"

    experiment_id: Mapped[int] = mapped_column(ForeignKey("experiment.id"), primary_key=True)
    path: Mapped[str] = mapped_column(primary_key=True)
    """Path of the file as the spec resolved it"""
    yaml: Mapped[str] = mapped_column(Text)
    """Text of the file"""

    experiment: Mapped[Experiment] = relationship(back_populates="slo_documents")


class Run(Base):
    """One execution of one variant of the spec of an experiment"""

    __tablename__ = "run"

    id: Mapped[int] = mapped_column(primary_key=True)
    experiment_id: Mapped[int] = mapped_column(ForeignKey("experiment.id"), index=True)
    number: Mapped[int]
    """Place in the schedule of the experiment, from 1"""
    repetition: Mapped[int]
    """Round of the schedule, from 1. Every round runs every variant once"""
    variant: Mapped[str]
    """Like sampling=10.0,storage=memory, empty for a spec without a matrix"""
    factors: Mapped[Dict[str, Any]]
    """The level of every axis of the matrix"""
    status: Mapped[RunStatus] = mapped_column(_enum(RunStatus))
    phase: Mapped[Optional[str]]
    """The phase of the engine a failed or interrupted run stopped in"""
    error: Mapped[Optional[str]] = mapped_column(Text)
    started_at: Mapped[float]
    ended_at: Mapped[Optional[float]]
    load_start: Mapped[Optional[float]]
    """When Locust started"""
    load_end: Mapped[Optional[float]]
    """When Locust stopped"""

    experiment: Mapped[Experiment] = relationship(back_populates="runs")
    treatments: Mapped[List["Treatment"]] = relationship(back_populates="run")
    responses: Mapped[List["Response"]] = relationship(back_populates="run")
    loadgen_stats: Mapped[List["LoadgenStat"]] = relationship(back_populates="run")
    logs: Mapped[List["Log"]] = relationship(back_populates="run")
    carbon_records: Mapped[List["CarbonRecord"]] = relationship(back_populates="run", order_by="CarbonRecord.timestamp")


class Treatment(Base):
    """A treatment of a run, as the spec configured it and when it was in place"""

    __tablename__ = "treatment"

    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"), primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    action: Mapped[str]
    stage: Mapped[str]
    """setup or load"""
    params: Mapped[Dict[str, Any]]
    started_at: Mapped[Optional[float]]
    """When it was injected, empty if it was not"""
    ended_at: Mapped[Optional[float]]
    """When it was cleaned, empty if it was not"""

    run: Mapped[Run] = relationship(back_populates="treatments")
    records: Mapped[List["TreatmentRecord"]] = relationship(
        back_populates="treatment", order_by="TreatmentRecord.timestamp"
    )


class TreatmentRecord(Base):
    """A row of what a treatment recorded, such as one evaluation of carbon_autoscale"""

    __tablename__ = "treatment_record"
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "treatment_name"], ["treatment.run_id", "treatment.name"]),
        Index("treatment_record_run", "run_id", "treatment_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int]
    treatment_name: Mapped[str]
    timestamp: Mapped[float]
    data: Mapped[Dict[str, Any]]
    """The other columns of the record"""

    treatment: Mapped[Treatment] = relationship(back_populates="records")


class Response(Base):
    """A response a run captured, with its observation window"""

    __tablename__ = "response"

    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"), primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    type: Mapped[ResponseType] = mapped_column(_enum(ResponseType))
    observed_from: Mapped[float]
    observed_to: Mapped[float]
    rows: Mapped[int]

    run: Mapped[Run] = relationship(back_populates="responses")
    samples: Mapped[List["MetricSample"]] = relationship(back_populates="response", order_by="MetricSample.timestamp")
    spans: Mapped[List["Span"]] = relationship(back_populates="response", order_by="Span.start_us")


class MetricSample(Base):
    """A value of a metric response"""

    __tablename__ = "metric_sample"
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "response_name"], ["response.run_id", "response.name"]),
        Index("metric_sample_run", "run_id", "response_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int]
    response_name: Mapped[str]
    timestamp: Mapped[float]
    value: Mapped[Optional[float]]
    """Empty if Prometheus sent something that is not a number"""
    labels: Mapped[Dict[str, Any]]
    """The Prometheus labels of the series"""

    response: Mapped[Response] = relationship(back_populates="samples")


class Span(Base):
    """A span of a trace response"""

    __tablename__ = "span"
    __table_args__ = (
        ForeignKeyConstraint(["run_id", "response_name"], ["response.run_id", "response.name"]),
        Index("span_run", "run_id", "response_name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int]
    response_name: Mapped[str]
    trace_id: Mapped[str]
    span_id: Mapped[str]
    operation: Mapped[str]
    service: Mapped[str]
    start_us: Mapped[int]
    duration_us: Mapped[int]

    response: Mapped[Response] = relationship(back_populates="spans")


class LoadgenStat(Base):
    """Request statistics of the load generator for one endpoint and method, response times in milliseconds"""

    __tablename__ = "loadgen_stat"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"), index=True)
    method: Mapped[Optional[str]]
    name: Mapped[str]
    """The endpoint. The in-cluster Locust adds its total as Aggregated"""
    requests: Mapped[int]
    failures: Mapped[int]
    avg_response_time: Mapped[Optional[float]]
    min_response_time: Mapped[Optional[float]]
    max_response_time: Mapped[Optional[float]]
    median_response_time: Mapped[Optional[float]]

    run: Mapped[Run] = relationship(back_populates="loadgen_stats")


class Log(Base):
    """
    The log of one container of one pod, as Kubernetes kept it when the run ended, see experiment.logs in the spec

    Stored for completed and failed runs alike, as their logs tell what went wrong.
    """

    __tablename__ = "container_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"), index=True)
    namespace: Mapped[str]
    pod: Mapped[str]
    container: Mapped[str]
    previous: Mapped[bool]
    """Whether this is the log of the container's run before it restarted"""
    captured_at: Mapped[float]
    """When oxn read it"""
    text: Mapped[str] = mapped_column(Text)
    """The last lines of the log, as many as the spec keeps, each starting with an RFC 3339 timestamp"""

    run: Mapped[Run] = relationship(back_populates="logs")


class CarbonRecord(Base):
    """
    One evaluation of the bands of experiment.carbon during a run: the intensity the run replayed, and the band

    Stored for every run of a spec with a carbon section, static ones in mode fixed included, so the evaluation weighs
    the energy of every run with the same curve.
    """

    __tablename__ = "carbon_record"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id"), index=True)
    timestamp: Mapped[float]
    trace_time: Mapped[float]
    """Seconds into the replayed window of the trace"""
    intensity: Mapped[float]
    """gCO2eq/kWh at trace_time"""
    wanted_band: Mapped[int]
    """The band that holds the intensity"""
    band: Mapped[int]
    """The band in place: wanted_band, unless min_hold kept the one before or the mode is fixed"""
    change: Mapped[bool]
    """True if the band changed here, the first evaluation included"""
    applied_at: Mapped[Optional[float]]
    """When the treatments with bands had the band of a change, empty otherwise"""

    run: Mapped[Run] = relationship(back_populates="carbon_records")
