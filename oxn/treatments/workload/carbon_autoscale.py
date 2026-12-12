"""
Scale the services of an application along a fixed carbon intensity curve, to emulate carbon-aware autoscaling
reproducibly

The treatment is open loop: it decides from the curve, the policy and the time since its injection alone, never from
what the SUE does. So the same spec scales at the same times in every run, and differences between runs come from the
SUE, not from the scaler. A band of the policy applies to every target at once, as an autoscaler of the whole
application would, and a target can override what a band sets for it.

In mode replicas, the bands set replicas, requests and limits. In mode hpa, every target gets a load-based autoscaler
that scales by CPU utilization, and the bands only set the most replicas it may run, as the carbon-aware KEDA operator
does with the maxReplicaCount of a ScaledObject. The bands still change at the planned times, but the replicas between
the bounds follow the load, so they differ between runs.
"""

import bisect
import csv
import dataclasses
import datetime
import logging
import math
from typing import Annotated, Any, Callable, Dict, List, Literal, Optional, Tuple

import pandas as pd
from pydantic import BeforeValidator, Field, PrivateAttr, ValidationInfo, field_validator, model_validator

from oxn.common.errors import OxnException
from oxn.common.utils import scale_time_string, time_string_to_seconds, utc_timestamp, validate_time_string
from oxn.models.experiment_spec import resolve_spec_path
from oxn.models.treatment import Treatment, TreatmentStep
from oxn.models.treatment_params import TimeString, TreatmentParams
from oxn.models.workload import AutoscalerSettings, ContainerResources, WorkloadSelector
from oxn.treatments.workload.deployment_resources import ResourceQuantities, requests_above_limits

logger = logging.getLogger(__name__)


def _datetime_to_string(value: Any) -> Any:
    """YAML reads an unquoted date and time as a datetime"""
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    return value


TraceTime = Annotated[
    str,
    BeforeValidator(_datetime_to_string),
    Field(examples=["6h", "2024-06-12T00:00:00Z"]),
]
"""A time of a carbon intensity trace: an offset like 6h, or a date and time in ISO 8601"""


def parse_trace_time(value: str) -> Tuple[str, float]:
    """
    The kind of a trace time and its seconds

    An offset like 90m gives ("offset", 5400.0), a date and time gives ("datetime", its Unix time). A date and time
    without time zone, as Electricity Maps exports them, is read as UTC.
    """
    text = value.strip()
    if validate_time_string(text):
        return "offset", time_string_to_seconds(text)
    try:
        moment = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{value!r} is neither an offset like 90m nor a date and time like 2024-06-12T00:00:00Z")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return "datetime", moment.timestamp()


def read_trace(path: str, time_column: Optional[str], value_column: Optional[str]) -> List[Tuple[str, float]]:
    """The (time, gCO2/kWh) rows of a CSV file with a header row"""
    try:
        with open(path, newline="", encoding="utf-8-sig") as file:
            reader = csv.DictReader(file)
            columns = list(reader.fieldnames or [])
            if len(columns) < 2:
                raise ValueError(f"{path} needs a header row and at least two columns")
            time_column = time_column or columns[0]
            value_column = value_column or columns[1]
            for column in (time_column, value_column):
                if column not in columns:
                    raise ValueError(f"{path} has no column {column!r}, its columns are {', '.join(columns)}")
            rows = []
            for line, row in enumerate(reader, start=2):
                text = (row[value_column] or "").strip()
                try:
                    value = float(text)
                except ValueError:
                    raise ValueError(f"{path} line {line}: {value_column} is {text!r}, not a number")
                rows.append(((row[time_column] or "").strip(), value))
    except OSError as e:
        raise ValueError(f"Cannot read {path}: {e.strerror}")
    return rows


class CarbonIntensityCurve(TreatmentParams):
    """The carbon intensity of the grid over time, inline or from a CSV file, and the window of it to replay"""

    points: Optional[List[Tuple[TraceTime, float]]] = Field(default=None, min_length=2)
    """[time, gCO2/kWh] pairs, ordered by time, with times as offsets like 6h or as dates and times"""
    file: Optional[str] = Field(default=None, min_length=1)
    """A CSV file with a header row and one row per time, relative to the spec, for example an Electricity Maps
    export"""
    time_column: Optional[str] = Field(default=None, min_length=1)
    """The column of the file with the times, by default the first one"""
    value_column: Optional[str] = Field(default=None, min_length=1)
    """The column of the file with the intensities in gCO2/kWh, by default the second one"""
    start: Optional[TraceTime] = None
    """Where the replayed window starts, as an offset or a date and time like the times. By default the first time"""
    length: Optional[TimeString] = None
    """How much of the trace the window covers, in trace time. By default until the last time"""
    interpolation: Literal["step", "linear"] = "step"
    """step: each value holds until the next time, as for hourly averages. linear: values in between are
    interpolated"""

    _times: List[float] = PrivateAttr(default_factory=list)
    _values: List[float] = PrivateAttr(default_factory=list)
    _length: float = PrivateAttr(default=0.0)

    @field_validator("file")
    @classmethod
    def _relative_to_the_spec(cls, path: Optional[str], info: ValidationInfo) -> Optional[str]:
        return None if path is None else resolve_spec_path(path, info)

    @model_validator(mode="after")
    def _read_the_window(self) -> "CarbonIntensityCurve":
        """Read the trace once, while the spec is parsed, so a bad file stops the run before the deploy"""
        if (self.points is None) == (self.file is None):
            raise ValueError("Set either points or file")
        if self.file is None and (self.time_column is not None or self.value_column is not None):
            raise ValueError("time_column and value_column only apply to a file")
        if self.points is not None:
            rows = [(time, value) for time, value in self.points]
        else:
            rows = read_trace(self.file or "", self.time_column, self.value_column)
        if len(rows) < 2:
            raise ValueError("The trace needs at least two times")
        parsed = [parse_trace_time(time) for time, _ in rows]
        kinds = {kind for kind, _ in parsed}
        if len(kinds) > 1:
            raise ValueError("Use either offsets or dates and times for the trace, not both")
        times = [seconds for _, seconds in parsed]
        values = [value for _, value in rows]
        for i in range(1, len(times)):
            if times[i] <= times[i - 1]:
                raise ValueError(f"The times of the trace have to increase, {rows[i][0]} comes after {rows[i - 1][0]}")
        if any(value < 0 for value in values):
            raise ValueError("Carbon intensities cannot be negative")

        start = times[0]
        if self.start is not None:
            kind, start = parse_trace_time(self.start)
            if kind not in kinds:
                raise ValueError(f"start {self.start} has to be of the same kind as the times of the trace")
            if not times[0] <= start <= times[-1]:
                raise ValueError(f"start {self.start} is outside of the trace")
        end = times[-1] if self.length is None else start + time_string_to_seconds(self.length)
        if end <= start:
            raise ValueError("The window is empty, it has to end after its start")
        if self.interpolation == "linear" and end > times[-1]:
            raise ValueError("The window ends after the last time of the trace, which linear cannot interpolate")

        self._times = [time - start for time in times]
        self._values = values
        self._length = end - start
        return self

    @property
    def length_seconds(self) -> float:
        """How much of the trace the window covers, in seconds"""
        return self._length

    def intensity_at(self, seconds: float) -> float:
        """The carbon intensity in gCO2/kWh, seconds into the window"""
        i = bisect.bisect_right(self._times, seconds) - 1
        if i < 0:
            # the window starts at or after the first time, so only rounding gets here
            return self._values[0]
        if self.interpolation == "step" or i == len(self._times) - 1:
            return self._values[i]
        share = (seconds - self._times[i]) / (self._times[i + 1] - self._times[i])
        return self._values[i] + share * (self._values[i + 1] - self._values[i])


class BandSettings(TreatmentParams):
    """
    What a target runs with in a band: its replicas, and the requests and limits of its container, or in mode hpa the
    most replicas its autoscaler may set
    """

    replicas: Optional[int] = Field(default=None, ge=0)
    """The replicas, by default the ones before the treatment"""
    max_replicas: Optional[int] = Field(default=None, ge=1)
    """Mode hpa only: the most replicas the autoscaler of the target may set"""
    requests: Optional[ResourceQuantities] = None
    """The requests. Resources left out keep their request from before the treatment"""
    limits: Optional[ResourceQuantities] = None
    """The limits. Resources left out keep their limit from before the treatment"""

    @model_validator(mode="after")
    def _requests_fit_limits(self) -> "BandSettings":
        problems = requests_above_limits(self.resources(ContainerResources()))
        if problems:
            raise ValueError(f"A request must not be higher than its limit: {', '.join(problems)}")
        return self

    @property
    def sets_resources(self) -> bool:
        return self.requests is not None or self.limits is not None

    @property
    def sets_anything(self) -> bool:
        return self.replicas is not None or self.max_replicas is not None or self.sets_resources

    def resources(self, before: ContainerResources) -> ContainerResources:
        """The resources with these settings: the ones before, with these requests and limits on top"""
        return ContainerResources(
            requests={**before.requests, **(self.requests.as_dict() if self.requests else {})},
            limits={**before.limits, **(self.limits.as_dict() if self.limits else {})},
        )

    def merged(self, override: "BandSettings") -> "BandSettings":
        """These settings with what an override sets on top, not checked, see CarbonAutoscaleParams"""

        def combine(mine: Optional[ResourceQuantities], theirs: Optional[ResourceQuantities]):
            values = {**(mine.as_dict() if mine else {}), **(theirs.as_dict() if theirs else {})}
            return ResourceQuantities.model_validate(values) if values else None

        return BandSettings.model_construct(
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


class ScalingBand(BandSettings):
    """A band of carbon intensities and what every target runs with while the intensity is in it"""

    below: Optional[float] = None
    """The band holds intensities below this, in gCO2/kWh. The last band has none and holds all others"""


class ScalingTarget(TreatmentParams):
    """A deployment the treatment scales"""

    label: str = Field(min_length=1)
    """The value of the label, for example recommendation"""
    namespace: Optional[str] = Field(default=None, min_length=1)
    """By default the namespace of the treatment"""
    label_selector: Optional[str] = Field(default=None, min_length=1)
    """By default the label_selector of the treatment"""
    container: Optional[str] = Field(default=None, min_length=1)
    """The container whose resources change, or in mode hpa whose CPU request the autoscaler scales by, by default the
    first container of the pod template"""
    min_replicas: Optional[int] = Field(default=None, ge=1)
    """Mode hpa only: the fewest replicas the autoscaler of this target may set, by default hpa.min_replicas"""
    overrides: Optional[List[BandSettings]] = None
    """One entry per band of the policy, in its order, with what this target runs with instead. {} keeps the band"""


class HpaSettings(TreatmentParams):
    """
    The load-based autoscaler every target gets in mode hpa, a HorizontalPodAutoscaler on Kubernetes

    The bands of the policy set its max_replicas, as the carbon-aware KEDA operator sets the maxReplicaCount of a
    ScaledObject. Between min_replicas and the cap of the band, it scales by CPU utilization.
    """

    cpu_utilization: int = Field(ge=1)
    """The target mean CPU use of a target's pods, in percent of their CPU request. Above 100 is allowed, as a pod may
    use more than its request up to its limit"""
    min_replicas: int = Field(default=1, ge=1)
    """The fewest replicas of every target, unless the target sets its own"""
    scale_down_stabilization: TimeString = "5m"
    """How far back the autoscaler looks before it removes replicas, real time. 5m is the default of Kubernetes"""


Mode = Literal["replicas", "hpa"]
"""replicas: the bands set replicas, requests and limits, open loop. hpa: the bands set the max_replicas of a
load-based autoscaler"""


@dataclasses.dataclass(frozen=True)
class Evaluation:
    """One evaluation of the policy"""

    offset: float
    """Real seconds after the injection"""
    trace_time: float
    """Seconds into the window of the trace"""
    intensity: float
    """gCO2/kWh at trace_time"""
    wanted: int
    """The index of the band the policy picks for the intensity"""
    band: int
    """The index of the band in place after the evaluation, wanted unless min_hold keeps the band before"""
    change: bool
    """True if the band in place changes here, so the treatment applies it"""


class CarbonAutoscaleParams(TreatmentParams):
    """Params of carbon_autoscale"""

    namespace: str
    """The namespace of the targets"""
    label_selector: str
    """The label key that selects the targets, for example app.kubernetes.io/name"""
    targets: List[ScalingTarget] = Field(min_length=1)
    """The deployments to scale, each by the value of the label"""
    intensity: CarbonIntensityCurve
    """The carbon intensity curve and the window of it to replay"""
    replay_over: TimeString
    """The real time the window is replayed over. A window of 24h replayed over 24m runs 60 times faster"""
    evaluate_every: TimeString
    """The real time between two evaluations of the policy, the first one right at the injection"""
    min_hold: Optional[TimeString] = None
    """The real time a band stays in place at least before the next change, by default none"""
    policy: List[ScalingBand] = Field(min_length=1)
    """The bands, ordered by below. The first band whose below is above the intensity applies to every target"""
    mode: Mode = "replicas"
    """replicas: the bands set replicas, requests and limits, open loop. hpa: every target gets a load-based autoscaler
    by hpa, and the bands set its max_replicas"""
    hpa: Optional[HpaSettings] = None
    """The autoscaler of every target, mode hpa only"""

    @model_validator(mode="after")
    def _check_the_schedule(self) -> "CarbonAutoscaleParams":
        replay = time_string_to_seconds(self.replay_over)
        every = time_string_to_seconds(self.evaluate_every)
        if replay <= 0 or every <= 0:
            raise ValueError("replay_over and evaluate_every have to be longer than 0s")
        if every > replay:
            raise ValueError("evaluate_every has to be at most replay_over")
        *bands, last = self.policy
        if last.below is not None:
            raise ValueError("The last band of the policy has no below, it holds all other intensities")
        bounds = [band.below for band in bands if band.below is not None]
        if len(bounds) < len(bands):
            raise ValueError("Every band of the policy but the last needs below")
        if any(lower >= upper for lower, upper in zip(bounds, bounds[1:])):
            raise ValueError("The below values of the policy have to increase")
        return self

    @model_validator(mode="after")
    def _check_the_targets(self) -> "CarbonAutoscaleParams":
        workloads = [self.workload(target) for target in self.targets]
        for i, workload in enumerate(workloads):
            if workload in workloads[:i]:
                raise ValueError(f"Target {self.targets[i].label} is listed twice")
        for target in self.targets:
            if target.overrides is not None and len(target.overrides) != len(self.policy):
                raise ValueError(
                    f"Target {target.label} has {len(target.overrides)} overrides, give one per band of the policy "
                    f"({len(self.policy)}), {{}} for a band it keeps"
                )
        sets_anything = False
        for t, target in enumerate(self.targets):
            for b in range(len(self.policy)):
                settings = self.settings(t, b)
                sets_anything = sets_anything or settings.sets_anything
                problems = requests_above_limits(settings.resources(ContainerResources()))
                if problems:
                    raise ValueError(
                        f"Target {target.label} in band {b}: a request must not be higher than its limit: "
                        f"{', '.join(problems)}"
                    )
        if not sets_anything:
            raise ValueError("The policy has to set replicas, max_replicas, requests or limits")
        return self

    @model_validator(mode="after")
    def _check_the_mode(self) -> "CarbonAutoscaleParams":
        if self.mode == "replicas":
            if self.hpa is not None:
                raise ValueError("hpa only applies to mode hpa")
            for t, target in enumerate(self.targets):
                if target.min_replicas is not None:
                    raise ValueError(f"Target {target.label}: min_replicas only applies to mode hpa")
                for b in range(len(self.policy)):
                    if self.settings(t, b).max_replicas is not None:
                        raise ValueError(f"Target {target.label} in band {b}: max_replicas only applies to mode hpa")
            return self
        if self.hpa is None:
            raise ValueError("Mode hpa needs hpa, with at least cpu_utilization")
        for t, target in enumerate(self.targets):
            for b in range(len(self.policy)):
                settings = self.settings(t, b)
                if settings.replicas is not None or settings.sets_resources:
                    # the autoscaler owns the replicas, and changing resources would roll the pods it scales
                    raise ValueError(
                        f"Target {target.label} in band {b}: mode hpa only sets max_replicas, not replicas, requests "
                        "or limits"
                    )
                if settings.max_replicas is None:
                    raise ValueError(f"Target {target.label} in band {b}: mode hpa needs max_replicas")
                if settings.max_replicas < self.min_replicas(t):
                    raise ValueError(
                        f"Target {target.label} in band {b}: max_replicas {settings.max_replicas} is below "
                        f"min_replicas {self.min_replicas(t)}"
                    )
        return self

    def sped_up(self, factor: float) -> "CarbonAutoscaleParams":
        """The same window of the trace, replayed and evaluated factor times faster"""
        update: Dict[str, Any] = {
            "replay_over": scale_time_string(self.replay_over, factor),
            "evaluate_every": scale_time_string(self.evaluate_every, factor),
            "min_hold": None if self.min_hold is None else scale_time_string(self.min_hold, factor),
        }
        if self.hpa is not None:
            stabilization = scale_time_string(self.hpa.scale_down_stabilization, factor)
            update["hpa"] = self.hpa.model_copy(update={"scale_down_stabilization": stabilization})
        return self.model_copy(update=update)

    def min_replicas(self, target: int) -> int:
        """The fewest replicas the autoscaler of a target, by its index, may set in mode hpa"""
        own = self.targets[target].min_replicas
        if own is not None:
            return own
        return self.hpa.min_replicas if self.hpa is not None else 1

    def autoscaler(self, target: int, band: int) -> AutoscalerSettings:
        """The autoscaler of a target, by its index, in a band, mode hpa only"""
        if self.hpa is None:
            raise OxnException(message="carbon_autoscale has no hpa settings, it is not in mode hpa")
        return AutoscalerSettings(
            min_replicas=self.min_replicas(target),
            max_replicas=self.settings(target, band).max_replicas or self.min_replicas(target),
            cpu_utilization=self.hpa.cpu_utilization,
            scale_down_stabilization=time_string_to_seconds(self.hpa.scale_down_stabilization),
        )

    def workload(self, target: ScalingTarget) -> WorkloadSelector:
        """The deployment of a target, as the orchestrator takes it"""
        return WorkloadSelector(
            namespace=target.namespace or self.namespace,
            label_selector=target.label_selector or self.label_selector,
            label=target.label,
        )

    def settings(self, target: int, band: int) -> BandSettings:
        """What a target, by its index, runs with in a band: the band, with the override of the target on top"""
        overrides = self.targets[target].overrides
        if overrides is None:
            return self.policy[band]
        return self.policy[band].merged(overrides[band])

    def band_for(self, intensity: float) -> int:
        """The index of the band that holds an intensity"""
        for i, band in enumerate(self.policy):
            if band.below is None or intensity < band.below:
                return i
        return len(self.policy) - 1

    def evaluations(self) -> List[Evaluation]:
        """Every evaluation of the policy during the replay. They only depend on the params"""
        replay = time_string_to_seconds(self.replay_over)
        every = time_string_to_seconds(self.evaluate_every)
        hold = time_string_to_seconds(self.min_hold) if self.min_hold is not None else 0.0
        speed = self.intensity.length_seconds / replay
        result: List[Evaluation] = []
        band = -1
        """The band in place, none before the first evaluation"""
        changed_at = 0.0
        for i in range(math.ceil(replay / every)):
            offset = i * every
            trace_time = offset * speed
            intensity = self.intensity.intensity_at(trace_time)
            wanted = self.band_for(intensity)
            change = band < 0 or (wanted != band and offset - changed_at >= hold)
            if change:
                band, changed_at = wanted, offset
            result.append(Evaluation(offset, trace_time, intensity, wanted, band, change))
        return result


def _clock(seconds: float) -> str:
    """Seconds into the window as hours and minutes, like 06:30"""
    hours, minutes = divmod(int(seconds // 60), 60)
    return f"{hours:02d}:{minutes:02d}"


@dataclasses.dataclass
class TargetState:
    """What a target ran with before the treatment"""

    replicas_before: int
    resources_before: Optional[ContainerResources]
    """None if no band sets resources for the target"""


class CarbonAutoscaleTreatment(Treatment[CarbonAutoscaleParams]):
    """
    Scale deployments and change their resources along a carbon intensity curve, by the bands of a policy

    The steps come from the params alone: the curve is replayed over replay_over, the policy is evaluated every
    evaluate_every, and a band change is applied to every target as a step. A step changes all targets first and then
    waits for them, so it takes as long as the slowest one. Resources change in place, in the running pods, which are
    not replaced. In mode hpa, a step sets the bounds of the
    autoscaler of every target and does not wait. On clean, the targets get the replicas and resources from before the
    injection back, and lose their autoscalers.
    """

    action = "carbon_autoscale"
    Params = CarbonAutoscaleParams

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.evaluations = self.params.evaluations()
        """Every evaluation of the policy, planned when the treatment is built"""
        self.states: Optional[List[TargetState]] = None
        """The state of every target, in the order of the targets, None until inject read all of them"""
        self.applied: Dict[float, Tuple[float, Dict[int, float]]] = {}
        """For the step at an offset: when it started, and when each target it changed was in place, as Unix times"""

    def _sets_resources(self, target: int) -> bool:
        return any(self.params.settings(target, band).sets_resources for band in range(len(self.params.policy)))

    def preconditions(self) -> bool:
        """
        Check that every target, and its container if it gets resources, can be read

        In mode hpa, also check that no target has an autoscaler yet and that its container has a CPU request or limit,
        which the autoscaler measures its utilization against. Kubernetes sets the request of a pod to its limit if
        the pod has only a limit.
        """
        super().preconditions()
        for t, target in enumerate(self.params.targets):
            workload = self.params.workload(target)
            try:
                self.orchestrator.get_replicas(workload)
                if self._sets_resources(t):
                    self.orchestrator.get_resources(workload, target.container)
                if self.params.mode == "hpa":
                    if self.orchestrator.get_autoscaler(workload) is not None:
                        self.messages.append(
                            f"The workload with {workload} already has an autoscaler, which would fight the one of "
                            f"{self.name} over its replicas"
                        )
                    resources = self.orchestrator.get_resources(workload, target.container)
                    if "cpu" not in resources.requests and "cpu" not in resources.limits:
                        self.messages.append(
                            f"The workload with {workload} has no CPU request or limit, which its autoscaler needs to "
                            "measure the CPU utilization against"
                        )
            except OxnException as e:
                self.messages.append(str(e.message))
        return not self.messages

    def steps(self) -> List[TreatmentStep]:
        return [
            TreatmentStep(
                offset=evaluation.offset,
                target=evaluation.band,
                description=f"{evaluation.intensity:.0f} gCO2/kWh at {_clock(evaluation.trace_time)} of the trace, "
                f"band {evaluation.band}: {self._describe(evaluation.band)}",
            )
            for evaluation in self.evaluations
            if evaluation.change
        ]

    def _describe(self, band: int) -> str:
        targets = self.params.targets
        text = f"{self.params.policy[band].describe()} for {len(targets)} targets"
        different = [
            f"{target.label} {self.params.settings(t, band).describe()}"
            for t, target in enumerate(targets)
            if self.params.settings(t, band) != self.params.policy[band]
        ]
        return text + (f", except {'; '.join(different)}" if different else "")

    def inject(self) -> None:
        """Read the replicas and resources of every target before the treatment, the steps change them"""
        super().inject()
        states = []
        for t, target in enumerate(self.params.targets):
            workload = self.params.workload(target)
            try:
                replicas = self.orchestrator.get_replicas(workload)
                resources = (
                    self.orchestrator.get_resources(workload, target.container) if self._sets_resources(t) else None
                )
            except OxnException as e:
                self.messages.append(str(e.message))
                continue
            states.append(TargetState(replicas, resources))
        if len(states) < len(self.params.targets):
            # without the state to come back to for every target, the treatment changes nothing
            self.messages.append(f"{self.name} changes nothing, it could not read every target")
            return
        self.states = states
        logger.info(f"{self.name} read the replicas and resources of {len(states)} targets")

    def apply_step(self, step: TreatmentStep) -> None:
        if self.states is None:
            return
        started = utc_timestamp()
        if self.params.mode == "hpa":
            ready = self._set_autoscalers(step.target)
        else:
            ready = self._set(self.states, [self._wanted(t, state, step.target) for t, state in enumerate(self.states)])
        self.applied[step.offset] = (started, ready)

    def _set_autoscalers(self, band: int) -> Dict[int, float]:
        """
        Give every target the autoscaler of a band, and return when each one was set

        Does not wait for the replicas: the autoscaler decides when to change them. Lowering max_replicas below the
        replicas a target runs makes the autoscaler remove the extra ones at its next decision.
        """
        ready: Dict[int, float] = {}
        for t, target in enumerate(self.params.targets):
            try:
                self.orchestrator.set_autoscaler(self.params.workload(target), self.params.autoscaler(t, band))
                ready[t] = utc_timestamp()
            except OxnException as e:
                self.messages.append(str(e.message))
        return ready

    def _wanted(self, t: int, state: TargetState, band: int) -> Tuple[int, Optional[ContainerResources]]:
        """The replicas and resources of a target in a band"""
        settings = self.params.settings(t, band)
        replicas = settings.replicas if settings.replicas is not None else state.replicas_before
        resources = settings.resources(state.resources_before) if state.resources_before is not None else None
        return replicas, resources

    def clean(self) -> None:
        """
        Set the replicas and resources from before the injection on every target

        In mode hpa, remove the autoscalers first, then scale every target back to its replicas from before.
        """
        super().clean()
        if self.states is None:
            return
        if self.params.mode == "hpa":
            for target in self.params.targets:
                try:
                    self.orchestrator.remove_autoscaler(self.params.workload(target))
                except OxnException as e:
                    self.messages.append(str(e.message))
        self._set(self.states, [(state.replicas_before, state.resources_before) for state in self.states])

    def _set(
        self, states: List[TargetState], wanted: List[Tuple[int, Optional[ContainerResources]]]
    ) -> Dict[int, float]:
        """
        Give every target its replicas and resources, in three waves that each change all targets and then wait

        Targets that scale down do so first, then the ones that scale up. Last, the running pods of every target that
        gets resources are resized in place, which also covers the pods the scaling up started with the resources of
        the template. The template keeps its resources, so no pod is replaced. Returns when each target that changed
        was in place.
        """
        down, up, resize = [], [], []
        for t, (replicas, resources) in enumerate(wanted):
            workload = self.params.workload(self.params.targets[t])
            try:
                current = self.orchestrator.get_replicas(workload)
            except OxnException as e:
                self.messages.append(str(e.message))
                continue
            if resources is not None:
                problems = requests_above_limits(resources)
                if problems:
                    # a limit of the chart, which the spec check could not see
                    self.messages.append(
                        f"Resources of workload with {workload} not changed, a request must not be higher than its "
                        f"limit: {', '.join(problems)}"
                    )
                else:
                    resize.append((t, resources))
            if replicas < current:
                down.append((t, replicas))
            elif replicas > current:
                up.append((t, replicas))
        ready: Dict[int, float] = {}

        def scale(workload: WorkloadSelector, t: int, replicas: int) -> bool:
            self.orchestrator.scale(workload, replicas)
            return True

        def resize_pods(workload: WorkloadSelector, t: int, resources: ContainerResources) -> bool:
            # pods that already run with the resources are left alone, so a band that keeps them waits for nothing
            return self.orchestrator.resize_instances(workload, resources, self.params.targets[t].container) > 0

        self._wave(down, scale, self.orchestrator.wait_for_rollout, ready)
        self._wave(up, scale, self.orchestrator.wait_for_rollout, ready)
        self._wave(resize, resize_pods, self.orchestrator.wait_for_resize, ready)
        return ready

    def _wave(
        self,
        changes: List[Tuple[int, Any]],
        change: Callable[[WorkloadSelector, int, Any], bool],
        wait: Callable[[WorkloadSelector, str], None],
        ready: Dict[int, float],
    ) -> None:
        """Apply a change to every target of a wave, then wait for each target the change did something to"""
        changed = []
        for t, value in changes:
            workload = self.params.workload(self.params.targets[t])
            try:
                if change(workload, t, value):
                    changed.append((t, workload))
            except OxnException as e:
                self.messages.append(str(e.message))
        for t, workload in changed:
            try:
                wait(workload, f"the carbon-aware change of {self.name}")
                ready[t] = utc_timestamp()
            except OxnException as e:
                self.messages.append(str(e.message))

    def records(self) -> Optional[pd.DataFrame]:
        """
        One row per evaluation of the policy and target, with the band and what the target runs with in it, and when
        a change started and when the target was in place

        In mode hpa, replicas is None, as the autoscaler sets them, and min_replicas and max_replicas are its bounds.
        ready_at is when the autoscaler got its new bounds, not when the replicas followed them.
        """
        hpa = self.params.mode == "hpa"
        if self.start is None or self.states is None:
            return None
        rows = []
        for evaluation in self.evaluations:
            timestamp = self.start + evaluation.offset
            if self.end is not None and timestamp > self.end:
                break
            applied_at, ready = self.applied.get(evaluation.offset, (math.nan, {}))
            for t, (target, state) in enumerate(zip(self.params.targets, self.states)):
                settings = self.params.settings(t, evaluation.band)
                resources = settings.resources(state.resources_before) if state.resources_before is not None else None
                rows.append(
                    {
                        "timestamp": timestamp,
                        "target": target.label,
                        "trace_time": evaluation.trace_time,
                        "intensity": evaluation.intensity,
                        "wanted_band": evaluation.wanted,
                        "band": evaluation.band,
                        "change": evaluation.change,
                        "replicas": None
                        if hpa
                        else settings.replicas
                        if settings.replicas is not None
                        else state.replicas_before,
                        "min_replicas": self.params.min_replicas(t) if hpa else None,
                        "max_replicas": settings.max_replicas if hpa else None,
                        "cpu_request": resources.requests.get("cpu", "") if resources else "",
                        "cpu_limit": resources.limits.get("cpu", "") if resources else "",
                        "memory_request": resources.requests.get("memory", "") if resources else "",
                        "memory_limit": resources.limits.get("memory", "") if resources else "",
                        "applied_at": applied_at,
                        "ready_at": ready.get(t, math.nan),
                    }
                )
        records = pd.DataFrame(rows)
        return records.set_index(pd.to_datetime(records.timestamp, unit="s", utc=True))
