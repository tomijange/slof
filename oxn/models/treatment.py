"""
Purpose: Defines the base classes for treatments.
Functionality: Provides the abstract base class Treatment. A treatment applies a change in inject() and reverts it in
    clean(). When that happens is up to the spec and the runner, not the treatment. Each treatment declares its action
    key and the model of its params, see oxn/models/treatment_params.py.
Connection: Base class of the treatment implementations in oxn/treatments/, which oxn.core.runner.ExperimentRunner
    applies in the stage and order of the spec.
"""

import abc
import dataclasses
import logging
import uuid
from typing import Any, ClassVar, Generic, List, Mapping, Optional, TypeVar, cast

import pandas as pd
import pydantic

from oxn.common.errors import OxnException
from oxn.common.utils import humanize_utc_timestamp
from oxn.models.orchestrator import Orchestrator
from oxn.models.treatment_params import TreatmentParams

logger = logging.getLogger(__name__)

P = TypeVar("P", bound=TreatmentParams)


@dataclasses.dataclass(frozen=True)
class TreatmentStep:
    """A change a treatment applies some time after its injection, see Treatment.steps"""

    offset: float
    """Seconds after the injection"""
    target: Any
    """What Treatment.apply_step applies, defined by the treatment"""
    description: str = ""
    """What the step does, for the log"""


class Treatment(abc.ABC, Generic[P]):
    """
    Base class of all treatments

    A treatment applies its change in inject() and reverts it in clean(), and returns from both as soon as that is done.
    The spec decides when the runner calls them: before the load or while it runs, after a wait, and for how long. See
    oxn.models.experiment_spec.TreatmentDescription.

    A subclass sets action, the key that selects it in the experiment specification, and Params, the model of its
    params section. The spec validates the params with that model while parsing, before anything is deployed, so a
    treatment instance always holds valid params.
    """

    action: ClassVar[str]
    """The key that selects this treatment in the action field of the experiment specification"""
    Params: ClassVar[type[TreatmentParams]] = TreatmentParams
    """The model of the params section, a subclass of TreatmentParams with the same type as P"""

    def __init__(self, params: P | Mapping[str, Any], name: str, orchestrator: Orchestrator):
        self.id: str = uuid.uuid4().hex
        """Random machine-readable unique identifier"""
        self.name: str = name
        """The name of the treatment as provided in the experiment specification"""
        self.orchestrator: Orchestrator = orchestrator
        """A reference to the orchestrator instance"""
        try:
            self.params: P = cast(P, self.validate_params(params))
            """The validated params from the experiment specification"""
        except pydantic.ValidationError as e:
            raise OxnException(message=f"Invalid params for treatment {name}", explanation=str(e))
        self.start: float | None = None
        """A unix float timestamp in utc indicating when the treatment instance has been started"""
        self.end: float | None = None
        """A unix float timestamp in utc indicating when the treatment instance has finished execution"""
        self.messages: List[str] = []
        """A list of strings to provide helpful messages to the user in case of any errors"""

        if not self._validate_orchestrator():
            raise OxnException(
                message=f"Invalid orchestrator for {self.__repr__()} provided.",
                explanation="\n".join(self.messages),
            )

    @classmethod
    def validate_params(cls, params: TreatmentParams | Mapping[str, Any]) -> TreatmentParams:
        """
        Return the params as an instance of Params

        Params from the spec are already validated and returned as they are. Mappings, for example from tests or
        extension code, and params of another model are validated here.

        :raises pydantic.ValidationError: if the params do not match Params
        """
        if isinstance(params, cls.Params):
            return params
        if isinstance(params, pydantic.BaseModel):
            params = params.model_dump()
        return cls.Params.model_validate(params)

    def __repr__(self):
        params = ", ".join(f"{key}={value}" for key, value in self.params.model_dump().items())
        return f"{self.__class__.__name__}(name={self.name}, {params})"

    @property
    def treatment_type(self):
        return self.__class__.__name__

    @property
    def short_id(self):
        """Return the truncated id for the treatment instance"""
        return self.id[:8]

    @property
    def humanize_start_time(self):
        """Provide a human-readable version of the start timestamp"""
        return humanize_utc_timestamp(self.start)

    @property
    def humanize_end_time(self):
        """Provide a human-readable version of the end timestamp"""
        return humanize_utc_timestamp(self.end)

    @abc.abstractmethod
    def preconditions(self) -> bool:
        """
        Return true if the preconditions for this treatment are met.

        Preconditions can be anything that is required for the treatment to successfully execute,
        such as third-party software. An implementation of this message should populate the messages
        instance variable to provide helpful error messages in case of unmet preconditions.
        The runner checks them after the deploy and the setup treatments, before the load starts.

        :return: A boolean indicating if the preconditions for this treatment are met
        """
        logger.info(f"Checking preconditions for treatment {self.name}")
        return True

    @abc.abstractmethod
    def inject(self) -> None:
        """
        Apply the treatment and return. This method takes no arguments, it reads its arguments from self.params.

        It does not wait for the treatment to take its time, the runner does, see TreatmentDescription.duration.

        :return: None
        """
        logger.info(f"Injecting treatment {self.name}")

    @abc.abstractmethod
    def clean(self) -> None:
        """
        Revert what inject changed. The runner calls it after the treatment's duration or when the load ends.
        :return:
        """
        logger.info(f"Cleaning treatment {self.name}")

    def steps(self) -> List[TreatmentStep]:
        """
        Changes to apply after inject, ordered by their offset. None by default

        The runner applies them in the load stage, each at its offset after the injection, and only cleans the
        treatment after the last one. They come from the params alone, so the same spec gives the same steps.
        """
        return []

    def apply_step(self, step: TreatmentStep) -> None:
        """Apply one of the steps and return when it is in place"""

    def records(self) -> Optional[pd.DataFrame]:
        """
        What the treatment recorded during the run, None by default

        The engine writes it to the store next to the responses, under treatment_<name>. Like a metric response, it
        has a timestamp column in seconds and is indexed by that time.
        """
        return None

    def _validate_orchestrator(self) -> bool:
        """
        Return true if the orchestrator is suitable for this treatment

        Treatments that only use the methods of oxn.models.orchestrator.Orchestrator work with every orchestrator,
        which is the default. A treatment that needs more overrides this and explains why in self.messages, see
        oxn.treatments.kubernetes.KubernetesTreatment.
        """
        return True
