"""
OpenSLO v1 documents: SLO, SLI, DataSource and Service, as pydantic models

SLOF reads the SLOs of an experiment from OpenSLO files (https://openslo.com/schema/v1/). The models enforce the rules
of v1, so a wrong document fails when the spec is parsed, before anything is deployed. Field names in Python are
snake_case, in YAML camelCase as OpenSLO writes them.

SLOF reads indicators from Prometheus. A metricSource has type Prometheus and a spec with:

- query: the PromQL query oxn records during every run, or
- response: the name of a response of the experiment spec that already records it, an SLOF extension. It lets
  evaluation map SLOs to responses of runs that were recorded without SLOs.
- target: the Prometheus of the spec to query, sue or oxn, an SLOF extension. Without it, a DataSource named by
  metricSourceRef can give it as connectionDetails.target, and otherwise the spec's only Prometheus is used.

Not supported: composite SLOs, alert policies and the other kinds. They are rejected with a message.

This module does not import oxn.
"""

import os
import re
from typing import Annotated, Any, Dict, Iterable, List, Literal, Optional, Tuple, Union, cast

import pydantic
import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
from pydantic.alias_generators import to_camel

API_VERSION = "openslo/v1"

Name = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$", min_length=1, max_length=63)]
"""An RFC 1123 name, as OpenSLO requires for metadata.name and references"""

Duration = Annotated[str, StringConstraints(pattern=r"^\d+[mhdwMQY]$")]
"""An OpenSLO duration shorthand like 5m, 30d or 1Q"""

DURATION_SECONDS = {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400, "M": 30 * 86400, "Q": 90 * 86400, "Y": 365 * 86400}
"""Seconds per unit of a duration shorthand. A month counts 30 days, a quarter 90 and a year 365"""

Operator = Literal["gt", "lt", "gte", "lte"]
BudgetingMethod = Literal["Occurrences", "Timeslices", "RatioTimeslices"]
SliRole = Literal["value", "good", "bad", "total", "raw"]
"""The queries of an SLI: value of a thresholdMetric, good, bad, total and raw of a ratioMetric"""


def duration_seconds(duration: str) -> float:
    """The seconds of a duration shorthand"""
    match = re.fullmatch(r"(\d+)([mhdwMQY])", duration)
    if match is None:
        raise ValueError(f"Not an OpenSLO duration: {duration}")
    return int(match.group(1)) * DURATION_SECONDS[match.group(2)]


class OpenSloError(ValueError):
    """An OpenSLO document that is invalid or that SLOF does not support"""


class OpenSloModel(BaseModel):
    """Base of the OpenSLO models: camelCase in YAML, unknown fields are errors"""

    model_config = ConfigDict(
        extra="forbid", alias_generator=to_camel, populate_by_name=True, use_attribute_docstrings=True
    )


class Metadata(OpenSloModel):
    name: Name
    display_name: Optional[Annotated[str, StringConstraints(max_length=63)]] = None
    labels: Optional[Dict[str, Union[str, List[str]]]] = None
    annotations: Optional[Dict[str, str]] = None


class MetricSource(OpenSloModel):
    metric_source_ref: Optional[Name] = None
    """The name of a DataSource, which gives the type"""
    type: Optional[str] = None
    spec: Dict[str, Any] = Field(min_length=1)
    """For Prometheus: query or response, and optionally target, see the module docstring"""

    @model_validator(mode="after")
    def _prometheus(self) -> "MetricSource":
        if self.type is None and self.metric_source_ref is None:
            raise ValueError("metricSource needs a type or a metricSourceRef")
        if self.type is not None and self.type.lower() != "prometheus":
            raise ValueError(f"metricSource type {self.type} is not supported, SLOF reads Prometheus")
        has_query, has_response = "query" in self.spec, "response" in self.spec
        if has_query == has_response:
            raise ValueError("metricSource spec needs exactly one of query and response")
        unknown = set(self.spec) - {"query", "response", "target"}
        if unknown:
            raise ValueError(f"metricSource spec has unknown keys {sorted(unknown)}, expected query, response, target")
        for key in ("query", "response", "target"):
            if key in self.spec and not isinstance(self.spec[key], str):
                raise ValueError(f"metricSource spec.{key} must be a string")
        return self

    @property
    def query(self) -> Optional[str]:
        return self.spec.get("query")

    @property
    def response(self) -> Optional[str]:
        return self.spec.get("response")


class MetricSpec(OpenSloModel):
    metric_source: MetricSource


class RatioMetric(OpenSloModel):
    counter: Optional[bool] = None
    """True if good, bad and total only grow. Has no effect with raw"""
    good: Optional[MetricSpec] = None
    bad: Optional[MetricSpec] = None
    total: Optional[MetricSpec] = None
    raw_type: Optional[Literal["success", "failure"]] = None
    raw: Optional[MetricSpec] = None

    @model_validator(mode="after")
    def _rules(self) -> "RatioMetric":
        if (self.total is None) == (self.raw is None):
            raise ValueError("ratioMetric needs exactly one of total and raw")
        if self.total is not None and (self.good is None) == (self.bad is None):
            raise ValueError("ratioMetric with total needs exactly one of good and bad")
        if self.raw is not None:
            if self.good is not None or self.bad is not None:
                raise ValueError("ratioMetric with raw takes neither good nor bad")
            if self.raw_type is None:
                raise ValueError("ratioMetric with raw needs rawType: success or failure")
        return self


class SliSpec(OpenSloModel):
    description: Optional[Annotated[str, StringConstraints(max_length=1050)]] = None
    threshold_metric: Optional[MetricSpec] = None
    ratio_metric: Optional[RatioMetric] = None

    @model_validator(mode="after")
    def _one_metric(self) -> "SliSpec":
        if (self.threshold_metric is None) == (self.ratio_metric is None):
            raise ValueError("an SLI needs exactly one of thresholdMetric and ratioMetric")
        return self

    def sources(self) -> List[Tuple[SliRole, MetricSource]]:
        """The queries of the indicator with their role"""
        if self.threshold_metric is not None:
            return [("value", self.threshold_metric.metric_source)]
        ratio = self.ratio_metric
        assert ratio is not None
        roles: List[Tuple[SliRole, Optional[MetricSpec]]] = [
            ("good", ratio.good),
            ("bad", ratio.bad),
            ("total", ratio.total),
            ("raw", ratio.raw),
        ]
        return [(role, metric.metric_source) for role, metric in roles if metric is not None]


class InlineSli(OpenSloModel):
    """An SLI inside an SLO, without apiVersion and kind"""

    metadata: Metadata
    spec: SliSpec


class Sli(InlineSli):
    api_version: Literal["openslo/v1"]
    kind: Literal["SLI"]


class Calendar(OpenSloModel):
    start_time: str
    time_zone: str


class TimeWindow(OpenSloModel):
    duration: Duration
    is_rolling: Optional[bool] = None
    calendar: Optional[Calendar] = None

    @model_validator(mode="after")
    def _calendar(self) -> "TimeWindow":
        if self.is_rolling is False and self.calendar is None:
            raise ValueError("a calendar-aligned timeWindow (isRolling: false) needs a calendar")
        if self.is_rolling is True and self.calendar is not None:
            raise ValueError("a rolling timeWindow takes no calendar")
        return self


class Objective(OpenSloModel):
    display_name: Optional[str] = None
    op: Optional[Operator] = None
    value: Optional[float] = None
    target: Optional[Annotated[float, Field(ge=0, lt=1)]] = None
    target_percent: Optional[Annotated[float, Field(ge=0, lt=100)]] = None
    time_slice_target: Optional[Annotated[float, Field(gt=0, le=1)]] = None
    time_slice_window: Optional[Duration] = None
    indicator: Optional[Any] = None
    indicator_ref: Optional[str] = None
    composite_weight: Optional[float] = None

    @model_validator(mode="after")
    def _rules(self) -> "Objective":
        if self.indicator is not None or self.indicator_ref is not None or self.composite_weight is not None:
            raise ValueError("composite SLOs (an indicator per objective) are not supported")
        if (self.target is None) == (self.target_percent is None):
            raise ValueError("an objective needs exactly one of target and targetPercent")
        if (self.op is None) != (self.value is None):
            raise ValueError("an objective needs both op and value, or neither")
        return self

    @property
    def fraction(self) -> float:
        """The target as a fraction, from target or targetPercent"""
        if self.target is not None:
            return self.target
        assert self.target_percent is not None
        return self.target_percent / 100

    def label(self, index: int) -> str:
        return self.display_name or f"objective {index + 1}"


class SloSpec(OpenSloModel):
    description: Optional[Annotated[str, StringConstraints(max_length=1050)]] = None
    service: str
    indicator: Optional[InlineSli] = None
    indicator_ref: Optional[Name] = None
    budgeting_method: BudgetingMethod
    time_window: List[TimeWindow] = Field(min_length=1, max_length=1)
    objectives: List[Objective] = Field(min_length=1)
    alert_policies: Optional[List[Any]] = None

    @field_validator("alert_policies")
    @classmethod
    def _no_alert_policies(cls, value: Optional[List[Any]]) -> Optional[List[Any]]:
        if value:
            raise ValueError("alertPolicies are not supported")
        return value

    @model_validator(mode="after")
    def _rules(self) -> "SloSpec":
        if (self.indicator is None) == (self.indicator_ref is None):
            raise ValueError("an SLO needs exactly one of indicator and indicatorRef")
        for index, objective in enumerate(self.objectives):
            where = f"objectives[{index}]"
            if self.budgeting_method == "Timeslices" and objective.time_slice_target is None:
                raise ValueError(f"{where}: budgetingMethod Timeslices needs timeSliceTarget")
            if self.budgeting_method in ("Timeslices", "RatioTimeslices") and objective.time_slice_window is None:
                raise ValueError(f"{where}: budgetingMethod {self.budgeting_method} needs timeSliceWindow")
        return self


class Slo(OpenSloModel):
    api_version: Literal["openslo/v1"]
    kind: Literal["SLO"]
    metadata: Metadata
    spec: SloSpec


class DataSourceSpec(OpenSloModel):
    description: Optional[str] = None
    type: str
    connection_details: Dict[str, Any] = Field(default_factory=dict)


class DataSource(OpenSloModel):
    api_version: Literal["openslo/v1"]
    kind: Literal["DataSource"]
    metadata: Metadata
    spec: DataSourceSpec


class ServiceSpec(OpenSloModel):
    description: Optional[str] = None


class Service(OpenSloModel):
    api_version: Literal["openslo/v1"]
    kind: Literal["Service"]
    metadata: Metadata
    spec: ServiceSpec = Field(default_factory=ServiceSpec)


KINDS: Dict[str, type[OpenSloModel]] = {"SLO": Slo, "SLI": Sli, "DataSource": DataSource, "Service": Service}


def _describe(error: pydantic.ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in detail['loc']) or 'document'}: {detail['msg'].removeprefix('Value error, ')}"
        for detail in error.errors()
    )


class SloSet:
    """
    The SLOs of an experiment with the SLIs, data sources and services they refer to, resolved and checked

    Built by load_documents or from_texts. slos keeps the order of the documents.
    """

    def __init__(self) -> None:
        self.slos: Dict[str, Slo] = {}
        self.slis: Dict[str, Sli] = {}
        self.data_sources: Dict[str, DataSource] = {}
        self.services: Dict[str, Service] = {}
        self.texts: Dict[str, str] = {}
        """The text of every file, by path, as stored with an experiment"""

    def _add(self, document: OpenSloModel, where: str) -> None:
        registries: List[Tuple[type, Dict[str, Any]]] = [
            (Slo, cast(Dict[str, Any], self.slos)),
            (Sli, cast(Dict[str, Any], self.slis)),
            (DataSource, cast(Dict[str, Any], self.data_sources)),
            (Service, cast(Dict[str, Any], self.services)),
        ]
        registry = next(registry for kind, registry in registries if isinstance(document, kind))
        name = getattr(document, "metadata").name
        if name in registry:
            raise OpenSloError(f"{where}: a {getattr(document, 'kind')} named {name} is defined twice")
        registry[name] = document

    def add_text(self, text: str, path: str) -> None:
        """Parse the documents of one YAML file, separated by --- or given as a list"""
        self.texts[path] = text
        try:
            loaded = [document for document in yaml.safe_load_all(text) if document is not None]
        except yaml.YAMLError as error:
            raise OpenSloError(f"{path}: not valid YAML: {error}")
        documents: List[Any] = []
        for document in loaded:
            documents += document if isinstance(document, list) else [document]
        for index, document in enumerate(documents):
            where = f"{path}, document {index + 1}"
            if not isinstance(document, dict):
                raise OpenSloError(f"{where}: expected a mapping with apiVersion and kind")
            if document.get("apiVersion") != API_VERSION:
                raise OpenSloError(f"{where}: apiVersion must be {API_VERSION}, got {document.get('apiVersion')}")
            kind = document.get("kind")
            if kind not in KINDS:
                raise OpenSloError(f"{where}: kind {kind} is not supported, expected one of {', '.join(KINDS)}")
            try:
                parsed = KINDS[kind].model_validate(document)
            except pydantic.ValidationError as error:
                name = (document.get("metadata") or {}).get("name", "?")
                raise OpenSloError(f"{where} ({kind} {name}): {_describe(error)}")
            self._add(parsed, where)

    def resolve(self) -> "SloSet":
        """Check the references and the rules that need the resolved indicator"""
        if not self.slos:
            raise OpenSloError("no SLO in " + ", ".join(self.texts) if self.texts else "no SLO documents")
        inline: Dict[str, SliSpec] = {}
        for name, slo in self.slos.items():
            where = f"SLO {name}"
            if slo.spec.indicator_ref is not None and slo.spec.indicator_ref not in self.slis:
                raise OpenSloError(f"{where}: indicatorRef {slo.spec.indicator_ref} names no SLI")
            if slo.spec.indicator is not None:
                sli_name = slo.spec.indicator.metadata.name
                known = inline.get(sli_name) or (self.slis[sli_name].spec if sli_name in self.slis else None)
                if known is not None and known != slo.spec.indicator.spec:
                    raise OpenSloError(f"{where}: another SLI named {sli_name} has a different spec")
                inline[sli_name] = slo.spec.indicator.spec
            indicator = self.indicator(slo)
            threshold = indicator.spec.threshold_metric is not None
            for index, objective in enumerate(slo.spec.objectives):
                if threshold and objective.op is None:
                    raise OpenSloError(f"{where}, objectives[{index}]: a thresholdMetric needs op and value")
                if not threshold and objective.op is not None:
                    raise OpenSloError(f"{where}, objectives[{index}]: a ratioMetric takes no op and value")
            for role, source in indicator.spec.sources():
                ref = source.metric_source_ref
                if ref is not None and ref not in self.data_sources:
                    raise OpenSloError(f"{where}: metricSourceRef {ref} of {role} names no DataSource")
                if ref is not None and self.data_sources[ref].spec.type.lower() != "prometheus":
                    raise OpenSloError(f"{where}: DataSource {ref} is not of type Prometheus")
        return self

    def indicator(self, slo: Slo) -> InlineSli:
        """The SLI of an SLO, inline or referenced"""
        if slo.spec.indicator is not None:
            return slo.spec.indicator
        assert slo.spec.indicator_ref is not None
        return self.slis[slo.spec.indicator_ref]

    def indicators(self) -> Dict[str, InlineSli]:
        """Every SLI the SLOs use, by name, once"""
        return {self.indicator(slo).metadata.name: self.indicator(slo) for slo in self.slos.values()}

    def target_of(self, source: MetricSource) -> Optional[str]:
        """The Prometheus target a metric source names, directly or through its DataSource"""
        if "target" in source.spec:
            return source.spec["target"]
        if source.metric_source_ref is not None:
            target = self.data_sources[source.metric_source_ref].spec.connection_details.get("target")
            return str(target) if target is not None else None
        return None


def sli_response_name(sli: str, role: str) -> str:
    """The name of the response oxn records for a query of an SLI"""
    return f"sli:{sli}:{role}"


def source_response(sli: str, role: str, source: MetricSource) -> str:
    """The response evaluation reads for a query of an SLI: the one it names, or the one oxn derives"""
    return source.response if source.response is not None else sli_response_name(sli, role)


def from_texts(texts: Dict[str, str]) -> SloSet:
    """The SLOs of YAML texts by path, as stored in the database"""
    slos = SloSet()
    for path, text in texts.items():
        slos.add_text(text, path)
    return slos.resolve()


def load_documents(paths: Iterable[str]) -> SloSet:
    """The SLOs of OpenSLO files"""
    texts = {}
    for path in paths:
        if not os.path.isfile(path):
            raise OpenSloError(f"OpenSLO file {path} does not exist")
        with open(path, encoding="utf-8") as file:
            texts[path] = file.read()
    return from_texts(texts)


def with_objectives(slo: Slo, objectives: List[Objective], annotations: Dict[str, str]) -> Slo:
    """A copy of an SLO with other objectives and more annotations"""
    metadata = slo.metadata.model_copy(update={"annotations": {**(slo.metadata.annotations or {}), **annotations}})
    return slo.model_copy(update={"metadata": metadata, "spec": slo.spec.model_copy(update={"objectives": objectives})})


def dump(documents: Iterable[OpenSloModel]) -> str:
    """OpenSLO YAML of documents, separated by ---"""

    texts = [
        yaml.safe_dump(
            document.model_dump(mode="json", by_alias=True, exclude_none=True), sort_keys=False, allow_unicode=True
        )
        for document in documents
    ]
    return "---\n".join(texts)
