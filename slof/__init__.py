"""
The results of SLOF experiments: load them, judge them against SLOs, trade them off against costs and plot them

This package does not import oxn, so evaluation code can use it without the engine, its treatments or the Kubernetes
client.

    import slof

    slof.experiments("oxn.sqlite")             # what the database holds
    exp = slof.load("oxn.sqlite", 3)           # one experiment, the latest without an id
    exp.summary(by="variant")                  # attainment against costs, with the Pareto front
    slof.plot.tradeoff(exp, x="carbon")        # the figure of it
    slof.logs("oxn.sqlite", 3)                 # the container logs of its runs, failed ones included

The SQLAlchemy models of the database are in slof.models, for queries of your own:

    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from slof.models import Run

    with Session(slof.connect("oxn.sqlite", read_only=True)) as session:
        runs = session.scalars(select(Run).where(Run.experiment_id == 3)).all()
"""

from typing import Any

from slof.database import DEFAULT_DATABASE, connect

__all__ = ["DEFAULT_DATABASE", "ExperimentResults", "connect", "experiments", "load", "logs", "pareto", "plot"]

_EVALUATION = {"ExperimentResults", "experiments", "load", "logs", "pareto"}


def __getattr__(name: str) -> Any:
    # oxn imports slof.database and slof.models while it runs. The evaluation and matplotlib load only when used
    if name in _EVALUATION:
        import slof.evaluation

        return getattr(slof.evaluation, name)
    if name == "plot":
        import slof.plot

        return slof.plot
    raise AttributeError(f"module 'slof' has no attribute {name!r}")
