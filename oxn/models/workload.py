"""
Purpose: Names the parts of the SUE that treatments act on, independent of the orchestrator.
Functionality: WorkloadSelector selects a workload, WorkloadInstance is one running copy of it, ContainerResources
    are the compute resources of one container of it, AutoscalerSettings a load-based autoscaler of it, ContainerLog
    the log of one container of one copy.
Connection: Treatments pass them to the methods of oxn.models.orchestrator.Orchestrator. PodSelectorParams in
    oxn/models/treatment_params.py builds a WorkloadSelector from the params of a treatment.
"""

from dataclasses import dataclass, field
from typing import Dict, Optional


@dataclass(frozen=True)
class WorkloadSelector:
    """
    Selects a workload of the SUE by a label of its instances

    On Kubernetes a workload is a deployment and its instances are pods. In Docker Compose it would be a service and
    its containers, with the project as namespace and a container label such as com.docker.compose.service.
    """

    namespace: str
    label_selector: str
    """The label key, for example app.kubernetes.io/name"""
    label: str
    """The value of the label, for example recommendation"""

    def __str__(self) -> str:
        return f"{self.label_selector}={self.label} in namespace {self.namespace}"


@dataclass(frozen=True)
class WorkloadInstance:
    """One running copy of a workload, a pod on Kubernetes"""

    name: str
    namespace: str
    state: str
    """The state as the orchestrator reports it, for example the phase of a pod"""
    running: bool


@dataclass(frozen=True)
class ContainerResources:
    """
    The compute resources of a container, by resource name such as cpu or memory

    Values are quantities in the Kubernetes format, like 500m CPU or 256Mi memory. A resource without an entry has no
    request or limit.
    """

    requests: Dict[str, str] = field(default_factory=dict)
    """What the container is guaranteed, and what the scheduler reserves for it"""
    limits: Dict[str, str] = field(default_factory=dict)
    """What the container may use at most. Above its memory limit it is killed, above its CPU limit throttled"""


@dataclass(frozen=True)
class AutoscalerSettings:
    """
    A load-based autoscaler of a workload, a HorizontalPodAutoscaler on Kubernetes

    It keeps the replicas between min_replicas and max_replicas, and between them adds or removes replicas so that the
    mean CPU use of the instances stays near cpu_utilization percent of their CPU request.
    """

    min_replicas: int
    max_replicas: int
    cpu_utilization: Optional[int]
    """The target mean CPU use in percent of the request. None if the autoscaler scales by something else"""
    scale_down_stabilization: Optional[float] = None
    """Seconds the autoscaler looks back before it removes replicas, None for the orchestrator's default"""


@dataclass(frozen=True)
class ContainerLog:
    """What one container of one copy of a workload wrote to its log, as the orchestrator keeps it"""

    instance: str
    """The copy, a pod on Kubernetes"""
    namespace: str
    container: str
    previous: bool
    """Whether this is the log of the container's previous run, before it restarted"""
    text: str
    """The lines, each starting with the time the orchestrator received it"""
