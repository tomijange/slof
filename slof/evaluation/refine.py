"""
Refined objectives: the tightest objectives every run of a variant met, and the SLOs that carry them

refine_rows gives the candidates of every variant and objective, refined_slos writes those of one variant into
copies of the SLOs, annotated with where they come from. optimize.py computes the targets and thresholds.
"""

from typing import Callable, Dict, List, Optional

import pandas as pd

from slof.evaluation.objectives import ObjectiveInfo
from slof.evaluation.optimize import optimize_target
from slof.openslo import Objective, Slo, SloSet, with_objectives

Threshold = Callable[[str, ObjectiveInfo], Optional[float]]
"""The tightest threshold of a thresholdMetric objective every run of a variant reaches its target with"""


def refine_rows(
    variants: List[str], objectives: List[ObjectiveInfo], attainment: pd.DataFrame, margin: float, threshold: Threshold
) -> pd.DataFrame:
    """
    One row per variant and objective: variant, objective, slo, label, kind, op, value, target as written, runs,
    attained_min, attained_mean, met (as written, in every run), and the refined target and value

    A ratioMetric gets the lowest attainment minus margin as target, see optimize_target. A thresholdMetric keeps its
    target and gets threshold(variant, objective).
    """
    rows = []
    for variant in variants:
        for info in objectives:
            part = attainment[(attainment.variant == variant) & (attainment.objective == info.column)]
            values = [None if pd.isna(value) else float(value) for value in part["attained"]]
            known = [value for value in values if value is not None]
            complete = bool(known) and len(known) == len(values)
            rows.append(
                {
                    "variant": variant,
                    "objective": info.column,
                    "slo": info.slo,
                    "label": info.label,
                    "kind": info.kind,
                    "op": info.op,
                    "value": info.value,
                    "target": info.target,
                    "runs": len(values),
                    "attained_min": min(known) if complete else None,
                    "attained_mean": sum(known) / len(known) if known else None,
                    "met": bool(part["met"].all()) and len(known) == len(values),
                    "refined_target": info.target if info.kind == "threshold" else optimize_target(values, margin),
                    "refined_value": threshold(variant, info) if info.kind == "threshold" else None,
                }
            )
    return pd.DataFrame(rows)


def annotations(
    experiment: int,
    variant: str,
    margin: float,
    time_factor: float,
    factors: List[str],
    summary: pd.Series,
    costs: List[str],
) -> Dict[str, str]:
    """Where refined SLOs come from: the experiment, variant, runs, margin, time factor, factors and mean costs"""
    result = {
        "slof/experiment": str(experiment),
        "slof/variant": variant or "(no matrix)",
        "slof/runs": str(int(summary["runs"])),
        "slof/margin": f"{margin:g}",
    }
    if time_factor != 1:
        result["slof/time-factor"] = f"{time_factor:g}"
    for axis in factors:
        result[f"slof/factor.{axis}"] = str(summary[axis]) if axis in summary else ""
    for cost in costs:
        if not pd.isna(summary[cost]):
            result[f"slof/cost.{cost}"] = f"{summary[cost]:.6g}"
    return result


def _refined(info: ObjectiveInfo, row: pd.Series) -> Optional[Objective]:
    """The objective with its refined value or target, None if the variant has none"""
    if info.kind == "threshold":
        value = row["refined_value"]
        return None if value is None or pd.isna(value) else info.objective.model_copy(update={"value": float(value)})
    target = row["refined_target"]
    if target is None or pd.isna(target):
        return None
    return info.objective.model_copy(update={"target": float(target), "target_percent": None})


def refined_slos(
    slos: SloSet, objectives: List[ObjectiveInfo], refined: pd.DataFrame, annotated: Dict[str, str]
) -> List[Slo]:
    """
    Every SLO with the objectives of one variant's rows of refine_rows, indexed by objective. An objective without a
    refined value keeps the one as written, and an annotation says why
    """
    result = []
    for name, slo in slos.slos.items():
        written, own = [], dict(annotated)
        for info in [info for info in objectives if info.slo == name]:
            row = refined.loc[info.column]
            if row["attained_min"] is not None and not pd.isna(row["attained_min"]):
                own[f"slof/attained.{info.index}"] = f"{row['attained_min']:.6g}"
            objective = _refined(info, row)
            if objective is None:
                reason = (
                    "no threshold reaches the target in every run" if info.kind == "threshold" else "no data in a run"
                )
                own[f"slof/objective.{info.index}"] = reason
                objective = info.objective
            written.append(objective)
        result.append(with_objectives(slo, written, own))
    return result
