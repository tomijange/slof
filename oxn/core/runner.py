"""
Purpose: Manages the execution of an experiment run.
Functionality: Applies treatments, runs the experiment, and collects results.
Connection: Core component that uses treatments and observer to perform an experiment.

Experiment runner"""

import datetime
import hashlib
import logging
import time
import uuid
from typing import Callable, Dict, List, Optional, Tuple

from oxn.common import utils
from oxn.common.errors import OxnException
from oxn.common.utils import utc_timestamp
from oxn.core.matrix import Variant
from oxn.models.experiment_spec import ExperimentSpec, TreatmentDescription, TreatmentStage
from oxn.models.orchestrator import Orchestrator
from oxn.models.treatment import Treatment
from oxn.observability.observer import Observer
from oxn.treatments.registry import TreatmentRegistry

logger = logging.getLogger(__name__)


class ExperimentRunner:
    """
    Class that represents execution of experiments

    From the perspective of the runner, it always executes only a single run of an experiment.
    Multiple runs, asynchronous runs should be handled outside the runner.
    The runner builds the treatments and applies them in the stage and order of the spec: setup treatments before the
    load, load treatments while it runs, each after its wait and for its duration. It then observes the responses
    and labels the resulting data with treatment information.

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
        self.id = uuid.uuid4().hex
        """Random and unique ID to identify runs"""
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
        self.hash: str | None = None
        """SHA-256 of the experiment key, None without a spec path"""
        self._compute_hash()
        """Compute unique identifiers for runs and experiment config"""
        self._build_treatments()
        """Populate the treatment dict from the config"""

    def __repr__(self):
        return f"ExperimentRunner(config={self.experiment_key}, hash={self.short_hash}, run={self.short_id})"

    @property
    def experiment_key(self) -> str | None:
        """The spec path, followed by the variant id in brackets if the spec has a matrix. None without a spec path"""
        if not self.config_filename:
            return None
        return self.variant.key(self.config_filename)

    @property
    def short_id(self) -> str:
        """Return the truncated run id for this experiment"""
        return self.id[:8]

    @property
    def short_hash(self) -> str | None:
        """Return the truncated hash for this experiment"""
        if self.hash is None:
            return None
        return self.hash[:8]

    @property
    def humanize_start_timestamp(self) -> datetime.datetime:
        """Return the human-readable start timestamp"""
        return utils.humanize_utc_timestamp(self.experiment_start)

    @property
    def humanize_end_timestamp(self) -> datetime.datetime:
        """Return the human-readable start timestamp"""
        return utils.humanize_utc_timestamp(self.experiment_end)

    def _compute_hash(self) -> None:
        """Hash the experiment key to identify the spec, and the variant of its matrix"""
        if self.experiment_key:
            hash = hashlib.sha256(self.experiment_key.encode("utf-8"), usedforsecurity=False)
            self.hash = hash.hexdigest()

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
        for treatment, description in self._stage("load"):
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

    def clean_treatments(self) -> None:
        """Clean every treatment that is still in place, the last one injected first"""
        if self.applied:
            logger.info("Cleaning the treatments that are still in place")
        for treatment in reversed(list(self.applied)):
            self._clean(treatment, on_change=None)

    def observe_response_variables(self) -> None:
        self.observer.initialize_variables()
        ttw_right = self.observer.time_to_wait_right()
        logger.info(f"Sleeping for {ttw_right} seconds")
        time.sleep(ttw_right)
        self.observer.observe()
        logger.info("Observed response variables")
        self._label()

    def clear(self) -> None:
        """Clear the storage of the runner"""
        self.experiment_end = None
        self.experiment_start = None

    def _label(self) -> None:
        """Label the observed data with information from the treatments"""
        for treatment in self.treatments.values():
            if treatment.start is None or treatment.end is None:
                logger.warning(f"Treatment {treatment.name} did not run to its end, its column is left out")
                continue
            for response_id, response_variable in self.observer.variables().items():
                # the observer already warned about variables it could not capture
                if response_variable.data is None:
                    continue
                response_variable.label(
                    treatment_end=treatment.end,
                    treatment_start=treatment.start,
                    label_column=treatment.name,
                    label=treatment.name,
                )
