"""
The results of one experiment as tidy pandas frames, for notebooks, scripts and slof evaluate

    import slof

    exp = slof.load("oxn.sqlite")          # the latest experiment, or slof.load("oxn.sqlite", 3)
    exp.runs                               # one row per evaluated run, with its window and factors
    exp.sli("users-latency-p95")           # the SLI of every run over time
    exp.attainment()                       # every run against every objective
    exp.costs()                            # every cost of every run
    exp.summary(by="variant")              # attainment against costs per variant, with on_front

Every frame starts with the key columns run, variant, repetition and one column per factor of the matrix, so it can
be grouped, merged and plotted by them. Time series carry timestamp, the unix time, and t, the seconds since the
start of the run's window, so the runs of an experiment line up.
"""

import dataclasses
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional, Sequence, Union

import numpy as np
import pandas as pd
import yaml
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from slof.database import DEFAULT_DATABASE, connect
from slof.evaluation.config import EvaluationConfig, Window, from_spec_yaml
from slof.evaluation.costs import JOULES_PER_KWH, aggregate, intensity_at, steps_of
from slof.evaluation.curves import replayed, weighed_with
from slof.evaluation.data import (
    EvaluationError,
    ExperimentData,
    RunWindow,
    carbon_records,
    intensity_records,
    latest_experiment,
    load_experiment,
    samples_of_runs,
)
from slof.evaluation.indicators import SliData, sli_data
from slof.evaluation.objectives import attain, attainment_ratio
from slof.evaluation.optimize import optimize_target, optimize_value, pareto
from slof.models import LoadgenStat, Response, Span, Treatment, TreatmentRecord
from slof.openslo import (
    BudgetingMethod,
    Objective,
    Operator,
    Slo,
    SloSet,
    duration_seconds,
    from_texts,
    load_documents,
    source_response,
    with_objectives,
)

KEYS = ["run", "variant", "repetition"]
"""The first columns of every frame, followed by one column per factor"""

DEFAULT_MARGIN = 0.001
"""Attainment a refined target leaves below the lowest attainment of a variant's runs"""


@dataclass(frozen=True)
class ObjectiveInfo:
    """One objective of one SLO, and the column it gets in attainment and summary"""

    slo: str
    index: int
    column: str
    """The SLO's name, or <slo>#<n> for the n-th objective of an SLO with several"""
    label: str
    sli: str
    kind: Literal["ratio", "threshold"]
    budgeting_method: BudgetingMethod
    op: Optional[Operator]
    value: Optional[float]
    """The threshold of a thresholdMetric"""
    target: float
    objective: Objective
    slice_seconds: Optional[float]
    """The time slices on the run's timeline, which --time-factor sped up"""


@dataclass
class _Cache:
    samples: Dict[str, pd.DataFrame] = field(default_factory=dict)
    sli: Dict[tuple, Optional[SliData]] = field(default_factory=dict)
    intensity: Dict[int, pd.DataFrame] = field(default_factory=dict)
    frames: Dict[tuple, pd.DataFrame] = field(default_factory=dict)
    """attainment, costs and refine, which every summary and figure needs"""


def _of_run(frame: pd.DataFrame, run_id: int) -> pd.DataFrame:
    return frame[frame["run"] == run_id]


def _open(database: Union[str, Engine]) -> Engine:
    if isinstance(database, Engine):
        return database
    return connect(database, read_only=True)


def _slos(
    engine: Engine, experiment: ExperimentData, slos: Union[None, str, Sequence[str], SloSet]
) -> Optional[SloSet]:
    if isinstance(slos, SloSet):
        return slos
    if isinstance(slos, str):
        return load_documents([slos])
    if slos:
        return load_documents(slos)
    if experiment.slo_texts:
        return from_texts(experiment.slo_texts)
    return None


def load(
    database: Union[str, Engine] = DEFAULT_DATABASE,
    experiment: Optional[int] = None,
    slos: Union[None, str, Sequence[str], SloSet] = None,
    config: Optional[EvaluationConfig] = None,
    window: Optional[Window] = None,
) -> "ExperimentResults":
    """
    The results of an experiment, the latest one by default

    database is a path or an engine from slof.connect. slos are OpenSLO files that replace the ones stored with the
    experiment, so runs can be judged against other SLOs, such as refined ones. config replaces the evaluation section
    of the stored spec, window only its window.
    """
    engine = _open(database)
    experiment_id = latest_experiment(engine) if experiment is None else experiment
    stored = load_experiment(engine, experiment_id, "treatment")
    config = config or from_spec_yaml(stored.spec_yaml)
    if window is not None:
        config = config.model_copy(update={"window": window})
    data = stored if config.window == "treatment" else load_experiment(engine, experiment_id, config.window)
    return ExperimentResults(engine, data, _slos(engine, data, slos), config)


def experiments(database: Union[str, Engine] = DEFAULT_DATABASE) -> pd.DataFrame:
    """One row per experiment of a database: id, spec, start, time factor and how many runs completed or not"""
    from slof.models import Experiment, Run

    engine = _open(database)
    with Session(engine) as session:
        rows = []
        for experiment in session.scalars(select(Experiment).order_by(Experiment.id)):
            statuses = session.execute(
                select(Run.status, func.count()).where(Run.experiment_id == experiment.id).group_by(Run.status)
            ).all()
            counts = {status: count for status, count in statuses}
            rows.append(
                {
                    "experiment": experiment.id,
                    "spec_path": experiment.spec_path,
                    "started_at": pd.Timestamp(experiment.started_at, unit="s", tz="UTC"),
                    "time_factor": experiment.time_factor,
                    "runs_per_variant": experiment.runs_per_variant,
                    **{status.value: count for status, count in counts.items()},
                }
            )
    return pd.DataFrame(rows)


def logs(database: Union[str, Engine] = DEFAULT_DATABASE, experiment: Optional[int] = None) -> pd.DataFrame:
    """
    The container logs the runs of an experiment stored, the latest experiment by default: run, variant, status,
    namespace, pod, container, previous, captured_at and text, one row per container log

    Unlike the frames of load, it covers failed runs as well, whose logs tell why they failed. Split text into lines
    with text.str.splitlines() and frame.explode.
    """
    from slof.models import Log, Run

    engine = _open(database)
    experiment_id = latest_experiment(engine) if experiment is None else experiment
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


class ExperimentResults:
    """The runs of one experiment, its SLOs and costs, read lazily and cached"""

    def __init__(
        self, engine: Engine, experiment: ExperimentData, slos: Optional[SloSet], config: EvaluationConfig
    ) -> None:
        self.engine = engine
        self.experiment = experiment
        self.slos = slos
        """The OpenSLO SLOs the runs are judged against, None if the experiment has none"""
        self.config = config
        """The evaluation section: window and costs"""
        self._cache = _Cache()
        self.curve: Optional[str] = None
        """The replayed curve every run's carbon is weighed with, see with_curve. None: each run's own"""
        self._reference = pd.DataFrame(columns=["trace_time", "intensity"])
        """The evaluations of the curve, from a run that replayed it"""
        self._own: Optional["ExperimentResults"] = None
        """For a view of with_curve, the results with each run's own curve"""
        self.warnings: List[str] = [f"not evaluated: {reason}" for reason in experiment.skipped]
        """What limits the results: skipped runs, missing data, a time factor, a single run per variant"""
        if experiment.time_factor != 1:
            self.warnings.insert(
                0,
                f"time factor {experiment.time_factor:g}: a development run, not comparable to a full run. "
                "Time slices are divided by the factor as well.",
            )
        if experiment.runs_per_variant < 2:
            self.warnings.append("one run per variant: nothing shows the spread between runs")
        if not experiment.runs:
            self.warnings.append("no completed run with a load window")
        self.factors: List[str] = list(dict.fromkeys(axis for run in experiment.runs for axis in run.factors))
        """The axes of the matrix, which every frame has as columns"""
        self.objectives: List[ObjectiveInfo] = self._objectives()
        """Every objective of every SLO, in the order of the files"""
        clashes = {info.column for info in self.objectives} & {cost.name for cost in config.costs}
        if clashes:
            raise EvaluationError(f"costs and SLOs share the names {', '.join(sorted(clashes))}, rename one of them")

    def __repr__(self) -> str:
        return (
            f"<ExperimentResults experiment {self.id}: {len(self.experiment.runs)} runs, "
            f"{len(self.variants)} variants, {len(self.objectives)} objectives, {len(self.config.costs)} costs>"
        )

    # --- the experiment ----------------------------------------------------------------------------------------------

    @property
    def id(self) -> int:
        return self.experiment.id

    @property
    def spec(self) -> Dict[str, Any]:
        """The experiment spec as it was run, parsed from its stored text"""
        return yaml.safe_load(self.experiment.spec_yaml) or {}

    @property
    def window(self) -> Window:
        return self.config.window

    @property
    def variants(self) -> List[str]:
        """The variants in the order the experiment ran them first"""
        return list(dict.fromkeys(run.variant for run in self.experiment.runs))

    @property
    def runs(self) -> pd.DataFrame:
        """
        One row per evaluated run: the keys, number, start and end of its window, seconds, load_start and load_end,
        and the load treatments its window covers
        """
        rows = [
            {
                **self._keys(run),
                "number": run.number,
                "start": run.start,
                "end": run.end,
                "seconds": run.seconds,
                "treatments": run.treatments,
            }
            for run in self.experiment.runs
        ]
        return pd.DataFrame(rows, columns=self.keys + ["number", "start", "end", "seconds", "treatments"])

    @property
    def keys(self) -> List[str]:
        """The key columns of every frame: run, variant, repetition and the factors"""
        return KEYS + [axis for axis in self.factors if axis not in KEYS]

    def _keys(self, run: RunWindow) -> Dict[str, Any]:
        return {
            "run": run.id,
            "variant": run.variant,
            "repetition": run.repetition,
            **{axis: run.factors.get(axis) for axis in self.factors if axis not in KEYS},
        }

    def _run_ids(self) -> List[int]:
        return [run.id for run in self.experiment.runs]

    def _with_keys(self, frame: pd.DataFrame, start_column: Optional[str] = "timestamp") -> pd.DataFrame:
        """frame with a run column, given the key columns in front and t from the start of every run's window"""
        keys = pd.DataFrame([{**self._keys(run), "_start": run.start} for run in self.experiment.runs])
        if keys.empty:
            keys = pd.DataFrame(columns=self.keys + ["_start"])
        merged = keys.merge(frame, on="run", how="inner")
        if start_column is not None and start_column in merged:
            merged.insert(len(self.keys), "t", merged[start_column] - merged["_start"])
        return merged.drop(columns="_start").reset_index(drop=True)

    # --- what the runs recorded --------------------------------------------------------------------------------------

    def responses(self) -> pd.DataFrame:
        """Every response the runs captured: response, type, runs that have it, rows over all runs"""
        query = (
            select(
                Response.name.label("response"),
                Response.type,
                func.count(Response.run_id).label("runs"),
                func.sum(Response.rows).label("rows"),
            )
            .where(Response.run_id.in_(self._run_ids()))
            .group_by(Response.name, Response.type)
            .order_by(Response.name)
        )
        frame = pd.read_sql(query, self.engine)
        frame["type"] = frame["type"].astype(str)
        return frame

    def _samples(self, response: str) -> pd.DataFrame:
        if response not in self._cache.samples:
            self._cache.samples[response] = samples_of_runs(self.engine, self._run_ids(), response)
        return self._cache.samples[response]

    def samples(self, response: str, window: bool = False) -> pd.DataFrame:
        """
        The samples of a metric response: keys, t, timestamp, value and labels (a dict per sample)

        With window, only the samples inside each run's window. Empty if no run recorded the response.
        """
        frame = self._with_keys(self._samples(response))
        if window:
            frame = frame[(frame.t >= 0) & (frame.t <= frame.run.map(self._seconds()))]
        return frame.reset_index(drop=True)

    def _seconds(self) -> Dict[int, float]:
        return {run.id: run.seconds for run in self.experiment.runs}

    def spans(self, response: str) -> pd.DataFrame:
        """The spans of a trace response: keys, t (of the span's start), trace_id, span_id, operation, service, ..."""
        query = select(
            Span.run_id.label("run"),
            Span.trace_id,
            Span.span_id,
            Span.operation,
            Span.service,
            Span.start_us,
            Span.duration_us,
        ).where(Span.run_id.in_(self._run_ids()), Span.response_name == response)
        frame = pd.read_sql(query, self.engine)
        frame["timestamp"] = frame["start_us"] / 1e6
        return self._with_keys(frame)

    def treatments(self) -> pd.DataFrame:
        """Every treatment of every run: keys, treatment, action, stage, params, started_at and ended_at in t"""
        query = select(
            Treatment.run_id.label("run"),
            Treatment.name.label("treatment"),
            Treatment.action,
            Treatment.stage,
            Treatment.params,
            Treatment.started_at,
            Treatment.ended_at,
        ).where(Treatment.run_id.in_(self._run_ids()))
        frame = self._with_keys(pd.read_sql(query, self.engine), start_column=None)
        starts = frame.run.map({run.id: run.start for run in self.experiment.runs})
        frame["started_at"] = frame["started_at"] - starts
        frame["ended_at"] = frame["ended_at"] - starts
        frame["params"] = frame["params"].map(lambda value: yaml.safe_load(value) if isinstance(value, str) else value)
        return frame

    def records(self, treatment: Optional[str] = None) -> pd.DataFrame:
        """
        What the treatments recorded, such as every evaluation of carbon_autoscale: keys, t, timestamp, treatment and
        one column per field of the records
        """
        query = select(
            TreatmentRecord.run_id.label("run"),
            TreatmentRecord.treatment_name.label("treatment"),
            TreatmentRecord.timestamp,
            TreatmentRecord.data,
        ).where(TreatmentRecord.run_id.in_(self._run_ids()))
        if treatment is not None:
            query = query.where(TreatmentRecord.treatment_name == treatment)
        frame = pd.read_sql(query.order_by(TreatmentRecord.run_id, TreatmentRecord.timestamp), self.engine)
        data = frame.pop("data").map(lambda value: yaml.safe_load(value) if isinstance(value, str) else value)
        fields = pd.json_normalize(list(data)) if len(data) else pd.DataFrame()
        frame = pd.concat([frame, fields.drop(columns=[c for c in fields if c in frame], errors="ignore")], axis=1)
        return self._with_keys(frame)

    def loadgen(self) -> pd.DataFrame:
        """The request statistics of the load generator per endpoint: keys, method, name, requests, failures, times"""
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
        ).where(LoadgenStat.run_id.in_(self._run_ids()))
        return self._with_keys(pd.read_sql(query, self.engine), start_column=None)

    def intensity(self) -> pd.DataFrame:
        """
        The carbon intensity every run's carbon is weighed with: keys, t, timestamp, intensity in gCO2eq/kWh. What its
        treatments recorded, or with with_curve the intensity of that curve at the run's trace times
        """
        frames = []
        for run in self.experiment.runs:
            records = self._intensity(run.id)
            frames.append(records.assign(run=run.id))
        frame = pd.concat(frames) if frames else pd.DataFrame(columns=["run", "timestamp", "intensity"])
        return self._with_keys(frame)

    def _intensity(self, run_id: int) -> pd.DataFrame:
        if run_id not in self._cache.intensity:
            if self.curve is None:
                self._cache.intensity[run_id] = intensity_records(self.engine, run_id)
            else:
                own = self._carbon_records()
                self._cache.intensity[run_id] = weighed_with(_of_run(own, run_id), self._reference)
        return self._cache.intensity[run_id]

    def _carbon_records(self) -> pd.DataFrame:
        return self._cached(("carbon_records",), lambda: carbon_records(self.engine, self._run_ids()))

    # --- the replayed curve ------------------------------------------------------------------------------------------

    def replayed(self) -> pd.DataFrame:
        """
        The curve every run replayed: keys, curve, its label, such as the day 2025-04-04, and follows, whether its
        treatments followed the bands of the curve. Empty for an experiment without experiment.carbon
        """
        return self._cached(("replayed",), self._replayed)

    def _replayed(self) -> pd.DataFrame:
        spec = self.spec
        records = self._carbon_records()
        applied = set(records.loc[records["applied"], "run"])
        recorded = set(records["run"])
        rows = []
        for run in self.experiment.runs:
            curve = replayed(spec, run.factors)
            if curve is None or run.id not in recorded:
                continue
            rows.append({**self._keys(run), "curve": curve["curve"], "follows": curve["follow"] and run.id in applied})
        return pd.DataFrame(rows, columns=self.keys + ["curve", "follows"])

    @property
    def curves(self) -> List[str]:
        """The curves the runs replayed, in the order they ran first"""
        return list(dict.fromkeys(self.replayed()["curve"]))

    def with_curve(self, curve: Optional[str]) -> "ExperimentResults":
        """
        The results with every run's carbon weighed with one replayed curve, such as one day: the trade-off of that day

        A run whose treatments did not follow the bands is weighed with the intensity the curve has at the run's own
        trace times. A run that followed the bands of another curve acted on that one, so it is left out. None gives
        each run its own curve, as load does
        """
        if curve is None:
            return self if self._own is None else self._own
        if self._own is not None:
            return self._own.with_curve(curve)
        replayed_runs = self.replayed()
        if curve not in self.curves:
            known = ", ".join(self.curves) or "none, the experiment has no experiment.carbon"
            raise EvaluationError(f"no run replayed the curve {curve}, the curves are: {known}")
        mine = replayed_runs[replayed_runs["curve"] == curve]
        other = replayed_runs[(replayed_runs["curve"] != curve) & replayed_runs["follows"]]
        records = self._carbon_records()
        reference = records[records["run"] == mine["run"].iloc[0]][["trace_time", "intensity"]]
        runs = [run for run in self.experiment.runs if run.id not in set(other["run"])]
        view = ExperimentResults(self.engine, dataclasses.replace(self.experiment, runs=runs), self.slos, self.config)
        view.curve = curve
        view._own = self
        view._reference = reference.reset_index(drop=True)
        weighed = len(runs) - int(mine["follows"].sum())
        view.warnings.append(
            f"carbon weighed with the curve of {curve}: {weighed} runs that did not follow it by the curve's intensity "
            f"at their trace times"
            + (f", {len(other)} runs that followed another curve left out" if len(other) else "")
        )
        return view

    # --- SLOs --------------------------------------------------------------------------------------------------------

    def _need_slos(self) -> SloSet:
        if self.slos is None:
            raise EvaluationError(
                f"experiment {self.id} has no SLOs stored with it, give OpenSLO files: slof.load(..., slos=[...])"
            )
        return self.slos

    def _objectives(self) -> List[ObjectiveInfo]:
        if self.slos is None:
            return []
        result = []
        for name, slo in self.slos.slos.items():
            indicator = self.slos.indicator(slo)
            several = len(slo.spec.objectives) > 1
            for index, objective in enumerate(slo.spec.objectives):
                window = objective.time_slice_window
                result.append(
                    ObjectiveInfo(
                        slo=name,
                        index=index,
                        column=f"{name}#{index + 1}" if several else name,
                        label=objective.label(index),
                        sli=indicator.metadata.name,
                        kind="threshold" if indicator.spec.threshold_metric is not None else "ratio",
                        budgeting_method=slo.spec.budgeting_method,
                        op=objective.op,
                        value=objective.value,
                        target=objective.fraction,
                        objective=objective,
                        slice_seconds=(
                            duration_seconds(window) / (self.experiment.time_factor or 1) if window else None
                        ),
                    )
                )
        return result

    def objective(self, name: str) -> ObjectiveInfo:
        """An objective by its column, or by the name of an SLO for its first objective"""
        for info in self.objectives:
            if info.column == name:
                return info
        for info in self.objectives:
            if info.slo == name:
                return info
        known = ", ".join(info.column for info in self.objectives) or "none"
        raise EvaluationError(f"no objective {name}, the objectives are: {known}")

    def _sli_data(self, run: RunWindow, sli: str) -> Optional[SliData]:
        key = (run.id, sli)
        if key not in self._cache.sli:
            slos = self._need_slos()
            indicators = slos.indicators()
            if sli not in indicators:
                raise EvaluationError(f"no SLI {sli}, the SLIs are: {', '.join(indicators)}")
            indicator = indicators[sli]
            frames: Dict[str, pd.DataFrame] = {
                role: _of_run(self._samples(source_response(sli, role, source)), run.id)
                for role, source in indicator.spec.sources()
            }
            self._cache.sli[key] = sli_data(indicator, frames, run.start, run.end)
            if self._cache.sli[key] is None:
                missing = ", ".join(source_response(sli, role, source) for role, source in indicator.spec.sources())
                self.warnings.append(f"run {run.id} recorded no samples for SLI {sli} ({missing})")
        return self._cache.sli[key]

    def sli(self, name: str) -> pd.DataFrame:
        """
        An SLI of every run over time, inside the run's window: keys, t, timestamp and value

        value is the measured value of a thresholdMetric and the success ratio of a ratioMetric. A ratioMetric from
        good or bad and total events also has good and total, the events of each step.
        """
        if self.slos is not None and name not in self.slos.indicators():
            # an SLO's name is accepted for its SLI
            name = self.objective(name).sli
        frames = []
        for run in self.experiment.runs:
            data = self._sli_data(run, name)
            if data is None or data.empty:
                continue
            frame = data.frame.rename(columns={"time": "timestamp"})
            if data.kind == "counts":
                # a step without events, such as the empty one at the start of the window, has no ratio
                frame = frame[frame["total"] > 0]
                frame = frame.assign(value=(frame["good"] / frame["total"]).clip(upper=1))
            elif data.kind == "raw":
                frame = frame.rename(columns={"ratio": "value"})
            frames.append(frame.assign(run=run.id))
        frame = pd.concat(frames) if frames else pd.DataFrame(columns=["run", "timestamp", "value"])
        return self._with_keys(frame)

    def _cached(self, key: tuple, compute) -> pd.DataFrame:
        if key not in self._cache.frames:
            self._cache.frames[key] = compute()
        return self._cache.frames[key].copy()

    def attainment(self) -> pd.DataFrame:
        """
        Every run against every objective: keys, slo, objective (its column), label, attained, target, met and
        budget_used, the share of the error budget 1 - target the run used. Above 1, the objective was missed
        """
        return self._cached(("attainment",), self._attainment)

    def _attainment(self) -> pd.DataFrame:
        rows = []
        for run in self.experiment.runs:
            for info in self.objectives:
                result = attain(
                    self._sli_data(run, info.sli), info.budgeting_method, info.objective, run.start, info.slice_seconds
                )
                rows.append(
                    {
                        **self._keys(run),
                        "slo": info.slo,
                        "objective": info.column,
                        "label": info.label,
                        "attained": result.attained,
                        "target": result.target,
                        "met": result.met,
                        "budget_used": result.budget_used,
                    }
                )
        columns = self.keys + ["slo", "objective", "label", "attained", "target", "met", "budget_used"]
        return pd.DataFrame(rows, columns=columns)

    def attainment_curve(self, objective: str, thresholds: Union[None, int, Sequence[float]] = None) -> pd.DataFrame:
        """
        How the attainment of a thresholdMetric objective changes with its threshold: keys, threshold, attained

        It shows what a stricter or looser threshold would have meant for every run, to choose a refined one.
        thresholds are the values to try, or how many to place at quantiles of the observed values, 50 by default. The
        threshold as written is always among them.
        """
        info = self.objective(objective)
        if info.kind != "threshold":
            raise EvaluationError(
                f"{info.column} has a ratioMetric: its threshold is part of the query, so only a thresholdMetric "
                "has an attainment curve"
            )
        datas = {run.id: self._sli_data(run, info.sli) for run in self.experiment.runs}
        if thresholds is None or isinstance(thresholds, int):
            observed = np.concatenate(
                [data.frame["value"].to_numpy(dtype=float) for data in datas.values() if data is not None]
                or [np.array([])]
            )
            observed = observed[np.isfinite(observed)]
            if observed.size == 0:
                return pd.DataFrame(columns=self.keys + ["threshold", "attained"])
            # quantiles put the thresholds where the values are, so a few outliers do not stretch them
            values = np.quantile(observed, np.linspace(0, 1, thresholds or 50))
        else:
            values = np.asarray(thresholds, dtype=float)
        values = np.unique(np.append(values, [info.value] if info.value is not None else []))
        rows = []
        for run in self.experiment.runs:
            data = datas[run.id]
            if data is None:
                continue
            for value in values:
                attained = attainment_ratio(
                    data, info.budgeting_method, info.objective, run.start, info.slice_seconds, value=float(value)
                )
                rows.append({**self._keys(run), "threshold": float(value), "attained": attained})
        return pd.DataFrame(rows, columns=self.keys + ["threshold", "attained"])

    # --- costs -------------------------------------------------------------------------------------------------------

    @property
    def units(self) -> Dict[str, Optional[str]]:
        """The unit of every cost, by name"""
        return {cost.name: cost.unit for cost in self.config.costs}

    def _cost(self, name: str):
        for cost in self.config.costs:
            if cost.name == name:
                return cost
        known = ", ".join(cost.name for cost in self.config.costs) or "none"
        raise EvaluationError(f"no cost {name}, the costs are: {known}")

    def costs(self) -> pd.DataFrame:
        """Every cost of every run over its window: keys and one column per cost, see units"""
        return self._cached(("costs",), self._costs)

    def _costs(self) -> pd.DataFrame:
        responses = self.config.cost_responses()
        rows = []
        for run in self.experiment.runs:
            row = self._keys(run)
            for cost in self.config.costs:
                frame = _of_run(self._samples(responses[cost.name]), run.id)
                intensity = self._intensity(run.id) if cost.aggregate == "carbon" else pd.DataFrame()
                row[cost.name] = aggregate(cost, frame, run.start, run.end, intensity)
                if row[cost.name] is None:
                    self.warnings.append(f"run {run.id} has no {cost.name}, see the response {responses[cost.name]}")
            rows.append(row)
        return pd.DataFrame(rows, columns=self.keys + [cost.name for cost in self.config.costs])

    def cost_series(self, name: str) -> pd.DataFrame:
        """
        A cost of every run over time, inside the run's window: keys, t, timestamp and value

        value is the rate of an increase or carbon cost per second, such as watts for joules, and the gauge summed
        over its series for a mean cost. Summed over the window, rate times step gives the cost.
        """
        cost = self._cost(name)
        response = self.config.cost_responses()[name]
        frames = []
        for run in self.experiment.runs:
            frame = _of_run(self._samples(response), run.id)
            if cost.aggregate == "mean":
                inside = frame.dropna(subset=["value"])
                inside = inside[(inside.timestamp >= run.start) & (inside.timestamp <= run.end)]
                series = inside.groupby("timestamp", as_index=False)["value"].sum()
            else:
                steps = steps_of(cost, frame, run.start, run.end)
                seconds = (steps["time"] - steps["since"]).where(lambda s: s > 0)
                rate = steps["increase"] / seconds
                if cost.aggregate == "carbon":
                    records = self._intensity(run.id)
                    if not records.empty:
                        middles = ((steps["since"] + steps["time"]) / 2).to_numpy(dtype=float)
                        rate = rate * intensity_at(records, middles) / JOULES_PER_KWH
                    elif cost.intensity is not None:
                        rate = rate * cost.intensity / JOULES_PER_KWH
                    else:
                        continue
                series = pd.DataFrame({"timestamp": steps["time"], "value": rate})
            frames.append(series.assign(run=run.id))
        frame = pd.concat(frames) if frames else pd.DataFrame(columns=["run", "timestamp", "value"])
        return self._with_keys(frame)

    # --- trade-offs --------------------------------------------------------------------------------------------------

    def summary(self, by: Literal["run", "variant"] = "run", require_met: bool = False) -> pd.DataFrame:
        """
        Attainment against costs, the table to trade them off on

        by run: keys, one column per objective with its attainment, met (every objective met), one column per cost.

        by variant: the factors, runs, and per objective its mean attainment, <objective>.min, the run that
        attained least, and <objective>.max. met is whether every run met every objective, each cost the mean over the runs with
        <cost>.min and <cost>.max. on_front marks the variants on the Pareto front: no other variant has a higher
        lowest attainment on every objective and lower mean costs at once. With require_met, only variants that met
        every objective can be on the front.
        """
        attainment = self.attainment()
        table = self.runs[self.keys]
        if not attainment.empty:
            wide = attainment.pivot(index="run", columns="objective", values="attained")
            met = attainment.groupby("run")["met"].all().to_frame("met")
            table = table.merge(wide, left_on="run", right_index=True, how="left")
            table = table.merge(met, left_on="run", right_index=True, how="left")
        else:
            table = table.assign(met=True)
        columns = [info.column for info in self.objectives]
        table = table[self.keys + columns + ["met"]]
        costs = self.costs()
        table = table.merge(costs[["run"] + list(self.units)], on="run", how="left")
        for column in columns + list(self.units):
            table[column] = pd.to_numeric(table[column])
        if by == "run":
            return table

        groups = table.groupby("variant", sort=False)
        rows = []
        for variant, group in groups:
            row: Dict[str, Any] = {"variant": variant}
            row.update({axis: group[axis].iloc[0] for axis in self.factors if axis not in KEYS})
            row["runs"] = len(group)
            for column in columns:
                row[column] = group[column].mean()
                # a run without data counts as attaining nothing
                row[f"{column}.min"] = group[column].min() if group[column].notna().all() else math.nan
                row[f"{column}.max"] = group[column].max()
            row["met"] = bool(group["met"].all())
            for cost in self.units:
                row[cost] = group[cost].mean()
                row[f"{cost}.min"] = group[cost].min()
                row[f"{cost}.max"] = group[cost].max()
            rows.append(row)
        variants = pd.DataFrame(rows)
        if variants.empty:
            return variants
        candidates = variants[variants["met"]] if require_met else variants
        front = pareto(candidates, maximize=[f"{column}.min" for column in columns], minimize=list(self.units))
        variants["on_front"] = variants.index.isin(front[front].index)
        return variants

    def front(self, require_met: bool = False) -> List[str]:
        """The variants on the Pareto front of summary(by="variant")"""
        variants = self.summary(by="variant", require_met=require_met)
        return variants.loc[variants["on_front"], "variant"].tolist() if not variants.empty else []

    def refine(self, margin: float = DEFAULT_MARGIN) -> pd.DataFrame:
        """
        The tightest objectives every variant met in all its runs, as candidates for refined SLOs

        One row per variant and objective: variant, objective, slo, label, kind, op, value, target as written, runs,
        attained_min, attained_mean, met (as written, in every run), and the refined target and value. A ratioMetric
        gets the lowest attainment minus margin as target, on steps of 0.0005. A thresholdMetric keeps its target and
        gets the tightest threshold every run reaches it with, at two significant digits.
        """
        if not 0 <= margin < 1:
            raise EvaluationError(f"margin must be in [0, 1), got {margin}")
        return self._cached(("refine", margin), lambda: self._refine(margin))

    def _refine(self, margin: float) -> pd.DataFrame:
        attainment = self.attainment()
        rows = []
        for variant in self.variants:
            members = [run for run in self.experiment.runs if run.variant == variant]
            for info in self.objectives:
                part = attainment[(attainment.variant == variant) & (attainment.objective == info.column)]
                values = [None if pd.isna(value) else float(value) for value in part["attained"]]
                known = [value for value in values if value is not None]
                row = {
                    "variant": variant,
                    "objective": info.column,
                    "slo": info.slo,
                    "label": info.label,
                    "kind": info.kind,
                    "op": info.op,
                    "value": info.value,
                    "target": info.target,
                    "runs": len(values),
                    "attained_min": min(known) if known and len(known) == len(values) else None,
                    "attained_mean": sum(known) / len(known) if known else None,
                    "met": bool(part["met"].all()) and len(known) == len(values),
                    "refined_target": info.target,
                    "refined_value": None,
                }
                if info.kind == "threshold":
                    row["refined_value"] = optimize_value(
                        [self._sli_data(run, info.sli) for run in members],
                        [run.start for run in members],
                        info.budgeting_method,
                        info.objective,
                        info.slice_seconds,
                    )
                else:
                    row["refined_target"] = optimize_target(values, margin)
                rows.append(row)
        return pd.DataFrame(rows)

    def refined_slos(self, variant: str, margin: float = DEFAULT_MARGIN) -> List[Slo]:
        """
        The SLOs with the objectives of refine() for one variant, annotated with where they come from

        Write them with slof.openslo.dump, and judge another experiment against them with slof.load(slos=...).
        """
        if variant not in self.variants:
            raise EvaluationError(f"no variant {variant!r}, the variants are: {', '.join(self.variants)}")
        slos = self._need_slos()
        refined = self.refine(margin)
        refined = refined[refined.variant == variant].set_index("objective")
        summary = self.summary(by="variant").set_index("variant").loc[variant]
        annotations = {
            "slof/experiment": str(self.id),
            "slof/variant": variant or "(no matrix)",
            "slof/runs": str(int(summary["runs"])),
            "slof/margin": f"{margin:g}",
        }
        if self.experiment.time_factor != 1:
            annotations["slof/time-factor"] = f"{self.experiment.time_factor:g}"
        for axis in self.factors:
            annotations[f"slof/factor.{axis}"] = str(summary[axis]) if axis in summary else ""
        for cost in self.units:
            if not pd.isna(summary[cost]):
                annotations[f"slof/cost.{cost}"] = f"{summary[cost]:.6g}"
        result = []
        for name, slo in slos.slos.items():
            objectives, own = [], dict(annotations)
            for info in [info for info in self.objectives if info.slo == name]:
                row = refined.loc[info.column]
                if row["attained_min"] is not None and not pd.isna(row["attained_min"]):
                    own[f"slof/attained.{info.index}"] = f"{row['attained_min']:.6g}"
                if info.kind == "threshold":
                    value = row["refined_value"]
                    if value is None or pd.isna(value):
                        own[f"slof/objective.{info.index}"] = "no threshold reaches the target in every run"
                        objectives.append(info.objective)
                    else:
                        objectives.append(info.objective.model_copy(update={"value": float(value)}))
                else:
                    target = row["refined_target"]
                    if target is None or pd.isna(target):
                        own[f"slof/objective.{info.index}"] = "no data in a run"
                        objectives.append(info.objective)
                    else:
                        objectives.append(
                            info.objective.model_copy(update={"target": float(target), "target_percent": None})
                        )
            result.append(with_objectives(slo, objectives, own))
        return result
