"""
Purpose: Speeds up the timeline of a run by a factor, for oxn --time-factor. Meant for development only.
Functionality: Divides every time on the timeline of a run in an experiment spec by the factor: the load time, the wait
    and duration of the treatments, the windows of the responses and the times treatment params plan their steps by.
Connection: Applied by validation.load_variants to every variant after it is parsed, so the engine and oxn plan see
    the faster spec.

Times of the SUE stay as written, such as a network delay or a metrics export interval, and so do the trace times of
experiment.carbon: replayed over a shorter time, the trace runs faster. The params of every band are sped up like
the params of their treatment, so the scale-down stabilization of carbon_autoscale in mode hpa is divided by the
factor in every band. Deployment and orchestration timeouts stay too.
"""

from typing import Optional

from oxn.common.utils import scale_time_string
from oxn.models.experiment_spec import ExperimentSpec
from oxn.models.treatment_spec import TreatmentDescription


def _scale_optional(value: Optional[str], factor: float) -> Optional[str]:
    return None if value is None else scale_time_string(value, factor)


def _speed_up_treatment(description: TreatmentDescription, factor: float) -> TreatmentDescription:
    return description.model_copy(
        update={
            "wait": _scale_optional(description.wait, factor),
            "duration": _scale_optional(description.duration, factor),
            "params": description.params.sped_up(factor),
            "bands": None if description.bands is None else [band.sped_up(factor) for band in description.bands],
        }
    )


def speed_up(spec: ExperimentSpec, factor: float) -> ExperimentSpec:
    """The spec with its run timeline factor times faster. A factor of 1 returns the spec as is"""
    if factor == 1:
        return spec
    experiment = spec.experiment
    responses = [
        response.model_copy(
            update={
                "left_window": scale_time_string(response.left_window, factor),
                "right_window": scale_time_string(response.right_window, factor),
            }
        )
        for response in experiment.responses
    ]
    treatments = [_speed_up_treatment(description, factor) for description in experiment.treatments]
    loadgen = experiment.loadgen.model_copy(update={"run_time": scale_time_string(experiment.loadgen.run_time, factor)})
    return spec.model_copy(
        update={
            "experiment": experiment.model_copy(
                update={
                    "responses": responses,
                    "treatments": treatments,
                    "loadgen": loadgen,
                    "carbon": None if experiment.carbon is None else experiment.carbon.sped_up(factor),
                }
            )
        }
    )
