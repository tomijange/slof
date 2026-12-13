"""
Writes the evaluation of an experiment as files, what slof evaluate does:

    report.md                     the SLOs, attainment against costs per variant, the front and the refined objectives
    runs.csv                      summary(by="run"): one row per run with its attainment and costs
    variants.csv                  summary(by="variant"): one row per variant, with on_front
    attainment.csv                attainment(): one row per run and objective
    refined.csv                   refine(): one row per variant and objective
    timelines.png                 slof.plot.timelines
    tradeoff.png                  slof.plot.tradeoff, if the experiment has costs
    curve-<objective>.png         slof.plot.attainment_curve, for every objective of a thresholdMetric
    refined/<variant>/slos.yaml   refined_slos() of every variant on the front

The report and the figures are a starting point. A notebook gets the same frames and figures from slof.load.
"""

import math
import os
import re
from typing import Any, Dict, List

import pandas as pd

from slof.evaluation.results import DEFAULT_MARGIN, ExperimentResults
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


def markdown(
    exp: ExperimentResults, variants: pd.DataFrame, refined: pd.DataFrame, figures: List[str], require_met: bool
) -> str:
    experiment = exp.experiment
    parts = [
        f"# Evaluation of experiment {exp.id}",
        "",
        f"Spec `{experiment.spec_path}`, {len(experiment.runs)} runs of {len(exp.variants)} variants, evaluated over "
        f"the {exp.window} window.",
    ]
    if exp.warnings:
        parts += ["", "**Warnings**", ""] + [f"- {warning}" for warning in exp.warnings]

    parts += ["", "## SLOs as written", ""]
    rows = [
        [info.column, info.label, f"{info.sli} ({info.kind})", info.budgeting_method]
        + [_objective_text(info.op, info.value, info.target)]
        for info in exp.objectives
    ]
    parts.append(_table(["objective", "label", "SLI", "budgeting", "as written"], rows))
    parts += [
        "",
        "The timeWindow of an SLO is not used. Attainment is measured over the window of every run.",
        "",
        "## Attainment against costs",
        "",
        "Per variant, the lowest attainment of its runs for every objective and the mean of every cost. A variant is "
        "on the Pareto front if no other variant attains at least as much on every objective for no more on every "
        "cost" + (", among the variants that met every objective" if require_met else "") + ".",
        "",
    ]
    columns = [info.column for info in exp.objectives]
    units = exp.units
    header = ["variant", "runs", "met all"] + columns
    header += [f"{cost} ({unit})" if unit else cost for cost, unit in units.items()] + ["on the front"]
    rows = []
    for _, variant in variants.iterrows():
        rows.append(
            [variant["variant"] or "(no matrix)", _number(variant["runs"]), _number(variant["met"])]
            + [_number(variant[f"{column}.min"], 6) for column in columns]
            + [_number(variant[cost]) for cost in units]
            + [_number(variant["on_front"])]
        )
    parts.append(_table(header, rows))
    if figures:
        parts += ["", "## Figures", ""] + [f"![{name}]({name})" for name in figures]

    parts += [
        "",
        "## Refined objectives",
        "",
        "For every variant, the tightest objective it met in all its runs: for a ratioMetric the lowest attainment "
        "less the margin, for a thresholdMetric the tightest threshold that reaches the target. These are candidates "
        "to rerun the experiment with, not results.",
        "",
    ]
    rows = []
    for _, row in refined.iterrows():
        if row["kind"] == "threshold":
            text = _objective_text(row["op"], row["refined_value"], row["refined_target"])
            if row["refined_value"] is None or pd.isna(row["refined_value"]):
                text = "no threshold reaches the target in every run"
        else:
            text = _objective_text(None, None, row["refined_target"])
        rows.append(
            [
                row["variant"] or "(no matrix)",
                row["objective"],
                _number(row["attained_min"], 6),
                _number(row["met"]),
                _objective_text(row["op"], row["value"], row["target"]),
                text,
            ]
        )
    parts.append(_table(["variant", "objective", "lowest attainment", "met", "as written", "refined"], rows))
    front = variants.loc[variants["on_front"], "variant"].tolist() if not variants.empty else []
    if front:
        parts += ["", "The SLOs of the variants on the front, with refined objectives:", ""]
        parts += [f"- {variant or '(no matrix)'}: `refined/{variant_folder(variant)}/slos.yaml`" for variant in front]
    return "\n".join(parts) + "\n"


def write(
    exp: ExperimentResults,
    folder: str,
    margin: float = DEFAULT_MARGIN,
    require_met: bool = False,
    figures: bool = True,
) -> Dict[str, str]:
    """Write the files of an evaluation into folder and return their paths by kind"""
    os.makedirs(folder, exist_ok=True)
    files = {name: os.path.join(folder, f"{name}.csv") for name in ("runs", "variants", "attainment", "refined")}
    variants = exp.summary(by="variant", require_met=require_met)
    refined = exp.refine(margin)
    exp.summary(by="run").to_csv(files["runs"], index=False)
    variants.to_csv(files["variants"], index=False)
    exp.attainment().to_csv(files["attainment"], index=False)
    refined.to_csv(files["refined"], index=False)

    images: List[str] = []
    if figures and exp.experiment.runs:
        images = _figures(exp, folder)
        files.update({os.path.splitext(name)[0]: os.path.join(folder, name) for name in images})

    front = variants.loc[variants["on_front"], "variant"].tolist() if not variants.empty else []
    for variant in front:
        path = os.path.join(folder, "refined", variant_folder(variant), "slos.yaml")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as file:
            file.write(dump(exp.refined_slos(variant, margin)))
        files[f"refined {variant}"] = path

    files["report"] = os.path.join(folder, "report.md")
    with open(files["report"], "w", encoding="utf-8") as file:
        file.write(markdown(exp, variants, refined, images, require_met))
    return files


def _figures(exp: ExperimentResults, folder: str) -> List[str]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from slof import plot

    drawn = []

    def save(figure, name: str) -> None:
        figure.savefig(os.path.join(folder, name), dpi=150)
        plt.close(figure)
        drawn.append(name)

    if exp.objectives or exp.units:
        save(plot.timelines(exp), "timelines.png")
    if exp.units and exp.objectives:
        save(plot.tradeoff(exp), "tradeoff.png")
    for info in exp.objectives:
        if info.kind == "threshold":
            save(plot.attainment_curve(exp, info.column), f"curve-{variant_folder(info.column)}.png")
    return drawn
