"""
Attainment against costs per run and per variant: the table the trade-off, the Pareto front and the refined SLOs
build on

by_run joins the frames of ExperimentResults, by_variant aggregates the runs of every variant and marks its front.
"""

import math
from typing import Any, Dict, List

import pandas as pd

from slof.evaluation.optimize import pareto


def by_run(
    runs: pd.DataFrame, attainment: pd.DataFrame, costs: pd.DataFrame, objectives: List[str], cost_names: List[str]
) -> pd.DataFrame:
    """
    runs with one column per objective with its attainment, met (every objective met) and one column per cost

    runs holds the key columns of every run, attainment and costs are the frames of ExperimentResults, objectives
    their columns.
    """
    keys = list(runs.columns)
    table = runs
    if not attainment.empty:
        wide = attainment.pivot(index="run", columns="objective", values="attained")
        met = attainment.groupby("run")["met"].all().to_frame("met")
        table = table.merge(wide, left_on="run", right_index=True, how="left")
        table = table.merge(met, left_on="run", right_index=True, how="left")
    else:
        table = table.assign(met=True)
    # without evaluated runs, attainment has no objective to pivot to a column
    table = table.reindex(columns=keys + objectives + ["met"])
    table = table.merge(costs[["run"] + cost_names], on="run", how="left")
    for column in objectives + cost_names:
        table[column] = pd.to_numeric(table[column])
    return table


def by_variant(
    table: pd.DataFrame, objectives: List[str], cost_names: List[str], factors: List[str], require_met: bool
) -> pd.DataFrame:
    """
    The runs of by_run per variant: variant, the factors, runs, and per objective its mean attainment,
    <objective>.min, the run that attained least, and <objective>.max. met is whether every run met every objective,
    each cost the mean over the runs with <cost>.min and <cost>.max

    on_front marks the variants on the Pareto front: no other variant has a higher lowest attainment on every
    objective and lower mean costs at once. With require_met, only variants that met every objective can be on it.
    """
    rows = []
    for variant, group in table.groupby("variant", sort=False):
        row: Dict[str, Any] = {"variant": variant}
        row.update({axis: group[axis].iloc[0] for axis in factors})
        row["runs"] = len(group)
        for column in objectives:
            row[column] = group[column].mean()
            # a run without data counts as attaining nothing
            row[f"{column}.min"] = group[column].min() if group[column].notna().all() else math.nan
            row[f"{column}.max"] = group[column].max()
        row["met"] = bool(group["met"].all())
        for cost in cost_names:
            row[cost] = group[cost].mean()
            row[f"{cost}.min"] = group[cost].min()
            row[f"{cost}.max"] = group[cost].max()
        rows.append(row)
    variants = pd.DataFrame(rows)
    if variants.empty:
        return variants
    candidates = variants[variants["met"]] if require_met else variants
    front = pareto(candidates, maximize=[f"{column}.min" for column in objectives], minimize=cost_names)
    variants["on_front"] = variants.index.isin(front[front].index)
    return variants
