"""
Evaluates the runs of an experiment against its OpenSLO SLOs and the costs of its evaluation section

    import slof

    exp = slof.load("oxn.sqlite")       # the latest experiment
    exp.summary(by="variant")           # attainment against costs per variant, on_front marks the Pareto front
    exp.refined_slos(exp.front()[0])    # the SLOs with the tightest objectives that variant met

See slof.evaluation.results for every frame, slof.plot for the figures and slof.evaluation.report for what
slof evaluate writes.
"""

from slof.evaluation.config import Cost, EvaluationConfig, Window
from slof.evaluation.data import EvaluationError
from slof.evaluation.objectives import ObjectiveInfo
from slof.evaluation.optimize import pareto
from slof.evaluation.results import DEFAULT_MARGIN, ExperimentResults, experiments, load, logs

__all__ = [
    "DEFAULT_MARGIN",
    "Cost",
    "EvaluationConfig",
    "EvaluationError",
    "ExperimentResults",
    "ObjectiveInfo",
    "Window",
    "experiments",
    "load",
    "logs",
    "pareto",
]
