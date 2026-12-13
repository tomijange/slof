"""
The params of carbon_autoscale: the replicas and resources of every target, or in mode hpa the bounds of its autoscaler

oxn checks them while it parses the spec, for params and for every band. CarbonAutoscaleTreatment applies them.
"""

from typing import Dict, Literal, Optional

from pydantic import Field, model_validator

from oxn.common.errors import OxnException
from oxn.common.utils import scale_time_string, time_string_to_seconds
from oxn.models.treatment_params import TimeString, TreatmentParams
from oxn.models.workload import AutoscalerSettings, ContainerResources, WorkloadSelector
from oxn.treatments.workload.deployment_resources import ResourceQuantities, requests_above_limits


class ScalingSettings(TreatmentParams):
    """
    What a target runs with: its replicas, and the requests and limits of its container, or in mode hpa the most
    replicas its autoscaler may set, and limits where that pins it
    """

    replicas: Optional[int] = Field(default=None, ge=0)
    """The replicas, by default the ones before the treatment"""
    max_replicas: Optional[int] = Field(default=None, ge=1)
    """Mode hpa only: the most replicas the autoscaler of the target may set"""
    requests: Optional[ResourceQuantities] = None
    """The requests. Resources left out keep their request from before the treatment"""
    limits: Optional[ResourceQuantities] = None
    """The limits. Resources left out keep their limit from before the treatment. In mode hpa only where max_replicas
    is min_replicas"""

    @model_validator(mode="after")
    def _requests_fit_limits(self) -> "ScalingSettings":
        problems = requests_above_limits(self.resources(ContainerResources()))
        if problems:
            raise ValueError(f"A request must not be higher than its limit: {', '.join(problems)}")
        return self

    @property
    def sets_resources(self) -> bool:
        return self.requests is not None or self.limits is not None

    def resources(self, before: ContainerResources) -> ContainerResources:
        """The resources with these settings: the ones before, with these requests and limits on top"""
        return ContainerResources(
            requests={**before.requests, **(self.requests.as_dict() if self.requests else {})},
            limits={**before.limits, **(self.limits.as_dict() if self.limits else {})},
        )

    def merged(self, override: "ScalingSettings") -> "ScalingSettings":
        """These settings with what an override sets on top, not checked, see CarbonAutoscaleParams"""

        def combine(mine: Optional[ResourceQuantities], theirs: Optional[ResourceQuantities]):
            values = {**(mine.as_dict() if mine else {}), **(theirs.as_dict() if theirs else {})}
            return ResourceQuantities.model_validate(values) if values else None

        return ScalingSettings.model_construct(
            replicas=override.replicas if override.replicas is not None else self.replicas,
            max_replicas=override.max_replicas if override.max_replicas is not None else self.max_replicas,
            requests=combine(self.requests, override.requests),
            limits=combine(self.limits, override.limits),
        )

    def describe(self) -> str:
        parts = []
        if self.replicas is not None:
            parts.append(f"{self.replicas} replicas")
        if self.max_replicas is not None:
            parts.append(f"at most {self.max_replicas} replicas")
        for kind, quantities in (("requests", self.requests), ("limits", self.limits)):
            if quantities is not None:
                parts.append(f"{kind} " + ", ".join(f"{name} {value}" for name, value in quantities.as_dict().items()))
        return ", ".join(parts) or "the state before the treatment"


class ScalingTarget(ScalingSettings):
    """A deployment the treatment scales, by the value of its label, with what it runs with on top of settings"""

    namespace: Optional[str] = Field(default=None, min_length=1)
    """By default the namespace of the treatment"""
    label_selector: Optional[str] = Field(default=None, min_length=1)
    """By default the label_selector of the treatment"""
    container: Optional[str] = Field(default=None, min_length=1)
    """The container whose resources change, or in mode hpa whose CPU request the autoscaler scales by, by default the
    first container of the pod template"""
    min_replicas: Optional[int] = Field(default=None, ge=1)
    """Mode hpa only: the fewest replicas the autoscaler of this target may set, by default hpa.min_replicas"""


class HpaSettings(TreatmentParams):
    """
    The load-based autoscaler every target gets in mode hpa, a HorizontalPodAutoscaler on Kubernetes

    The params set its max_replicas, as the carbon-aware KEDA operator sets the maxReplicaCount of a ScaledObject.
    Between min_replicas and that cap, it scales by CPU utilization.
    """

    cpu_utilization: int = Field(ge=1)
    """The target mean CPU use of a target's pods, in percent of their CPU request. Above 100 is allowed, as a pod may
    use more than its request up to its limit"""
    min_replicas: int = Field(default=1, ge=1)
    """The fewest replicas of every target, unless the target sets its own"""
    scale_down_stabilization: TimeString = "5m"
    """How far back the autoscaler looks before it removes replicas, real time. 5m is the default of Kubernetes"""


Mode = Literal["replicas", "hpa"]
"""replicas: the params set replicas, requests and limits, open loop. hpa: they set the max_replicas of a load-based
autoscaler, and limits where they pin it"""


class CarbonAutoscaleParams(TreatmentParams):
    """Params of carbon_autoscale: what every target runs with, in one band or without bands"""

    namespace: str
    """The namespace of the targets"""
    label_selector: str
    """The label key that selects the targets, for example app.kubernetes.io/name"""
    targets: Dict[str, ScalingTarget] = Field(min_length=1)
    """The deployments to scale, by the value of the label, each with what it runs with on top of settings, {} for
    settings as they are. A band patches a single target by its label"""
    settings: ScalingSettings = Field(default_factory=ScalingSettings)
    """What every target runs with, unless it sets its own"""
    mode: Mode = "replicas"
    """replicas: the params set replicas, requests and limits, open loop. hpa: every target gets a load-based
    autoscaler by hpa, and the params set its max_replicas, and limits where max_replicas is min_replicas"""
    hpa: Optional[HpaSettings] = None
    """The autoscaler of every target, mode hpa only"""

    @model_validator(mode="after")
    def _check_the_targets(self) -> "CarbonAutoscaleParams":
        for label in self.targets:
            problems = requests_above_limits(self.target_settings(label).resources(ContainerResources()))
            if problems:
                raise ValueError(f"Target {label}: a request must not be higher than its limit: {', '.join(problems)}")
        return self

    @model_validator(mode="after")
    def _check_the_mode(self) -> "CarbonAutoscaleParams":
        if self.mode == "replicas":
            if self.hpa is not None:
                raise ValueError("hpa only applies to mode hpa")
            for label, target in self.targets.items():
                if target.min_replicas is not None:
                    raise ValueError(f"Target {label}: min_replicas only applies to mode hpa")
                if self.target_settings(label).max_replicas is not None:
                    raise ValueError(f"Target {label}: max_replicas only applies to mode hpa")
            return self
        if self.hpa is None:
            raise ValueError("Mode hpa needs hpa, with at least cpu_utilization")
        for label in self.targets:
            settings = self.target_settings(label)
            if settings.replicas is not None or settings.requests is not None:
                # the autoscaler owns the replicas, and it measures the utilization against the CPU request
                raise ValueError(f"Target {label}: mode hpa sets max_replicas and limits, not replicas or requests")
            if settings.max_replicas is None:
                raise ValueError(f"Target {label}: mode hpa needs max_replicas")
            if settings.max_replicas < self.min_replicas(label):
                raise ValueError(
                    f"Target {label}: max_replicas {settings.max_replicas} is below min_replicas "
                    f"{self.min_replicas(label)}"
                )
            if settings.limits is not None and settings.max_replicas != self.min_replicas(label):
                # a pod the autoscaler starts gets the resources of the template, not those of the band
                raise ValueError(
                    f"Target {label}: limits in mode hpa need max_replicas equal to min_replicas "
                    f"{self.min_replicas(label)}, so the autoscaler starts no pod without them"
                )
        return self

    def sped_up(self, factor: float) -> "CarbonAutoscaleParams":
        """The scale-down stabilization of the autoscalers factor times shorter, as it is real time of the run"""
        if self.hpa is None:
            return self
        stabilization = scale_time_string(self.hpa.scale_down_stabilization, factor)
        return self.model_copy(update={"hpa": self.hpa.model_copy(update={"scale_down_stabilization": stabilization})})

    def min_replicas(self, label: str) -> int:
        """The fewest replicas the autoscaler of a target may set in mode hpa"""
        own = self.targets[label].min_replicas
        if own is not None:
            return own
        return self.hpa.min_replicas if self.hpa is not None else 1

    def autoscaler(self, label: str) -> AutoscalerSettings:
        """The autoscaler of a target, mode hpa only"""
        if self.hpa is None:
            raise OxnException(message="carbon_autoscale has no hpa settings, it is not in mode hpa")
        return AutoscalerSettings(
            min_replicas=self.min_replicas(label),
            max_replicas=self.target_settings(label).max_replicas or self.min_replicas(label),
            cpu_utilization=self.hpa.cpu_utilization,
            scale_down_stabilization=time_string_to_seconds(self.hpa.scale_down_stabilization),
        )

    def workload(self, label: str) -> WorkloadSelector:
        """The deployment of a target, as the orchestrator takes it"""
        target = self.targets[label]
        return WorkloadSelector(
            namespace=target.namespace or self.namespace,
            label_selector=target.label_selector or self.label_selector,
            label=label,
        )

    def target_settings(self, label: str) -> ScalingSettings:
        """What a target runs with: settings, with what the target sets on top"""
        return self.settings.merged(self.targets[label])

    def describe(self) -> str:
        text = f"{self.settings.describe()} for {len(self.targets)} targets"
        different = [
            f"{label} {self.target_settings(label).describe()}"
            for label in self.targets
            if self.target_settings(label) != self.settings
        ]
        return text + (f", except {'; '.join(different)}" if different else "")
