"""
Scale the services of an application and change their resources, by bands of the carbon curve of the spec, to
emulate carbon-aware autoscaling reproducibly

The params describe one state of the application: the replicas and resources of every target, or in mode hpa the
bounds of a load-based autoscaler per target. With bands in the spec, the treatment follows experiment.carbon: the
runner applies the params of the band in place, and those of the next band when it changes. The treatment itself
knows no curve. So the same spec scales at the same times in every run, and differences between runs come from the
SUE, not from the scaler. A band applies to every target at once, as an autoscaler of the whole application would.

In mode replicas, the params set replicas, requests and limits. In mode hpa, every target gets a load-based autoscaler
that scales by CPU utilization, and the params set the most replicas it may run, as the carbon-aware KEDA operator
does with the maxReplicaCount of a ScaledObject. The replicas between the bounds follow the load, so they differ
between runs. Params that pin the autoscaler, with max_replicas equal to min_replicas, can also set limits, which
resize the running pods in place. That lets a band go below the resources of the deployment as it was, not only above.
"""

import dataclasses
import logging
from typing import Any, Callable, Dict, List, Optional, Tuple, cast

import pandas as pd

from oxn.common.errors import OxnException
from oxn.common.utils import utc_timestamp
from oxn.models.treatment import Treatment
from oxn.models.treatment_params import TreatmentParams
from oxn.models.workload import ContainerResources, WorkloadSelector
from oxn.treatments.workload.carbon_autoscale_params import CarbonAutoscaleParams
from oxn.treatments.workload.deployment_resources import requests_above_limits

logger = logging.getLogger(__name__)


@dataclasses.dataclass
class TargetState:
    """What a target ran with before the treatment"""

    replicas_before: int
    resources_before: ContainerResources


@dataclasses.dataclass
class Application:
    """One application of params: at injection or at a band change"""

    started: float
    """Unix time the change started"""
    params: CarbonAutoscaleParams
    ready: Dict[str, float]
    """When each target it changed was in place, as Unix times, by label"""


class CarbonAutoscaleTreatment(Treatment[CarbonAutoscaleParams]):
    """
    Scale deployments and change their resources to the params, and to those of every band of the carbon curve

    inject reads the replicas and resources of every target and applies the params. A change of params, at a band
    change, changes all targets first and then waits for them, so it takes as long as the slowest one. Resources change
    in place, in the running pods, which are not replaced. In mode hpa, a change sets the bounds of the autoscaler of
    every target and does not wait. On clean, the targets get the replicas and resources from before the injection
    back, and lose their autoscalers.
    """

    action = "carbon_autoscale"
    Params = CarbonAutoscaleParams
    follows_carbon = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.states: Optional[Dict[str, TargetState]] = None
        """The state of every target by label, None until inject read all of them"""
        self.applications: List[Application] = []
        """Every application of params, in order"""

    @classmethod
    def check_bands(cls, bands: List[TreatmentParams]) -> None:
        """Every band scales the same targets in the same mode, so a band change only changes their settings"""
        params = [cast(CarbonAutoscaleParams, band) for band in bands]
        first = params[0]
        for i, band in enumerate(params[1:], start=1):
            if band.mode != first.mode:
                raise ValueError(f"band {i} is in mode {band.mode}, band 0 in mode {first.mode}")
            if [band.workload(label) for label in band.targets] != [first.workload(label) for label in first.targets]:
                raise ValueError(f"band {i} has other targets than band 0, a band can only change their settings")

    def preconditions(self) -> bool:
        """
        Check that every target and its container can be read

        In mode hpa, also check that no target has an autoscaler yet and that its container has a CPU request or limit,
        which the autoscaler measures its utilization against. Kubernetes sets the request of a pod to its limit if
        the pod has only a limit.
        """
        super().preconditions()
        for label, target in self.params.targets.items():
            workload = self.params.workload(label)
            try:
                self.orchestrator.get_replicas(workload)
                resources = self.orchestrator.get_resources(workload, target.container)
                if self.params.mode == "hpa":
                    if self.orchestrator.get_autoscaler(workload) is not None:
                        self.messages.append(
                            f"The workload with {workload} already has an autoscaler, which would fight the one of "
                            f"{self.name} over its replicas"
                        )
                    if "cpu" not in resources.requests and "cpu" not in resources.limits:
                        self.messages.append(
                            f"The workload with {workload} has no CPU request or limit, which its autoscaler needs to "
                            "measure the CPU utilization against"
                        )
            except OxnException as e:
                self.messages.append(str(e.message))
        return not self.messages

    def inject(self) -> None:
        """Read the replicas and resources of every target, which clean brings back, and apply the params"""
        super().inject()
        states: Dict[str, TargetState] = {}
        for label, target in self.params.targets.items():
            workload = self.params.workload(label)
            try:
                states[label] = TargetState(
                    replicas_before=self.orchestrator.get_replicas(workload),
                    resources_before=self.orchestrator.get_resources(workload, target.container),
                )
            except OxnException as e:
                self.messages.append(str(e.message))
        if len(states) < len(self.params.targets):
            # without the state to come back to for every target, the treatment changes nothing
            self.messages.append(f"{self.name} changes nothing, it could not read every target")
            return
        self.states = states
        logger.info(f"{self.name} read the replicas and resources of {len(states)} targets")
        self._apply(self.params)

    def apply_params(self, params: CarbonAutoscaleParams) -> None:
        self._apply(params)

    def _apply(self, params: CarbonAutoscaleParams) -> None:
        if self.states is None:
            return
        logger.info(f"{self.name}: {params.describe()}")
        started = utc_timestamp()
        if params.mode == "hpa":
            ready = self._set_autoscalers(params)
            ready.update(self._resize(params))
        else:
            ready = self._set(params, {label: self._wanted(params, label) for label in params.targets})
        self.applications.append(Application(started, params, ready))

    def _set_autoscalers(self, params: CarbonAutoscaleParams) -> Dict[str, float]:
        """
        Give every target its autoscaler, and return when each one was set

        Does not wait for the replicas: the autoscaler decides when to change them. Lowering max_replicas below the
        replicas a target runs makes the autoscaler remove the extra ones at its next decision.
        """
        ready: Dict[str, float] = {}
        for label in params.targets:
            try:
                self.orchestrator.set_autoscaler(params.workload(label), params.autoscaler(label))
                ready[label] = utc_timestamp()
            except OxnException as e:
                self.messages.append(str(e.message))
        return ready

    def _resize(self, params: CarbonAutoscaleParams) -> Dict[str, float]:
        """
        Mode hpa: resize the running pods of every target to its resources, and return when each one was in place

        Params that pin the autoscaler set limits. The others give the pods their resources from before back, which
        are those of the template, so the pods the autoscaler starts match the ones it already runs.
        """
        assert self.states is not None
        changes = []
        for label in params.targets:
            resources = params.target_settings(label).resources(self.states[label].resources_before)
            if self._fits(params, label, resources):
                changes.append((label, resources))
        ready: Dict[str, float] = {}
        self._wave(params, changes, self._resize_pods(params), self.orchestrator.wait_for_resize, ready)
        return ready

    def _fits(self, params: CarbonAutoscaleParams, label: str, resources: ContainerResources) -> bool:
        """Whether no request is above its limit, which a request of the chart under a limit of a band can cause"""
        problems = requests_above_limits(resources)
        if problems:
            self.messages.append(
                f"Resources of workload with {params.workload(label)} not changed, a request must not be higher than "
                f"its limit: {', '.join(problems)}"
            )
        return not problems

    def _resize_pods(self, params: CarbonAutoscaleParams) -> Callable[[WorkloadSelector, str, Any], bool]:
        def resize_pods(workload: WorkloadSelector, label: str, resources: ContainerResources) -> bool:
            # pods that already run with the resources are left alone, so a band that keeps them waits for nothing
            return self.orchestrator.resize_instances(workload, resources, params.targets[label].container) > 0

        return resize_pods

    def _wanted(self, params: CarbonAutoscaleParams, label: str) -> Tuple[int, ContainerResources]:
        """The replicas and resources of a target with params"""
        assert self.states is not None
        state = self.states[label]
        settings = params.target_settings(label)
        replicas = settings.replicas if settings.replicas is not None else state.replicas_before
        return replicas, settings.resources(state.resources_before)

    def clean(self) -> None:
        """
        Set the replicas and resources from before the injection on every target

        In mode hpa, remove the autoscalers first, then scale every target back to its replicas from before.
        """
        super().clean()
        if self.states is None:
            return
        if self.params.mode == "hpa":
            for label in self.params.targets:
                try:
                    self.orchestrator.remove_autoscaler(self.params.workload(label))
                except OxnException as e:
                    self.messages.append(str(e.message))
        self._set(
            self.params,
            {label: (state.replicas_before, state.resources_before) for label, state in self.states.items()},
        )

    def _set(
        self, params: CarbonAutoscaleParams, wanted: Dict[str, Tuple[int, ContainerResources]]
    ) -> Dict[str, float]:
        """
        Give every target its replicas and resources, in three waves that each change all targets and then wait

        Targets that scale down do so first, then the ones that scale up. Last, the running pods of every target are
        resized in place, which also covers the pods the scaling up started with the resources of the template. The
        template keeps its resources, so no pod is replaced, and pods that run with the resources already are left
        alone. Returns when each target that changed was in place.
        """
        down, up, resize = [], [], []
        for label, (replicas, resources) in wanted.items():
            workload = params.workload(label)
            try:
                current = self.orchestrator.get_replicas(workload)
            except OxnException as e:
                self.messages.append(str(e.message))
                continue
            if self._fits(params, label, resources):
                resize.append((label, resources))
            if replicas < current:
                down.append((label, replicas))
            elif replicas > current:
                up.append((label, replicas))
        ready: Dict[str, float] = {}

        def scale(workload: WorkloadSelector, label: str, replicas: int) -> bool:
            self.orchestrator.scale(workload, replicas)
            return True

        self._wave(params, down, scale, self.orchestrator.wait_for_rollout, ready)
        self._wave(params, up, scale, self.orchestrator.wait_for_rollout, ready)
        self._wave(params, resize, self._resize_pods(params), self.orchestrator.wait_for_resize, ready)
        return ready

    def _wave(
        self,
        params: CarbonAutoscaleParams,
        changes: List[Tuple[str, Any]],
        change: Callable[[WorkloadSelector, str, Any], bool],
        wait: Callable[[WorkloadSelector, str], None],
        ready: Dict[str, float],
    ) -> None:
        """Apply a change to every target of a wave, then wait for each target the change did something to"""
        changed = []
        for label, value in changes:
            workload = params.workload(label)
            try:
                if change(workload, label, value):
                    changed.append((label, workload))
            except OxnException as e:
                self.messages.append(str(e.message))
        for label, workload in changed:
            try:
                wait(workload, f"the change of {self.name}")
                ready[label] = utc_timestamp()
            except OxnException as e:
                self.messages.append(str(e.message))

    def records(self) -> Optional[pd.DataFrame]:
        """
        One row per application of params and target: when it started, what the target runs with, and when the
        target was in place. The band and intensity of the run are in its carbon records

        In mode hpa, replicas is None, as the autoscaler sets them, and min_replicas and max_replicas are its bounds.
        ready_at is when the autoscaler got its new bounds, not when the replicas followed them.
        """
        if self.states is None or not self.applications:
            return None
        rows = []
        for application in self.applications:
            params = application.params
            hpa = params.mode == "hpa"
            for label, state in self.states.items():
                settings = params.target_settings(label)
                resources = settings.resources(state.resources_before)
                rows.append(
                    {
                        "timestamp": application.started,
                        "target": label,
                        "replicas": None
                        if hpa
                        else settings.replicas
                        if settings.replicas is not None
                        else state.replicas_before,
                        "min_replicas": params.min_replicas(label) if hpa else None,
                        "max_replicas": settings.max_replicas if hpa else None,
                        "cpu_request": resources.requests.get("cpu", ""),
                        "cpu_limit": resources.limits.get("cpu", ""),
                        "memory_request": resources.requests.get("memory", ""),
                        "memory_limit": resources.limits.get("memory", ""),
                        "ready_at": application.ready.get(label, float("nan")),
                    }
                )
        records = pd.DataFrame(rows)
        return records.set_index(pd.to_datetime(records.timestamp, unit="s", utc=True))
