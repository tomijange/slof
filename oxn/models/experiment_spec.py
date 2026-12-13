"""
Purpose: Defines the typed model of an experiment specification.
Functionality: Mirrors the structure of the experiment YAML files and validates them while parsing, so the rest of oxn
    works on attributes instead of nested dicts. The deployment section is in deployment_spec.py, a treatment in
    treatment_spec.py.
Connection: Built by validation.py and handed by the Engine to the orchestrators, load generators, runner and observer.
"""

from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from pydantic import (
    BeforeValidator,
    Field,
    PrivateAttr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from oxn.models.carbon import CarbonSchedule
from oxn.models.deployment_spec import DeploymentDescription, has_pinned_tag
from oxn.models.spec_model import SpecModel, flatten_entry
from oxn.models.treatment_params import (  # noqa: F401, SPEC_DIR_CONTEXT_KEY is part of this module's interface
    SPEC_DIR_CONTEXT_KEY,
    TimeString,
    TreatmentParams,
    UncheckedParams,
    resolve_spec_path,
)
from oxn.models.treatment_spec import TreatmentDescription
from slof.evaluation.config import EvaluationConfig, cost_response_name
from slof.openslo import OpenSloError, SloSet, load_documents, sli_response_name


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
    BeforeValidator(flatten_entry("name")),
]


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
        if image is not None and not has_pinned_tag(image):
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
    treatments: List[Annotated[TreatmentDescription, BeforeValidator(flatten_entry("name"))]] = Field(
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
