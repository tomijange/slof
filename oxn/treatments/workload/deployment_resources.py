"""Change the CPU and memory requests and limits of a container of a workload"""

import logging
import re
from decimal import Decimal
from typing import Annotated, Dict, List, Optional

from pydantic import AfterValidator, BeforeValidator, Field, model_validator

from oxn.common.errors import OxnException
from oxn.models.treatment import Treatment
from oxn.models.treatment_params import PodSelectorParams, TreatmentParams
from oxn.models.workload import ContainerResources

logger = logging.getLogger(__name__)

QUANTITY_SUFFIXES = {
    "": Decimal(1),
    "m": Decimal("0.001"),
    "k": Decimal(10) ** 3,
    "M": Decimal(10) ** 6,
    "G": Decimal(10) ** 9,
    "T": Decimal(10) ** 12,
    "P": Decimal(10) ** 15,
    "E": Decimal(10) ** 18,
    "Ki": Decimal(2) ** 10,
    "Mi": Decimal(2) ** 20,
    "Gi": Decimal(2) ** 30,
    "Ti": Decimal(2) ** 40,
    "Pi": Decimal(2) ** 50,
    "Ei": Decimal(2) ** 60,
}
"""The suffixes of Kubernetes quantities and their factors, without the exponent forms like 1e3"""

QUANTITY_REGEX = r"(\d+(?:\.\d+)?)(m|k|M|G|T|P|E|Ki|Mi|Gi|Ti|Pi|Ei)?"


def quantity_value(quantity: str) -> Decimal:
    """The number a Kubernetes quantity stands for, like 0.5 for 500m or 268435456 for 256Mi"""
    match = re.fullmatch(QUANTITY_REGEX, quantity)
    if match is None:
        raise ValueError(f"{quantity} is not a quantity like 500m, 2 or 256Mi")
    return Decimal(match.group(1)) * QUANTITY_SUFFIXES[match.group(2) or ""]


def _number_to_string(value: object) -> object:
    """Accept numbers, as YAML reads cpu: 2 and memory: 268435456 as numbers"""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return value


def _check_cpu(value: str) -> str:
    if not re.fullmatch(r"\d+(\.\d+)?m?", value):
        raise ValueError("Expected CPU cores like 2 or 0.5, or millicores like 500m")
    return value


def _check_memory(value: str) -> str:
    if not re.fullmatch(r"\d+(\.\d+)?(k|M|G|T|P|E|Ki|Mi|Gi|Ti|Pi|Ei)?", value):
        # m is a valid suffix for Kubernetes, but 256m memory is 0.256 bytes, almost always a typo for 256Mi
        raise ValueError("Expected bytes like 256Mi, 1Gi or 500M. Use Mi or M for megabytes, m means a thousandth")
    return value


CpuQuantity = Annotated[
    str,
    BeforeValidator(_number_to_string),
    AfterValidator(_check_cpu),
    Field(json_schema_extra={"type": ["string", "number"], "pattern": r"^\d+(\.\d+)?m?$", "examples": ["500m", 2]}),
]
"""CPU in the Kubernetes format, cores or millicores"""

MemoryQuantity = Annotated[
    str,
    BeforeValidator(_number_to_string),
    AfterValidator(_check_memory),
    Field(
        json_schema_extra={
            "type": ["string", "integer"],
            "pattern": r"^\d+(\.\d+)?(k|M|G|T|P|E|Ki|Mi|Gi|Ti|Pi|Ei)?$",
            "examples": ["256Mi", "1Gi"],
        }
    ),
]
"""Memory in the Kubernetes format, bytes with an optional suffix"""


class ResourceQuantities(TreatmentParams):
    """CPU and memory of a request or a limit, at least one of them"""

    cpu: Optional[CpuQuantity] = None
    memory: Optional[MemoryQuantity] = None

    @model_validator(mode="after")
    def _one_is_set(self) -> "ResourceQuantities":
        if self.cpu is None and self.memory is None:
            raise ValueError("Set cpu, memory or both")
        return self

    def as_dict(self) -> Dict[str, str]:
        """The set quantities by resource name"""
        return {name: value for name, value in (("cpu", self.cpu), ("memory", self.memory)) if value is not None}


class DeploymentResourcesParams(PodSelectorParams):
    """Params of deployment_resources"""

    requests: Optional[ResourceQuantities] = None
    """The requests while the treatment is in place. Resources it leaves out keep their request"""
    limits: Optional[ResourceQuantities] = None
    """The limits while the treatment is in place. Resources it leaves out keep their limit"""
    container: Optional[str] = Field(default=None, min_length=1)
    """The container whose resources change, by default the first container of the pod template"""

    @model_validator(mode="after")
    def _requests_fit_limits(self) -> "DeploymentResourcesParams":
        if self.requests is None and self.limits is None:
            raise ValueError("Set requests, limits or both")
        problems = requests_above_limits(self.resources(ContainerResources()))
        if problems:
            raise ValueError(f"A request must not be higher than its limit: {', '.join(problems)}")
        return self

    def resources(self, before: ContainerResources) -> ContainerResources:
        """The resources while the treatment is in place: the ones before, with the requests and limits of the params"""
        return ContainerResources(
            requests={**before.requests, **(self.requests.as_dict() if self.requests else {})},
            limits={**before.limits, **(self.limits.as_dict() if self.limits else {})},
        )


def requests_above_limits(resources: ContainerResources) -> List[str]:
    """Describe every resource whose request is higher than its limit, which Kubernetes rejects"""
    problems = []
    for name, request in resources.requests.items():
        limit = resources.limits.get(name)
        if limit is None:
            continue
        try:
            if quantity_value(request) > quantity_value(limit):
                problems.append(f"{name} request {request} is above its limit {limit}")
        except ValueError:
            # a quantity of the chart in a form this check does not parse, the API server checks it
            continue
    return problems


class DeploymentResourcesTreatment(Treatment[DeploymentResourcesParams]):
    """
    Will change the CPU and memory requests and limits of a container of a workload and back to the ones before.
    """

    action = "deployment_resources"
    Params = DeploymentResourcesParams

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.resources_before: Optional[ContainerResources] = None

    def preconditions(self) -> bool:
        super().preconditions()
        return True

    def inject(self) -> None:
        super().inject()
        workload = self.params.workload
        container = self.params.container
        try:
            before = self.orchestrator.get_resources(workload, container)
        except OxnException as e:
            self.messages.append(str(e.message))
            return
        resources = self.params.resources(before)
        problems = requests_above_limits(resources)
        if problems:
            # the other value comes from the chart, so the spec check could not see it
            self.messages.append(
                f"Resources of workload with {workload} not changed, a request must not be higher than its limit: "
                f"{', '.join(problems)}. Set the request and the limit in the treatment"
            )
            return
        self.resources_before = before
        try:
            self.orchestrator.set_resources(workload, resources, container)
            self.orchestrator.wait_for_rollout(workload, "changing the resources")
        except OxnException as e:
            self.messages.append(str(e.message))
            return
        logger.info(
            f"Resources of workload with {workload} changed to requests {resources.requests or 'none'} "
            f"and limits {resources.limits or 'none'}"
        )

    def clean(self) -> None:
        """Change the requests and limits back to the ones before inject"""
        super().clean()
        if self.resources_before is None:
            # inject did not change the resources
            return
        workload = self.params.workload
        try:
            self.orchestrator.set_resources(workload, self.resources_before, self.params.container)
            self.orchestrator.wait_for_rollout(workload, "changing the resources back")
        except OxnException as e:
            self.messages.append(str(e.message))
            return
        logger.info(f"Resources of workload with {workload} changed back")
