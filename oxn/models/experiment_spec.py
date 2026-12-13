"""
Purpose: Defines the typed model of an experiment specification.
Functionality: Mirrors the structure of the experiment YAML files and validates them while parsing, so the rest of oxn
    works on attributes instead of nested dicts.
Connection: Built by validation.py and handed by the Engine to the orchestrators, load generators, runner and observer.
"""

import json
from typing import Annotated, Any, Callable, Dict, List, Literal, Optional, Protocol, Union

import pydantic
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PrivateAttr,
    SerializeAsAny,
    ValidationInfo,
    field_validator,
    model_validator,
)

from oxn.common.utils import merge_patch, time_string_to_seconds
from oxn.models.carbon import CarbonSchedule
from oxn.models.treatment_params import (  # noqa: F401, SPEC_DIR_CONTEXT_KEY is part of this module's interface
    SPEC_DIR_CONTEXT_KEY,
    TimeString,
    TreatmentParams,
    UncheckedParams,
    resolve_spec_path,
)
from slof.evaluation.config import EvaluationConfig, cost_response_name
from slof.openslo import OpenSloError, SloSet, load_documents, sli_response_name

DEFAULT_TIMEOUT = "15m"
"""Default time to wait for a single deployment step"""


def _flatten_entry(key_field: str) -> Callable[[Any], Any]:
    """Build a validator that turns a `- key: {...}` list entry of the spec into `{key_field: key, ...}`"""

    def flatten(entry: Any) -> Any:
        if not isinstance(entry, dict):
            return entry
        if len(entry) != 1:
            raise ValueError(f"Expected a single key, got {list(entry)}")
        key, description = next(iter(entry.items()))
        if not isinstance(description, dict) or key_field in description:
            raise ValueError(f"Expected a mapping without the key {key_field} below {key}")
        return {key_field: key, **description}

    return flatten


class SpecModel(BaseModel):
    """Base class of all spec sections. Unknown keys are errors, so typos don't get silently ignored."""

    # the docstrings of fields become their descriptions in the JSON schema
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class ServiceReference(SpecModel):
    """A kubernetes service"""

    name: str
    namespace: str


class PrometheusService(ServiceReference):
    """A Prometheus instance responses can read from"""

    target: str
    """The value of the target field of the metric responses that read from this instance"""


class Services(SpecModel):
    """The observability backends oxn reads responses from"""

    jaeger: ServiceReference
    prometheus: List[PrometheusService]
    grafana: Optional[ServiceReference] = None
    """The Grafana that --dashboard publishes the live dashboards to, with its dashboard and datasource sidecars"""


class MetricResponseDescription(SpecModel):
    """A response variable read from Prometheus"""

    name: str
    type: Literal["metric"]
    target: str
    metric_name: str
    step: int
    left_window: str
    right_window: str
    labels: Dict[str, str] = Field(default_factory=dict)


class TraceResponseDescription(SpecModel):
    """A response variable read from Jaeger"""

    name: str
    type: Literal["trace"]
    service_name: str
    left_window: str
    right_window: str
    limit: int = 100


ResponseDescription = Annotated[
    Union[MetricResponseDescription, TraceResponseDescription],
    Field(discriminator="type"),
    BeforeValidator(_flatten_entry("name")),
]


class TreatmentCatalog(Protocol):
    """
    What the spec needs to know about treatments to validate them, see oxn.treatments.registry.TreatmentRegistry

    Passed as the validation context key TREATMENTS_CONTEXT_KEY. Without it, actions are not checked and params stay
    UncheckedParams.
    """

    @property
    def actions(self) -> List[str]: ...

    def params_model(self, action: str) -> type[TreatmentParams]: ...

    def follows_carbon(self, action: str) -> bool: ...

    def check_bands(self, action: str, bands: List[TreatmentParams]) -> None: ...


TREATMENTS_CONTEXT_KEY = "treatments"
"""Key of the TreatmentCatalog in the validation context of ExperimentSpec.model_validate"""


def _treatment_catalog(info: ValidationInfo) -> Optional[TreatmentCatalog]:
    return (info.context or {}).get(TREATMENTS_CONTEXT_KEY)


def _describe_errors(error: pydantic.ValidationError) -> str:
    """Flatten the errors of a nested model, which pydantic only reports as one value error of the outer model"""
    return "; ".join(
        f"{'.'.join(str(part) for part in detail['loc']) or 'params'}: {detail['msg'].removeprefix('Value error, ')}"
        for detail in error.errors()
    )


TreatmentStage = Literal["setup", "load"]
"""When a treatment is applied, see TreatmentDescription.stage"""


class TreatmentDescription(SpecModel):
    """
    A treatment

    The action selects the treatment class, whose params model validates the params while the spec is parsed. stage,
    wait and duration say when the runner applies and cleans it:

        treatments:
          - delay_treatment:
              action: delay
              wait: 2m
              duration: 10m
              params: {namespace: system-under-evaluation, label_selector: app.kubernetes.io/name,
                       label: recommendation, interface: eth0, delay_time: 45ms}
    """

    name: str
    action: str
    stage: TreatmentStage = "load"
    """setup: applied in the order of the spec after the deploy and before the load, and kept until the load ends.
    load: applied in the order of the spec while the load runs, each one after the previous one is done"""
    wait: Optional[TimeString] = None
    """Load stage only. How long to wait before the treatment, after the previous load treatment is done"""
    duration: Optional[TimeString] = None
    """Load stage only. How long the treatment stays in place before it is cleaned and the next one starts. Without
    it, the next one starts right away and the treatment stays until the load ends"""
    params: SerializeAsAny[TreatmentParams] = Field(default_factory=dict, validate_default=True)
    """The params as the model of the treatment class, UncheckedParams if treatments are not checked"""
    bands: Optional[List[SerializeAsAny[TreatmentParams]]] = None
    """One entry per band of experiment.carbon, in its order: a patch of params for that band, {} for params as they
    are. Mappings merge, null removes a key, lists replace. The treatment then follows the carbon curve: it is applied
    when the replay starts, gets the params of each band as the band changes, and is cleaned when the replay ends.
    Only treatments that can change their params while in place take bands. Read back, each entry is the params of
    its band"""

    @model_validator(mode="before")
    @classmethod
    def _bands_patch_the_params(cls, data: Any) -> Any:
        """Turn every band's patch into the whole params of that band, before they are validated"""
        if not isinstance(data, dict) or not isinstance(data.get("bands"), list):
            return data
        base = data.get("params", {})
        if not isinstance(base, dict):
            return data
        return {
            **data,
            "bands": [merge_patch(base, patch) if isinstance(patch, dict) else patch for patch in data["bands"]],
        }

    def params_in_band(self, band: int) -> TreatmentParams:
        """The params the treatment runs with in a band, its params if it has no bands"""
        return self.bands[band] if self.bands is not None else self.params

    @property
    def wait_seconds(self) -> float:
        return time_string_to_seconds(self.wait) if self.wait is not None else 0.0

    @property
    def duration_seconds(self) -> Optional[float]:
        return time_string_to_seconds(self.duration) if self.duration is not None else None

    @model_validator(mode="after")
    def _timing_only_under_load(self) -> "TreatmentDescription":
        if self.stage == "setup" and (self.wait is not None or self.duration is not None):
            raise ValueError(
                "wait and duration only apply to the load stage, a setup treatment stays until the load ends"
            )
        return self

    @model_validator(mode="after")
    def _bands_only_under_load(self) -> "TreatmentDescription":
        if self.bands is None:
            return self
        if self.stage != "load" or self.wait is not None or self.duration is not None:
            raise ValueError(
                "a treatment with bands needs stage: load and no wait or duration, the replay of experiment.carbon "
                "decides when it starts and ends"
            )
        return self

    @field_validator("action")
    @classmethod
    def _known_action(cls, action: str, info: ValidationInfo) -> str:
        catalog = _treatment_catalog(info)
        if catalog is not None and action not in catalog.actions:
            raise ValueError(f"Unknown action {action}, expected one of {', '.join(sorted(catalog.actions))}")
        return action

    @field_validator("params", mode="before")
    @classmethod
    def _params_of_action(cls, params: Any, info: ValidationInfo) -> Any:
        if isinstance(params, TreatmentParams):
            return params
        catalog = _treatment_catalog(info)
        action = info.data.get("action")
        # without a valid action, the action field already reports the error
        model = catalog.params_model(action) if catalog is not None and action is not None else UncheckedParams
        if model is not UncheckedParams and isinstance(params, dict) and "duration" in params:
            if "duration" not in model.model_fields:
                raise ValueError("duration moved from params to the treatment, next to action")
        try:
            # the context gives params the folder of the spec, for paths relative to it
            return model.model_validate(params, context=info.context)
        except pydantic.ValidationError as e:
            raise ValueError(_describe_errors(e))

    @field_validator("bands", mode="before")
    @classmethod
    def _bands_of_action(cls, bands: Any, info: ValidationInfo) -> Any:
        if bands is None:
            return None
        if not isinstance(bands, list) or not bands:
            raise ValueError("Expected a list with one entry per band of experiment.carbon")
        catalog = _treatment_catalog(info)
        action = info.data.get("action")
        if catalog is None or action is None:
            return [UncheckedParams.model_validate(band) if isinstance(band, dict) else band for band in bands]
        if not catalog.follows_carbon(action):
            raise ValueError(f"{action} cannot follow the carbon curve, it cannot change its params while in place")
        model = catalog.params_model(action)
        result = []
        for i, band in enumerate(bands):
            if isinstance(band, TreatmentParams):
                result.append(band)
                continue
            try:
                result.append(model.model_validate(band, context=info.context))
            except pydantic.ValidationError as e:
                raise ValueError(f"band {i}: {_describe_errors(e)}")
        catalog.check_bands(action, result)
        return result


class HelmRelease(SpecModel):
    """A helm chart installed as one deployment step"""

    kind: Literal["helm"] = "helm"
    release: str
    chart: str
    namespace: str
    repo: Optional[str] = None
    version: Optional[str] = None
    values: List[str] = Field(default_factory=list)
    set: Dict[str, Any] = Field(default_factory=dict)
    """Individual value overrides, applied after all values files"""
    timeout: str = DEFAULT_TIMEOUT

    @field_validator("values")
    @classmethod
    def _values_next_to_the_spec(cls, values: List[str], info: ValidationInfo) -> List[str]:
        return [resolve_spec_path(path, info) for path in values]

    def install_command(self) -> List[str]:
        command = ["helm", "upgrade", "--install", self.release, self.chart]
        if self.repo:
            command += ["--repo", self.repo]
        if self.version:
            command += ["--version", self.version]
        command += ["--namespace", self.namespace, "--create-namespace"]
        for path in self.values:
            command += ["--values", path]
        for key, value in self.set.items():
            command += ["--set-json", f"{key}={json.dumps(value)}"]
        command += ["--wait", "--timeout", self.timeout]
        return command

    def status_command(self) -> List[str]:
        return ["helm", "status", self.release, "--namespace", self.namespace]

    def uninstall_command(self) -> List[str]:
        return ["helm", "uninstall", self.release, "--namespace", self.namespace, "--wait", "--timeout", self.timeout]

    def __str__(self):
        return f"helm release {self.namespace}/{self.release}"


class Manifests(SpecModel):
    """Plain kubernetes manifests applied with kubectl as one deployment step"""

    kind: Literal["manifests"] = "manifests"
    paths: List[str]
    namespace: Optional[str] = None
    wait_for: List[str] = Field(default_factory=list)
    """Resources like deployment/elasticsearch whose rollout must finish before the next step starts"""
    timeout: str = DEFAULT_TIMEOUT

    @field_validator("paths")
    @classmethod
    def _paths_next_to_the_spec(cls, paths: List[str], info: ValidationInfo) -> List[str]:
        return [resolve_spec_path(path, info) for path in paths]

    def _namespace_args(self) -> List[str]:
        return ["--namespace", self.namespace] if self.namespace else []

    def apply_commands(self) -> List[List[str]]:
        return [["kubectl", "apply", *self._namespace_args(), "-f", path] for path in self.paths]

    def wait_commands(self) -> List[List[str]]:
        return [
            ["kubectl", "rollout", "status", *self._namespace_args(), resource, f"--timeout={self.timeout}"]
            for resource in self.wait_for
        ]

    def delete_commands(self) -> List[List[str]]:
        return [
            ["kubectl", "delete", *self._namespace_args(), "-f", path, "--ignore-not-found", "--wait"]
            for path in reversed(self.paths)
        ]

    def __str__(self):
        return f"manifests {', '.join(self.paths)}"


def _has_pinned_tag(name: str) -> bool:
    """True if an image reference ends in a tag other than latest, or a digest"""
    last = name.rsplit("/", 1)[-1]
    if "@" in last:
        return True
    return ":" in last and last.rsplit(":", 1)[1] not in ("", "latest")


class ImageBuild(SpecModel):
    """
    A container image built with docker buildx and made available to the cluster, as one deployment step

    The step only builds and delivers the image. A treatment such as deployment_image, or the values of a Helm step,
    makes pods use it.
    """

    kind: Literal["image"] = "image"
    name: str
    """The image reference the pods use, with a tag other than latest, like ghcr.io/me/recommendation-rust:0.1.0"""
    context: str
    """The folder to build"""
    dockerfile: Optional[str] = None
    """The Dockerfile, by default the Dockerfile in context"""
    build_args: Dict[str, str] = Field(default_factory=dict)
    delivery: Literal["push", "import"] = "push"
    """push: push the image to the registry in name, the nodes pull it from there. import: import it into the
    containerd of every node through a short-lived privileged pod, without a registry"""
    platforms: List[str] = Field(default_factory=list)
    """For push, the platforms to build, like linux/amd64. By default, and always for import, the ones of the nodes"""

    @field_validator("context", "dockerfile")
    @classmethod
    def _paths_next_to_the_spec(cls, path: Optional[str], info: ValidationInfo) -> Optional[str]:
        return None if path is None else resolve_spec_path(path, info)

    @field_validator("name")
    @classmethod
    def _pinned(cls, name: str) -> str:
        # Kubernetes pulls latest images on every start, which fails for imported images and is not reproducible
        if not _has_pinned_tag(name):
            raise ValueError(f"Expected an image with a tag other than latest, like {name.split(':')[0]}:0.1.0")
        return name

    @field_validator("platforms")
    @classmethod
    def _platforms_only_for_push(cls, platforms: List[str], info: ValidationInfo) -> List[str]:
        if platforms and info.data.get("delivery") == "import":
            raise ValueError("An imported image is built for the platform of each node, leave out platforms")
        return platforms

    def build_command(self, platforms: List[str], output: str) -> List[str]:
        command = ["docker", "buildx", "build", "--platform", ",".join(platforms), "--tag", self.name]
        if self.dockerfile:
            command += ["--file", self.dockerfile]
        for key, value in self.build_args.items():
            command += ["--build-arg", f"{key}={value}"]
        return command + ["--output", output, self.context]

    def push_command(self, platforms: List[str]) -> List[str]:
        """Build for the platforms and push to the registry in name"""
        return self.build_command(platforms, "type=registry")

    def archive_command(self, platform: str, path: str) -> List[str]:
        """Build for one platform into an image archive at path, which ctr images import reads"""
        return self.build_command([platform], f"type=docker,dest={path}")

    def __str__(self):
        return f"image {self.name}"


DeploymentStep = Annotated[
    Union[HelmRelease, Manifests, ImageBuild],
    Field(discriminator="kind"),
    BeforeValidator(_flatten_entry("kind")),
]


class Namespace(SpecModel):
    """A namespace owned by the experiment, deleted on teardown"""

    name: str
    labels: Dict[str, str] = Field(default_factory=dict)


class DeploymentDescription(SpecModel):
    """
    The deployment section: Helm releases, plain manifests and images that make up the SUE and its observability stack

    The section looks like this (see experiments/ for complete examples):

        deployment:
          namespaces:
            - name: system-under-evaluation
              labels: {istio-injection: enabled}
          steps:
            - helm:
                release: astronomy-shop
                chart: opentelemetry-demo
                repo: https://open-telemetry.github.io/opentelemetry-helm-charts
                version: 0.42.6
                namespace: system-under-evaluation
                values: [../deployments/values/values_opentelemetry_demo.yaml]
                set: {components.recommendation.resources.limits.cpu: 500m}
            - manifests:
                paths: [../k8s/elasticsearch/]
                namespace: system-under-evaluation
                wait_for: [deployment/elasticsearch]
            - image:
                name: slof.local/recommendation-rust:0.1.0
                context: images/recommendation-rust
                delivery: import

    Relative paths are resolved against the folder of the spec file, like the other paths in an experiment spec.
    """

    namespaces: List[Namespace] = Field(default_factory=list)
    steps: List[DeploymentStep]
    """The ordered deployment steps"""


class Sue(SpecModel):
    """The system under experiment as seen by the orchestrators"""

    exclude: List[str] = Field(default_factory=list)
    include: List[str] = Field(default_factory=list)
    required: List[ServiceReference] = Field(default_factory=list)
    """Kubernetes services that have to exist before the SUE counts as ready"""


class LocustFile(SpecModel):
    path: str

    @field_validator("path")
    @classmethod
    def _path_next_to_the_spec(cls, path: str, info: ValidationInfo) -> str:
        return resolve_spec_path(path, info)


class LoadgenTarget(ServiceReference):
    """The kubernetes service that receives the generated load"""

    port: int


class Loadgen(SpecModel):
    """The load generation section"""

    run_time: str
    max_users: int = 100
    spawn_rate: int = 10
    locust_files: List[LocustFile] = Field(default_factory=list)
    """The locust files that make up the load. All of them run, so their user classes need distinct names"""
    data_files: List[str] = Field(default_factory=list)
    """Files the locust files read, such as people.json. They are shipped next to the locust files"""
    target: LoadgenTarget
    """The service the load goes to. Locust runs in the cluster, in namespace"""
    namespace: str = "oxn-loadgen"
    """Where the in-cluster locust runs. Outside the SUE's namespace, so its CPU and energy do not count as the SUE's"""
    image: Optional[str] = None
    """The image of the in-cluster master and workers, with a tag other than latest, by default the locustio/locust
    version oxn pins. It runs locust as its entrypoint, like locustio/locust, and has the packages the locust files
    import, such as locust-plugins and Playwright with a browser"""

    @field_validator("data_files")
    @classmethod
    def _data_files_next_to_the_spec(cls, paths: List[str], info: ValidationInfo) -> List[str]:
        return [resolve_spec_path(path, info) for path in paths]

    @field_validator("image")
    @classmethod
    def _pinned_image(cls, image: Optional[str]) -> Optional[str]:
        # Kubernetes pulls latest images on every start, which fails for imported images and is not reproducible
        if image is not None and not _has_pinned_tag(image):
            raise ValueError(f"Expected an image with a tag other than latest, like {image.split(':')[0]}:0.1.0")
        return image


class ContainerLogs(SpecModel):
    """
    The pods whose container logs oxn stores with every run, read before the SUE is torn down, also when the run
    failed. Pods that are gone by then are not covered
    """

    namespace: str
    label_selector: str
    """The label key, for example app.kubernetes.io/name"""
    label: str
    """The value of the label, for example opentelemetry-collector. Any pod with it counts, of any kind of workload"""
    container: Optional[str] = None
    """The container to read, every container of the pod if empty"""
    tail_lines: Optional[int] = Field(default=10000, gt=0)
    """The last lines of each log to keep, null for all that Kubernetes keeps. Each line starts with its time"""


class Slos(SpecModel):
    """
    The OpenSLO files of the experiment. oxn records every query of their SLIs as a metric response named
    sli:<sli>:<role>, with role value, good, bad, total or raw, at the step and windows given here
    """

    files: List[str] = Field(min_length=1)
    """OpenSLO v1 files with SLO, SLI, DataSource and Service documents"""
    step: int = Field(default=30, gt=0)
    """Seconds between the samples of the SLI responses"""
    left_window: TimeString = "60s"
    """How long before the load the SLI responses start. Counters need a sample before the evaluation window"""
    right_window: TimeString = "0s"
    """How long after the load the SLI responses end"""

    @field_validator("files")
    @classmethod
    def _files_next_to_the_spec(cls, paths: List[str], info: ValidationInfo) -> List[str]:
        return [resolve_spec_path(path, info) for path in paths]


def _resolve_target(target: Optional[str], services: Optional[Services], where: str) -> str:
    """The Prometheus target a derived response reads from: the one given, or the spec's only Prometheus"""
    targets = [prometheus.target for prometheus in services.prometheus] if services is not None else []
    if target is None:
        if len(targets) != 1:
            raise ValueError(f"{where}: name the Prometheus with target")
        return targets[0]
    if targets and target not in targets:
        raise ValueError(f"{where}: target {target} is none of the Prometheus targets {', '.join(targets)}")
    return target


def _add_derived(responses: List[Any], derived: List[MetricResponseDescription], section: str) -> List[Any]:
    """responses with the derived ones appended. A response of the spec with a derived name is an error"""
    existing = {response.name: response for response in responses}
    for response in derived:
        if response.name in existing and existing[response.name] != response:
            raise ValueError(f"{section}: the response {response.name} is reserved for the query of that name")
    return list(responses) + [response for response in derived if response.name not in existing]


def _sli_responses(
    slos: SloSet, section: Slos, services: Optional[Services], responses: List[Any]
) -> List[MetricResponseDescription]:
    """The metric responses oxn records for the SLIs, and a check of the responses that SLIs name instead"""
    metrics = {response.name for response in responses if response.type == "metric"}
    derived = []
    for name, indicator in slos.indicators().items():
        for role, source in indicator.spec.sources():
            where = f"slos: SLI {name}, {role}"
            if source.response is not None:
                if source.response not in metrics:
                    raise ValueError(f"{where}: response {source.response} is no metric response of the spec")
                continue
            target = _resolve_target(slos.target_of(source), services, where)
            derived.append(
                MetricResponseDescription(
                    name=sli_response_name(name, role),
                    type="metric",
                    target=target,
                    metric_name=str(source.query),
                    step=section.step,
                    left_window=section.left_window,
                    right_window=section.right_window,
                )
            )
    return derived


class Experiment(SpecModel):
    """The experiment section, which is the only top level key of a spec"""

    version: str
    orchestrator: Literal["kubernetes"]
    services: Optional[Services] = None
    responses: List[ResponseDescription] = Field(default_factory=list)
    """What to record. oxn adds a response for every query of an SLI in slos and of a cost in evaluation"""
    treatments: List[Annotated[TreatmentDescription, BeforeValidator(_flatten_entry("name"))]] = Field(
        default_factory=list
    )
    deployment: Optional[DeploymentDescription] = None
    """Deployment of the SUE, None if the spec expects an already running SUE"""
    sue: Sue
    loadgen: Loadgen
    slos: Optional[Slos] = None
    """The SLOs of the experiment, stored with it for slof evaluate"""
    evaluation: Optional[EvaluationConfig] = None
    """How slof evaluate weighs the runs: the window and the costs the SLOs are traded against"""
    carbon: Optional[CarbonSchedule] = None
    """The carbon intensity curve every run replays, and its bands. Treatments with bands follow it, and the
    evaluation weighs energy with it"""
    logs: List[ContainerLogs] = Field(default_factory=list)
    """Container logs to store with every run, for finding out later what went wrong in it"""

    _slo_texts: Dict[str, str] = PrivateAttr(default_factory=dict)

    @property
    def slo_texts(self) -> Dict[str, str]:
        """The text of every OpenSLO file of slos, by path, as stored with the experiment"""
        return self._slo_texts

    @model_validator(mode="after")
    def _derive_sli_responses(self) -> "Experiment":
        """Load the OpenSLO files and add a metric response for every query of their SLIs"""
        if self.slos is None:
            return self
        try:
            slos = load_documents(self.slos.files)
        except OpenSloError as error:
            raise ValueError(f"slos: {error}")
        self._slo_texts = dict(slos.texts)
        self.responses = _add_derived(
            self.responses, _sli_responses(slos, self.slos, self.services, self.responses), "slos"
        )
        return self

    @model_validator(mode="after")
    def _derive_cost_responses(self) -> "Experiment":
        """Add a metric response for every query of a cost, and check the responses that costs name"""
        evaluation = self.evaluation
        if evaluation is None:
            return self
        derived = [
            MetricResponseDescription(
                name=cost_response_name(cost.name),
                type="metric",
                target=_resolve_target(cost.target, self.services, f"evaluation: cost {cost.name}"),
                metric_name=str(cost.query),
                step=evaluation.step,
                left_window=evaluation.left_window,
                right_window=evaluation.right_window,
            )
            for cost in evaluation.recorded_costs()
        ]
        self.responses = _add_derived(self.responses, derived, "evaluation")
        metrics = {response.name for response in self.responses if response.type == "metric"}
        for cost in evaluation.costs:
            if cost.response is not None and cost.response not in metrics:
                raise ValueError(f"evaluation: cost {cost.name} names {cost.response}, which is no metric response")
        return self

    @model_validator(mode="after")
    def _bands_match_the_carbon_section(self) -> "Experiment":
        for treatment in self.treatments:
            if treatment.bands is None:
                continue
            if self.carbon is None:
                raise ValueError(f"treatment {treatment.name} has bands, which need experiment.carbon")
            if len(treatment.bands) != self.carbon.band_count:
                raise ValueError(
                    f"treatment {treatment.name} has {len(treatment.bands)} bands, experiment.carbon has "
                    f"{self.carbon.band_count}"
                )
        return self

    @model_validator(mode="after")
    def _something_to_record(self) -> "Experiment":
        if not self.responses:
            raise ValueError("a spec needs responses, slos or costs with a query, or it records nothing")
        return self


class ExperimentSpec(SpecModel):
    """A complete experiment specification"""

    experiment: Experiment
