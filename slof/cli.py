"""
The slof command: evaluates the results oxn wrote

    slof experiments
    slof evaluate --experiment 3
    slof evaluate --db results/sampling.sqlite --experiment 1 --slos slos/shop.yaml --config evaluation.yaml

Both read oxn.sqlite in the working directory, where oxn writes it, or the file given with --db, as oxn does.
"""

import argparse
import datetime
import os
import sys
from typing import List, Optional

import pydantic
import yaml
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from slof.database import DEFAULT_DATABASE, connect
from slof.evaluation import DEFAULT_MARGIN, EvaluationError, evaluate
from slof.evaluation.config import EvaluationConfig
from slof.evaluation.data import stored_slo_texts
from slof.evaluation.report import write
from slof.models import Experiment, Run
from slof.openslo import OpenSloError


def _time(timestamp: Optional[float]) -> str:
    if timestamp is None:
        return "-"
    return datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def list_experiments(database: str) -> None:
    engine = connect(database, read_only=True)
    with Session(engine) as session:
        for experiment in session.scalars(select(Experiment).order_by(Experiment.id)):
            statuses = session.execute(
                select(Run.status, func.count()).where(Run.experiment_id == experiment.id).group_by(Run.status)
            ).all()
            counts = ", ".join(f"{count} {status.value}" for status, count in statuses) or "no runs"
            factor = f", time factor {experiment.time_factor:g}" if experiment.time_factor != 1 else ""
            documents = stored_slo_texts(engine, experiment.id)
            slos = f", {len(documents)} SLO files" if documents else ""
            print(f"{experiment.id}: {experiment.spec_path}, {_time(experiment.started_at)}: {counts}{factor}{slos}")
            for run in experiment.runs:
                print(
                    f"    run {run.id} #{run.number} r{run.repetition} {run.variant or '(no matrix)'}: {run.status.value}"
                )


def _config(path: Optional[str]) -> Optional[EvaluationConfig]:
    """An evaluation section from a YAML file, either the section itself or a spec that has one"""
    if path is None:
        return None
    with open(path, encoding="utf-8") as file:
        loaded = yaml.safe_load(file) or {}
    if isinstance(loaded, dict) and isinstance(loaded.get("experiment"), dict):
        loaded = loaded["experiment"].get("evaluation") or {}
    return EvaluationConfig.model_validate(loaded)


def run_evaluation(arguments: argparse.Namespace) -> None:
    engine = connect(arguments.database, read_only=True)
    evaluation = evaluate(
        engine,
        experiment_id=arguments.experiment,
        slo_paths=arguments.slos,
        config=_config(arguments.config),
        window=arguments.window,
        margin=arguments.margin,
        require_met=arguments.require_met,
    )
    folder = arguments.out or os.path.join("reports", f"experiment-{evaluation.experiment.id}")
    files = write(evaluation, folder)
    for warning in evaluation.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    met = evaluation.variants[evaluation.variants.met_as_written]["variant"].tolist()
    print(
        f"Experiment {evaluation.experiment.id}: {len(evaluation.experiment.runs)} runs, "
        f"{len(evaluation.variants)} variants, {len(met)} meet every objective as written, "
        f"{len(evaluation.front)} on the Pareto front"
    )
    for variant in evaluation.front:
        print(f"  front: {variant or '(no matrix)'} -> {files[f'optimized {variant}']}")
    print(f"Report: {files['report']}")


def _database_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--db",
        dest="database",
        default=DEFAULT_DATABASE,
        metavar="FILE",
        help=f"The SQLite file oxn wrote, as its --db. Default is {DEFAULT_DATABASE} in the working directory",
    )


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="slof", description="Evaluate the results of SLOF experiments")
    commands = root.add_subparsers(dest="command", required=True)

    listing = commands.add_parser("experiments", help="List the experiments and runs of a results database")
    _database_option(listing)

    evaluation = commands.add_parser(
        "evaluate",
        help="Evaluate an experiment against its SLOs and costs, and write optimized SLOs",
        description="Evaluate an experiment against its OpenSLO SLOs and costs. Writes a report, CSV files and, for "
        "every variant on the Pareto front of objectives against costs, its SLOs with optimized objectives.",
    )
    _database_option(evaluation)
    evaluation.add_argument("--experiment", type=int, help="Experiment id, default the latest")
    evaluation.add_argument(
        "--slos", nargs="+", metavar="FILE", help="OpenSLO files to use instead of those stored with the experiment"
    )
    evaluation.add_argument(
        "--config",
        metavar="FILE",
        help="YAML with an evaluation section, or a spec with one, instead of the stored spec",
    )
    evaluation.add_argument("--window", choices=["treatment", "load"], help="Override the window of the config")
    evaluation.add_argument(
        "--margin",
        type=float,
        default=DEFAULT_MARGIN,
        help=f"Attainment an optimized target leaves below the lowest of the runs, default {DEFAULT_MARGIN:g}",
    )
    evaluation.add_argument(
        "--require-met",
        action="store_true",
        help="Only variants that met every objective as written can be on the front, so SLOs are only tightened",
    )
    evaluation.add_argument("--out", help="Output folder, default reports/experiment-<id>")
    return root


def main(argv: Optional[List[str]] = None) -> None:
    arguments = parser().parse_args(argv)
    try:
        if arguments.command == "experiments":
            list_experiments(arguments.database)
        else:
            run_evaluation(arguments)
    except (EvaluationError, OpenSloError, FileNotFoundError) as error:
        sys.exit(f"slof: {error}")
    except pydantic.ValidationError as error:
        sys.exit(f"slof: invalid evaluation config: {error}")


if __name__ == "__main__":
    main()
