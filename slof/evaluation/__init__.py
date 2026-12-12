"""
Evaluates the runs of an experiment against its OpenSLO SLOs and costs, and derives optimized SLOs

    from slof import connect
    from slof.evaluation import evaluate

    result = evaluate(connect(read_only=True), experiment_id=3)   # oxn.sqlite in the working directory
    result.objectives    # one row per variant and objective, with the optimized target or value
    result.front         # the variants on the Pareto front of objectives against costs
    result.optimized     # per variant on the front, the SLOs with the optimized objectives

slof evaluate writes the same as files, see slof.evaluation.report.
"""

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd
from sqlalchemy import Engine

from slof.evaluation.config import EvaluationConfig, Window, from_spec_yaml
from slof.evaluation.costs import aggregate
from slof.evaluation.data import (
    EvaluationError,
    ExperimentData,
    intensity_records,
    latest_experiment,
    load_experiment,
    samples,
)
from slof.evaluation.indicators import SliData, sli_data
from slof.evaluation.objectives import attain
from slof.evaluation.optimize import optimize_target, optimize_value, pareto_front
from slof.openslo import Objective, Slo, SloSet, duration_seconds, from_texts, load_documents, source_response
from slof.openslo import with_objectives as _with_objectives

__all__ = ["DEFAULT_MARGIN", "Evaluation", "EvaluationError", "evaluate"]

DEFAULT_MARGIN = 0.001
"""Attainment an optimized target leaves below the lowest attainment of a variant's runs"""


@dataclass
class Evaluation:
    experiment: ExperimentData
    config: EvaluationConfig
    slos: SloSet
    margin: float
    require_met: bool
    runs: pd.DataFrame
    """One row per run and objective: run, variant, repetition, slo, objective, attained, target, met, budget_used"""
    costs: pd.DataFrame
    """One row per run: run, variant, repetition and a column per cost"""
    objectives: pd.DataFrame
    """One row per variant and objective: the attainment over its runs, whether it met the objective as written, and
    the optimized target and value"""
    variants: pd.DataFrame
    """One row per variant: its factors, runs, whether it met every objective, the mean of every cost, on_front"""
    front: List[str]
    """The variants on the Pareto front, in the order of the experiment"""
    optimized: Dict[str, List[Slo]] = field(default_factory=dict)
    """The SLOs with optimized objectives, for every variant on the front"""
    warnings: List[str] = field(default_factory=list)


def _slice_seconds(objective: Objective, time_factor: float) -> Optional[float]:
    """The slices of an objective on the run's timeline, which --time-factor sped up"""
    if objective.time_slice_window is None:
        return None
    return duration_seconds(objective.time_slice_window) / (time_factor or 1)


def _strictness(row: pd.Series) -> Tuple[Optional[float], bool]:
    """The dimension an objective adds to the front, and whether higher is stricter"""
    if row["kind"] == "value":
        return row["optimized_value"], row["op"] in ("gt", "gte")
    return row["optimized_target"], True


def evaluate(
    engine: Engine,
    experiment_id: Optional[int] = None,
    slo_paths: Optional[Sequence[str]] = None,
    config: Optional[EvaluationConfig] = None,
    window: Optional[Window] = None,
    margin: float = DEFAULT_MARGIN,
    require_met: bool = False,
) -> Evaluation:
    """
    Evaluate an experiment, the latest one by default

    slo_paths replace the OpenSLO files stored with the experiment, config the evaluation section of its spec, and
    window the window of that section. With require_met, only variants that met every objective as written in every
    run can be on the front, so the optimized SLOs only tighten the SLOs as written.
    """
    if experiment_id is None:
        experiment_id = latest_experiment(engine)
    if not 0 <= margin < 1:
        raise EvaluationError(f"margin must be in [0, 1), got {margin}")
    first = load_experiment(engine, experiment_id, "treatment")
    config = config or from_spec_yaml(first.spec_yaml)
    if window is not None:
        config = config.model_copy(update={"window": window})
    experiment = load_experiment(engine, experiment_id, config.window) if config.window != "treatment" else first
    if slo_paths:
        slos = load_documents(slo_paths)
    elif experiment.slo_texts:
        slos = from_texts(experiment.slo_texts)
    else:
        raise EvaluationError(
            f"experiment {experiment_id} has no SLOs stored with it, give OpenSLO files with --slos or slo_paths"
        )
    if not experiment.runs:
        raise EvaluationError(f"experiment {experiment_id} has no completed run with a load window")

    warnings = [f"Not evaluated: {reason}" for reason in experiment.skipped]
    if experiment.time_factor != 1:
        warnings.insert(
            0,
            f"time factor {experiment.time_factor:g}: a development run, not comparable to a full run. "
            "Time slices are divided by the factor as well.",
        )

    indicators = slos.indicators()
    data: Dict[Tuple[int, str], Optional[SliData]] = {}
    run_rows, cost_rows = [], []
    for run in experiment.runs:
        for name, indicator in indicators.items():
            frames: Dict[str, pd.DataFrame] = {
                role: samples(engine, run.id, source_response(name, role, source))
                for role, source in indicator.spec.sources()
            }
            data[(run.id, name)] = sli_data(indicator, frames, run.start, run.end)
            if data[(run.id, name)] is None:
                missing = [source_response(name, role, source) for role, source in indicator.spec.sources()]
                warnings.append(f"run {run.id} recorded no samples for SLI {name} ({', '.join(missing)})")
        for slo_name, slo in slos.slos.items():
            sli_name = slos.indicator(slo).metadata.name
            for index, objective in enumerate(slo.spec.objectives):
                result = attain(
                    data[(run.id, sli_name)],
                    slo.spec.budgeting_method,
                    objective,
                    run.start,
                    _slice_seconds(objective, experiment.time_factor),
                )
                run_rows.append(
                    {
                        "run": run.id,
                        "variant": run.variant,
                        "repetition": run.repetition,
                        "slo": slo_name,
                        "objective": index,
                        "attained": result.attained,
                        "target": result.target,
                        "met": result.met,
                        "budget_used": result.budget_used,
                    }
                )
        intensity = intensity_records(engine, run.id) if any(c.aggregate == "carbon" for c in config.costs) else None
        cost_row: Dict[str, object] = {"run": run.id, "variant": run.variant, "repetition": run.repetition}
        cost_responses = config.cost_responses()
        for cost in config.costs:
            frame = samples(engine, run.id, cost_responses[cost.name])
            cost_row[cost.name] = aggregate(
                cost, frame, run.start, run.end, intensity if intensity is not None else pd.DataFrame()
            )
            if cost_row[cost.name] is None:
                warnings.append(f"run {run.id} has no {cost.name}, see the response {cost_responses[cost.name]}")
        cost_rows.append(cost_row)

    runs = pd.DataFrame(run_rows)
    costs = pd.DataFrame(cost_rows)
    variant_runs: Dict[str, List] = {}
    for run in experiment.runs:
        variant_runs.setdefault(run.variant, []).append(run)

    objective_rows = []
    for variant, members in variant_runs.items():
        for slo_name, slo in slos.slos.items():
            sli_name = slos.indicator(slo).metadata.name
            threshold = slos.indicator(slo).spec.threshold_metric is not None
            for index, objective in enumerate(slo.spec.objectives):
                attained = runs[(runs.variant == variant) & (runs.slo == slo_name) & (runs.objective == index)]
                values = [None if pd.isna(value) else float(value) for value in attained["attained"]]
                known = [value for value in values if value is not None]
                row = {
                    "variant": variant,
                    "slo": slo_name,
                    "objective": index,
                    "label": objective.label(index),
                    "kind": "value" if threshold else "target",
                    "op": objective.op,
                    "value": objective.value,
                    "target": objective.fraction,
                    "runs": len(values),
                    "attained_min": min(known) if len(known) == len(values) and known else None,
                    "attained_mean": sum(known) / len(known) if known else None,
                    "met_as_written": bool(attained["met"].all()) and len(known) == len(values),
                    "optimized_target": None,
                    "optimized_value": None,
                }
                if threshold:
                    row["optimized_target"] = objective.fraction
                    row["optimized_value"] = optimize_value(
                        [data[(run.id, sli_name)] for run in members],
                        [run.start for run in members],
                        slo.spec.budgeting_method,
                        objective,
                        _slice_seconds(objective, experiment.time_factor),
                    )
                else:
                    row["optimized_target"] = optimize_target(values, margin)
                objective_rows.append(row)
    objectives = pd.DataFrame(objective_rows)

    cost_names = [cost.name for cost in config.costs]
    variant_rows: List[Dict[str, object]] = []
    points: Dict[str, List[Optional[float]]] = {}
    higher: List[bool] = []
    for variant, members in variant_runs.items():
        rows = objectives[objectives.variant == variant]
        means = {
            name: (float(pd.to_numeric(costs.loc[costs.variant == variant, name]).mean()) if name in costs else None)
            for name in cost_names
        }
        means = {name: (None if value is None or math.isnan(value) else value) for name, value in means.items()}
        variant_rows.append(
            {
                "variant": variant,
                **{f"factor.{axis}": level for axis, level in members[0].factors.items()},
                "runs": len(members),
                "met_as_written": bool(rows["met_as_written"].all()),
                **{f"cost.{name}": means[name] for name in cost_names},
            }
        )
        if require_met and not variant_rows[-1]["met_as_written"]:
            continue
        dimensions = [_strictness(row) for _, row in rows.iterrows()]
        points[variant] = [value for value, _ in dimensions] + [means[name] for name in cost_names]
        higher = [better for _, better in dimensions] + [False] * len(cost_names)
    front = pareto_front(points, higher) if points else []
    variants = pd.DataFrame(variant_rows)
    variants["on_front"] = variants["variant"].isin(front)

    if require_met and not points:
        warnings.append("no variant met every objective as written, so the front is empty")
    if experiment.runs_per_variant < 2:
        warnings.append("one run per variant: the optimized objectives do not account for the spread between runs")

    evaluation = Evaluation(
        experiment=experiment,
        config=config,
        slos=slos,
        margin=margin,
        require_met=require_met,
        runs=runs,
        costs=costs,
        objectives=objectives,
        variants=variants,
        front=front,
        warnings=warnings,
    )
    evaluation.optimized = {variant: optimized_slos(evaluation, variant) for variant in front}
    return evaluation


def optimized_slos(evaluation: Evaluation, variant: str) -> List[Slo]:
    """The SLOs with the objectives a variant meets, annotated with where they come from"""
    experiment = evaluation.experiment
    row = evaluation.variants[evaluation.variants.variant == variant].iloc[0]
    annotations = {
        "slof/experiment": str(experiment.id),
        "slof/variant": variant or "(no matrix)",
        "slof/runs": str(int(row["runs"])),
        "slof/margin": f"{evaluation.margin:g}",
    }
    if experiment.time_factor != 1:
        annotations["slof/time-factor"] = f"{experiment.time_factor:g}"
    for column in row.index:
        if column.startswith("factor."):
            annotations[f"slof/{column}"] = str(row[column])
        if column.startswith("cost.") and row[column] is not None and not pd.isna(row[column]):
            annotations[f"slof/{column}"] = f"{row[column]:.6g}"
    result = []
    for slo_name, slo in evaluation.slos.slos.items():
        rows = evaluation.objectives[
            (evaluation.objectives.variant == variant) & (evaluation.objectives.slo == slo_name)
        ]
        objectives, slo_annotations = [], dict(annotations)
        for index, objective in enumerate(slo.spec.objectives):
            optimized = rows[rows.objective == index].iloc[0]
            attained = optimized["attained_min"]
            if attained is not None and not pd.isna(attained):
                slo_annotations[f"slof/attained.{index}"] = f"{attained:.6g}"
            if optimized["kind"] == "value":
                value = optimized["optimized_value"]
                if value is None or pd.isna(value):
                    slo_annotations[f"slof/objective.{index}"] = "no threshold reaches the target in every run"
                    objectives.append(objective)
                    continue
                objectives.append(objective.model_copy(update={"value": float(value)}))
            else:
                target = optimized["optimized_target"]
                if target is None or pd.isna(target):
                    slo_annotations[f"slof/objective.{index}"] = "no data in a run"
                    objectives.append(objective)
                    continue
                objectives.append(objective.model_copy(update={"target": float(target), "target_percent": None}))
        result.append(_with_objectives(slo, objectives, slo_annotations))
    return result
