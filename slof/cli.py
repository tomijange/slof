"""
The slof command: evaluates the results oxn wrote

    slof experiments
    slof evaluate --experiment 3
    slof evaluate --db results/sampling.sqlite --experiment 1 --slos slos/shop.yaml --config evaluation.yaml
    slof ui --db results/sampling.sqlite

All read oxn.sqlite in the working directory, where oxn writes it, or the file given with --db, as oxn does. For
anything the report does not show, use the same results in Python: slof.load, see slof.evaluation.results.
"""

import argparse
import datetime
import os
import sys
from typing import List, Optional

import pydantic
import yaml
from sqlalchemy.orm import Session

from slof.database import DEFAULT_DATABASE, connect
from slof.evaluation import DEFAULT_MARGIN, EvaluationConfig, EvaluationError, load
from slof.evaluation.data import stored_slo_texts
from slof.evaluation.report import write
from slof.models import Experiment
from slof.openslo import OpenSloError


def _time(timestamp: Optional[float]) -> str:
    if timestamp is None:
        return "-"
    return datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def list_experiments(database: str) -> None:
    engine = connect(database, read_only=True)
    with Session(engine) as session:
        for experiment in session.query(Experiment).order_by(Experiment.id):
            counts: dict = {}
            for run in experiment.runs:
                counts[run.status.value] = counts.get(run.status.value, 0) + 1
            text = ", ".join(f"{count} {status}" for status, count in counts.items()) or "no runs"
            factor = f", time factor {experiment.time_factor:g}" if experiment.time_factor != 1 else ""
            documents = stored_slo_texts(engine, experiment.id)
            slos = f", {len(documents)} SLO files" if documents else ""
            print(f"{experiment.id}: {experiment.spec_path}, {_time(experiment.started_at)}: {text}{factor}{slos}")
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
    exp = load(
        connect(arguments.database, read_only=True),
        experiment=arguments.experiment,
        slos=arguments.slos,
        config=_config(arguments.config),
        window=arguments.window,
    )
    if exp.slos is None:
        raise EvaluationError(f"experiment {exp.id} has no SLOs stored with it, give OpenSLO files with --slos")
    if not 0 <= arguments.margin < 1:
        raise EvaluationError(f"--margin must be in [0, 1), got {arguments.margin}")
    folder = arguments.out or os.path.join("reports", f"experiment-{exp.id}")
    files = write(exp, folder, margin=arguments.margin, require_met=arguments.require_met, figures=arguments.figures)
    for warning in exp.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    variants = exp.summary(by="variant", require_met=arguments.require_met)
    met = int(variants["met"].sum()) if not variants.empty else 0
    front = variants.loc[variants["on_front"], "variant"].tolist() if not variants.empty else []
    print(
        f"Experiment {exp.id}: {len(exp.experiment.runs)} runs, {len(exp.variants)} variants, "
        f"{met} meet every objective as written, {len(front)} on the Pareto front"
    )
    for variant in front:
        print(f"  front: {variant or '(no matrix)'} -> {files[f'refined {variant}']}")
    print(f"Report: {files['report']}")


def run_ui(arguments: argparse.Namespace) -> None:
    try:
        import dash  # noqa: F401
        import plotly  # noqa: F401
    except ModuleNotFoundError as error:
        from slof.ui import INSTALL

        raise EvaluationError(f"slof ui needs {error.name}, install it with {INSTALL}") from error
    from slof.ui import serve

    serve(arguments.database, arguments.experiment, host=arguments.host, port=arguments.port)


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
        help="Evaluate an experiment against its SLOs and costs, and write a report with figures",
        description="Evaluate an experiment against its OpenSLO SLOs and costs. Writes a report, CSV files, figures "
        "and, for every variant on the Pareto front of attainment against costs, its SLOs with refined objectives.",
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
        help=f"Attainment a refined target leaves below the lowest of the runs, default {DEFAULT_MARGIN:g}",
    )
    evaluation.add_argument(
        "--require-met",
        action="store_true",
        help="Only variants that met every objective as written can be on the front",
    )
    evaluation.add_argument(
        "--no-figures", dest="figures", action="store_false", help="Write the report and CSV files only"
    )
    evaluation.add_argument("--out", help="Output folder, default reports/experiment-<id>")

    ui = commands.add_parser(
        "ui",
        help="Explore the results in the browser: runs, timelines, trade-off and refined SLOs",
        description="Serve a local web app on the results of a database, read-only: the runs of an experiment, their "
        "timelines side by side, attainment against costs with the Pareto front, the refined SLOs to download, and "
        "the container logs. Needs the ui extra with Dash.",
    )
    _database_option(ui)
    ui.add_argument("--experiment", type=int, help="Experiment to open, default the latest. Others can be picked")
    ui.add_argument("--host", default="127.0.0.1", help="Address to serve on, default 127.0.0.1, only this machine")
    ui.add_argument("--port", type=int, default=8050, help="Port to serve on, default 8050")
    return root


def main(argv: Optional[List[str]] = None) -> None:
    arguments = parser().parse_args(argv)
    try:
        if arguments.command == "experiments":
            list_experiments(arguments.database)
        elif arguments.command == "ui":
            run_ui(arguments)
        else:
            run_evaluation(arguments)
    except (EvaluationError, OpenSloError, FileNotFoundError) as error:
        sys.exit(f"slof: {error}")
    except pydantic.ValidationError as error:
        sys.exit(f"slof: invalid evaluation config: {error}")


if __name__ == "__main__":
    main()
