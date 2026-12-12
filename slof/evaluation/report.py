"""
Writes an Evaluation as files:

    report.md              the SLOs, the attainment and optimized objectives per variant, the costs and the front
    runs.csv               one row per run and objective, with the costs of the run
    objectives.csv         one row per variant and objective
    variants.csv           one row per variant: factors, costs, whether it met every objective, on_front
    optimized/<variant>/slos.yaml   OpenSLO SLOs with the optimized objectives, for every variant on the front
"""

import math
import os
import re
from typing import Any, Dict, List

import pandas as pd

from slof.evaluation import Evaluation
from slof.openslo import dump


def variant_folder(variant: str) -> str:
    """A folder name for a variant like recommendation=rust,scaling=static"""
    return re.sub(r"[^A-Za-z0-9_.=-]+", "_", variant.replace(",", "__")) or "default"


def _number(value: Any, digits: int = 4) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return f"{value:.{digits}g}"
    return str(value)


def _table(header: List[str], rows: List[List[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(cell.replace("|", "\\|") for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def _objective_text(op: Any, value: Any, target: Any) -> str:
    condition = f"{op} {_number(value)}, " if isinstance(op, str) else ""
    return f"{condition}target {_number(target, 6)}"


def markdown(evaluation: Evaluation) -> str:
    experiment = evaluation.experiment
    parts = [
        f"# Evaluation of experiment {experiment.id}",
        "",
        f"Spec `{experiment.spec_path}`, {len(experiment.runs)} runs evaluated over the {evaluation.config.window} "
        f"window, margin {evaluation.margin:g}.",
    ]
    if evaluation.warnings:
        parts += ["", "**Warnings**", ""] + [f"- {warning}" for warning in evaluation.warnings]

    parts += ["", "## SLOs as written", ""]
    rows = []
    for name, slo in evaluation.slos.slos.items():
        indicator = evaluation.slos.indicator(slo)
        kind = "threshold" if indicator.spec.threshold_metric is not None else "ratio"
        for index, objective in enumerate(slo.spec.objectives):
            rows.append(
                [
                    name,
                    objective.label(index),
                    f"{indicator.metadata.name} ({kind})",
                    slo.spec.budgeting_method,
                    _objective_text(objective.op, objective.value, objective.fraction),
                ]
            )
    parts.append(_table(["SLO", "objective", "SLI", "budgeting", "objective as written"], rows))
    parts += [
        "",
        "The timeWindow of an SLO is kept in the optimized SLOs as written. Attainment was measured over the window "
        "of every run instead.",
    ]

    parts += ["", "## Variants", ""]
    cost_columns = [column for column in evaluation.variants.columns if column.startswith("cost.")]
    units = {f"cost.{cost.name}": f" ({cost.unit})" if cost.unit else "" for cost in evaluation.config.costs}
    rows = []
    for _, variant in evaluation.variants.iterrows():
        rows.append(
            [variant["variant"] or "(no matrix)", _number(variant["runs"]), _number(variant["met_as_written"])]
            + [_number(variant[column]) for column in cost_columns]
            + [_number(variant["on_front"])]
        )
    header = ["variant", "runs", "meets all as written"]
    header += [column.removeprefix("cost.") + units.get(column, "") for column in cost_columns]
    parts.append(_table(header + ["on the front"], rows))

    parts += ["", "## Objectives per variant", ""]
    rows = []
    for _, row in evaluation.objectives.iterrows():
        if row["kind"] == "value":
            optimized = _objective_text(row["op"], row["optimized_value"], row["optimized_target"])
            if row["optimized_value"] is None or pd.isna(row["optimized_value"]):
                optimized = "no threshold reaches the target in every run"
        else:
            optimized = _objective_text(None, None, row["optimized_target"])
        rows.append(
            [
                row["variant"] or "(no matrix)",
                f"{row['slo']}: {row['label']}",
                _number(row["attained_min"], 6),
                _number(row["attained_mean"], 6),
                _number(row["met_as_written"]),
                optimized,
            ]
        )
    parts.append(
        _table(["variant", "objective", "lowest attainment", "mean attainment", "met as written", "optimized"], rows)
    )

    parts += ["", "## Optimized SLOs", ""]
    if evaluation.front:
        among = " among those that met every objective as written" if evaluation.require_met else ""
        parts.append(
            f"These variants are on the Pareto front{among}: no other variant has stricter objectives and lower costs "
            "at once. Each has its SLOs with the objectives it met in every run:"
        )
        parts.append("")
        for variant in evaluation.front:
            parts.append(f"- {variant or '(no matrix)'}: `optimized/{variant_folder(variant)}/slos.yaml`")
    else:
        parts.append("No variant could be compared.")
    return "\n".join(parts) + "\n"


def write(evaluation: Evaluation, folder: str) -> Dict[str, str]:
    """Write the files of an evaluation into folder and return them by kind"""
    os.makedirs(folder, exist_ok=True)
    files = {
        "report": os.path.join(folder, "report.md"),
        "runs": os.path.join(folder, "runs.csv"),
        "objectives": os.path.join(folder, "objectives.csv"),
        "variants": os.path.join(folder, "variants.csv"),
    }
    with open(files["report"], "w", encoding="utf-8") as file:
        file.write(markdown(evaluation))
    runs = evaluation.runs
    if not evaluation.costs.empty:
        runs = runs.merge(evaluation.costs.drop(columns=["variant", "repetition"]), on="run", how="left")
    runs.to_csv(files["runs"], index=False)
    evaluation.objectives.to_csv(files["objectives"], index=False)
    evaluation.variants.to_csv(files["variants"], index=False)
    for variant, slos in evaluation.optimized.items():
        path = os.path.join(folder, "optimized", variant_folder(variant), "slos.yaml")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            file.write(dump(slos))
        files[f"optimized {variant}"] = path
    return files
