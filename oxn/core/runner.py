"""
Purpose: Manages the execution of an experiment run.
Functionality: Applies treatments, runs the experiment, and collects results.
Connection: Core component that uses treatments and observer to perform an experiment.

Experiment runner"""

import logging
import math
import time
from typing import Callable, Dict, List, Optional, Tuple

import pandas as pd

from oxn.common.errors import OxnException
from oxn.common.utils import utc_timestamp
from oxn.core.matrix import Variant
from oxn.models.carbon import clock
from oxn.models.experiment_spec import ExperimentSpec
from oxn.models.orchestrator import Orchestrator
from oxn.models.treatment import Treatment
from oxn.models.treatment_spec import TreatmentDescription, TreatmentStage
from oxn.observability.observer import Observer
from oxn.treatments.registry import TreatmentRegistry

logger = logging.getLogger(__name__)


class ExperimentRunner:
    """
    Class that represents execution of experiments

    From the perspective of the runner, it always executes only a single run of an experiment.
    Multiple runs, asynchronous runs should be handled outside the runner.
    The runner builds the treatments and applies them in the stage and order of the spec: setup treatments before the
    load, load treatments while it runs, each after its wait and for its duration. It then observes the responses.
    The engine stores them with the start and end of every treatment, evaluation relates the two.

    """

    def __init__(
        self,
        orchestrator: Orchestrator,
        config: ExperimentSpec,
        config_filename=None,
        treatment_registry: TreatmentRegistry | None = None,
        variant: Variant | None = None,
    ):
        self.orchestrator = orchestrator
        self.config = config
        """Experiment specification"""
        self.config_filename = config_filename
        """Experiment specification filename"""
        self.variant = variant if variant is not None else Variant()
        """The variant of the spec's matrix this run executes, one without levels for a spec without a matrix"""
        self.experiment_id: int | None = None
        """The id of the experiment in the database, set by the engine"""
        self.run_id: int | None = None
        """The id of this run in the database, set by the engine"""
        self.treatments: Dict[str, Treatment] = {}
        """Treatments to execute for this run, by name in the order of the spec"""
        self.descriptions: Dict[str, TreatmentDescription] = {}
        """The spec entries of the treatments, with their stage, wait and duration"""
        self.applied: List[Treatment] = []
        """Treatments injected and not cleaned yet, in the order they were injected"""
        self.experiment_start: float | None = None
        """Experiment start as UTC unix timestamp in seconds"""
        self.experiment_end: float | None = None
        """Experiment end as UTC unix timestamp in seconds"""
        self.treatment_registry = treatment_registry if treatment_registry is not None else TreatmentRegistry()
        """The treatments the spec can use, including user-supplied ones"""
        self.observer = Observer(orchestrator=self.orchestrator, config=self.config)
        """Observer for response variables"""
        self.carbon = config.experiment.carbon
        """The carbon curve of the spec, None without one"""
        self.carbon_evaluations = self.carbon.evaluations() if self.carbon is not None else []
        """Every evaluation of the bands during the replay, planned from the spec"""
        self.carbon_start: Optional[float] = None
        """When the replay started as UTC unix timestamp: with the treatments with bands, or with the load stage"""
        self.carbon_applied: Dict[float, float] = {}
        """When the treatments with bands had the band of the evaluation at an offset, for every change"""
        self._build_treatments()
        """Populate the treatment dict from the config"""

    def __repr__(self):
        return f"ExperimentRunner(config={self.config_filename}, variant={self.variant.id}, run={self.run_id})"

    def _build_treatments(self) -> None:
        """Build a representation of treatments defined in config"""
        for treatment in self.config.experiment.treatments:
            self.descriptions[treatment.name] = treatment
            self.treatments[treatment.name] = self.treatment_registry.build(treatment, orchestrator=self.orchestrator)
            self._check_steps(self.treatments[treatment.name], treatment)
            logger.debug("Successfully built treatment %s", self.treatments[treatment.name])
        logger.info("Built %s treatments: %s", len(self.treatments), list(self.treatments))

    @staticmethod
    def _check_steps(treatment: Treatment, description: TreatmentDescription) -> None:
        """Reject steps the runner cannot apply, before anything is deployed"""
        steps = treatment.steps()
        if not steps:
            return
        if description.stage != "load":
            raise OxnException(
                message=f"Treatment {treatment.name} applies {len(steps)} steps and needs stage: load",
                explanation="Steps are applied at their offsets after the injection, which only the load stage has",
            )
        duration = description.duration_seconds
        if duration is not None and duration < steps[-1].offset:
            raise OxnException(
                message=f"Treatment {treatment.name} ends before its last step",
                explanation=f"Its duration is {description.duration}, its last step comes {steps[-1].offset:.0f}s "
                "after the injection. Make the duration longer or leave it out",
            )

    def _stage(self, stage: TreatmentStage) -> List[Tuple[Treatment, TreatmentDescription]]:
        """The treatments of a stage with their descriptions, in the order of the spec"""
        return [
            (self.treatments[name], description)
            for name, description in self.descriptions.items()
            if description.stage == stage
        ]

    def _inject(self, treatment: Treatment, on_change: Optional[Callable[[], None]]) -> None:
        logger.info(f"Injecting treatment {treatment.name}")
        treatment.start = utc_timestamp()
        self.applied.append(treatment)
        if on_change is not None:
            on_change()
        treatment.inject()

    def _clean(self, treatment: Treatment, on_change: Optional[Callable[[], None]]) -> None:
        logger.info(f"Cleaning treatment {treatment.name}")
        treatment.clean()
        treatment.end = utc_timestamp()
        self.applied.remove(treatment)
        if on_change is not None:
            on_change()

    def check_preconditions(self, stage: TreatmentStage) -> None:
        """
        Raise if a treatment of the stage does not meet its preconditions

        The engine checks the setup treatments before it applies them, as their own changes can fail them: the
        autoscalers carbon_autoscale creates in mode hpa are the ones its preconditions look for. It checks the load
        treatments after the setup ones are applied and the SUE is ready, which is what they run on.
        """
        for treatment, _ in self._stage(stage):
            logger.debug(f"Checking preconditions of treatment {treatment.name}")
            if not treatment.preconditions():
                raise OxnException(
                    message=f"Error while checking preconditions for treatment {treatment.name} which is class "
                    f"{treatment.__class__}",
                    explanation="\n".join(treatment.messages),
                )

    def apply_setup_treatments(self) -> None:
        """Inject the setup treatments in the order of the spec. They stay until clean_treatments"""
        logger.info("Applying setup treatments")
        for treatment, _ in self._stage("setup"):
            self._inject(treatment, on_change=None)

    def run_load_treatments(self, on_change: Optional[Callable[[], None]] = None) -> None:
        """
        Wait for the left window, then run the load treatments in the order of the spec

        Each treatment waits for its wait, is injected, and is cleaned after its duration. The next one starts when the
        previous one is done. A treatment without a duration stays until clean_treatments, and the next one starts
        right away.

        on_change is called after every treatment starts and ends, for example to update the live dashboard
        """
        ttw_left = self.observer.time_to_wait_left()
        logger.info(f"Sleeping for {ttw_left} seconds")
        time.sleep(ttw_left)
        logger.info("Running load treatments")
        followers: Optional[List[Tuple[Treatment, TreatmentDescription]]] = [
            (treatment, description) for treatment, description in self._stage("load") if description.bands is not None
        ]
        if self.carbon is not None and not followers:
            # nothing follows the curve, it is only recorded, for the carbon of the run
            self.carbon_start = utc_timestamp()
        for treatment, description in self._stage("load"):
            if description.bands is not None:
                # the first treatment with bands runs all of them, for the whole replay
                if followers:
                    self._follow_carbon(followers, on_change)
                    followers = None
                continue
            if description.wait_seconds:
                logger.info(f"Waiting {description.wait} before treatment {treatment.name}")
                time.sleep(description.wait_seconds)
            self._inject(treatment, on_change)
            injected = time.monotonic()
            self._apply_steps(treatment, injected, on_change)
            duration = description.duration_seconds
            if duration is None:
                logger.info(f"Treatment {treatment.name} stays until the load ends")
                continue
            logger.info(f"Keeping treatment {treatment.name} for {description.duration}")
            # the steps took part of the duration already
            time.sleep(max(0.0, duration - (time.monotonic() - injected)) if treatment.steps() else duration)
            self._clean(treatment, on_change)
            if treatment.start is not None and treatment.end is not None:
                logger.info(f"Treatment {treatment.name} took {treatment.end - treatment.start:.1f}s")
        logger.info("Ran load treatments")

    def _follow_carbon(
        self, followers: List[Tuple[Treatment, TreatmentDescription]], on_change: Optional[Callable[[], None]]
    ) -> None:
        """
        Replay the carbon curve with the treatments that follow it

        Injects every one of them with the params of the first band, gives them the params of each new band when it
        changes, and cleans them, the last one first, when the replay ends.
        """
        assert self.carbon is not None
        first = self.carbon_evaluations[0]
        names = ", ".join(treatment.name for treatment, _ in followers)
        logger.info(
            f"Replaying the carbon curve over {self.carbon.replay_over} with {names}, {self.carbon.mode} mode, "
            f"{first.intensity:.0f} gCO2/kWh at {clock(first.trace_time)}, band {first.band}: "
            f"{self.carbon.describe_band(first.band)}"
        )
        self.carbon_start = utc_timestamp()
        started = time.monotonic()
        for treatment, description in followers:
            treatment.params = description.params_in_band(first.band)
            self._inject(treatment, on_change)
        self.carbon_applied[first.offset] = utc_timestamp()
        for evaluation in self.carbon_evaluations[1:]:
            if not evaluation.change:
                continue
            delay = started + evaluation.offset - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -1:
                logger.warning(f"Band change at {evaluation.offset:.0f}s starts {-delay:.0f}s late")
            logger.info(
                f"Carbon at {evaluation.offset:.0f}s: {evaluation.intensity:.0f} gCO2/kWh at "
                f"{clock(evaluation.trace_time)} of the trace, band {evaluation.band}: "
                f"{self.carbon.describe_band(evaluation.band)}"
            )
            for treatment, description in followers:
                treatment.change_params(description.params_in_band(evaluation.band))
            self.carbon_applied[evaluation.offset] = utc_timestamp()
            if on_change is not None:
                on_change()
        time.sleep(max(0.0, started + self.carbon.replay_seconds - time.monotonic()))
        for treatment, _ in reversed(followers):
            self._clean(treatment, on_change)

    def carbon_records(self) -> Optional[pd.DataFrame]:
        """
        Every evaluation of the bands until the end of the load treatments, None without a carbon curve or replay

        timestamp, trace_time, intensity, wanted_band, band, change, and applied_at: when the treatments with bands
        had the band of a change, NaN for evaluations that changed nothing or if no treatment follows the curve.
        """
        if self.carbon_start is None:
            return None
        rows = []
        for evaluation in self.carbon_evaluations:
            timestamp = self.carbon_start + evaluation.offset
            if self.experiment_end is not None and timestamp > self.experiment_end:
                break
            rows.append(
                {
                    "timestamp": timestamp,
                    "trace_time": evaluation.trace_time,
                    "intensity": evaluation.intensity,
                    "wanted_band": evaluation.wanted,
                    "band": evaluation.band,
                    "change": evaluation.change,
                    "applied_at": self.carbon_applied.get(evaluation.offset, math.nan),
                }
            )
        return pd.DataFrame(rows)

    def _apply_steps(self, treatment: Treatment, injected: float, on_change: Optional[Callable[[], None]]) -> None:
        """Apply the steps of a treatment at their offsets after injected, a time.monotonic() value"""
        for step in treatment.steps():
            delay = injected + step.offset - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -1:
                logger.warning(f"Step of {treatment.name} at {step.offset:.0f}s starts {-delay:.0f}s late")
            logger.info(f"Treatment {treatment.name}, step at {step.offset:.0f}s: {step.description}")
            treatment.apply_step(step)
            if on_change is not None:
                on_change()

    def clean_treatments(self, stage: Optional[TreatmentStage] = None) -> None:
        """
        Clean every treatment that is still in place, or only those of a stage, the last one injected first

        The engine cleans the load treatments when they end and the setup treatments only after the load stopped:
        a setup treatment is part of the variant, and reverting it while the load runs, such as rolling back an
        image, would fail requests that belong to no variant.
        """
        cleaning = [
            treatment
            for treatment in reversed(list(self.applied))
            if stage is None or self.descriptions[treatment.name].stage == stage
        ]
        if cleaning:
            logger.info(f"Cleaning the {stage + ' ' if stage else ''}treatments that are still in place")
        for treatment in cleaning:
            self._clean(treatment, on_change=None)

    def observe_response_variables(self) -> None:
        self.observer.initialize_variables()
        ttw_right = self.observer.time_to_wait_right()
        logger.info(f"Sleeping for {ttw_right} seconds")
        time.sleep(ttw_right)
        self.observer.observe()
        logger.info("Observed response variables")
