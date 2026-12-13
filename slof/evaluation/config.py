"""
The evaluation section of an experiment spec: which window of a run counts, and the costs SLOs are traded against

    experiment:
      evaluation:
        window: treatment
        costs:
          - { name: energy, query: 'sum(kepler_pod_cpu_joules_total)', target: oxn, aggregate: increase, unit: J }
          - { name: carbon, query: 'sum(kepler_pod_cpu_joules_total)', target: oxn, aggregate: carbon, unit: g }
          - { name: cpu, response: cpu_share, aggregate: mean }

A cost either carries its query, which oxn records as the response cost:<name>, or names a response of the spec. Costs
with the same query and target share the response of the first of them. oxn validates the section as part of the spec.
slof reads it back from the spec text stored with an experiment.
"""

from typing import Any, Dict, List, Literal, Optional, Tuple

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

TIME_STRING = r"^(\d+(us|ms|s|m|h|d))+$"
"""A duration like 90s or 1m30s, as oxn reads it"""

Window = Literal["treatment", "load"]
"""treatment: from the start of the first to the end of the last load-stage treatment, or the load window if a run
has none. load: from the start to the end of the load"""


class Cost(BaseModel):
    """A cost of a run, aggregated over the evaluation window from its query or from a response of the spec"""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    name: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    """Name in the report and in the annotations of the optimized SLOs"""
    query: Optional[str] = None
    """PromQL query oxn records during every run as the response cost:<name>"""
    target: Optional[str] = None
    """With query: the Prometheus of the spec's services to query, sue or oxn. Without it, the spec's only Prometheus"""
    response: Optional[str] = None
    """Instead of query: a metric response of the spec to aggregate"""
    aggregate: Literal["increase", "mean", "carbon"]
    """increase: what a counter grew by, summed over its series. A step where a counter dropped, because a pod went
    away, gets the rate of the steps around it. mean: the mean of a gauge, summed over its series. carbon: increase of
    a joules counter in grams CO2eq, with the intensity a treatment recorded, see intensity"""
    unit: Optional[str] = None
    intensity: Optional[float] = Field(default=None, ge=0)
    """carbon only: gCO2eq/kWh for runs whose treatments recorded no intensity. Without it, such runs have no carbon"""
    gauge: bool = False
    """increase and carbon only: the query is a gauge of a rate per second, such as watts, instead of a counter. It is
    integrated over time, each step with the mean of its two samples, so carbon takes a power in watts"""

    @model_validator(mode="after")
    def _query_or_response(self) -> "Cost":
        if (self.query is None) == (self.response is None):
            raise ValueError(f"cost {self.name} needs exactly one of query and response")
        if self.target is not None and self.query is None:
            raise ValueError(f"cost {self.name}: target only applies to a query")
        return self

    @model_validator(mode="after")
    def _intensity_for_carbon(self) -> "Cost":
        if self.intensity is not None and self.aggregate != "carbon":
            raise ValueError("intensity only applies to the carbon aggregate")
        return self

    @model_validator(mode="after")
    def _gauge_to_integrate(self) -> "Cost":
        if self.gauge and self.aggregate == "mean":
            raise ValueError(f"cost {self.name}: gauge only applies to increase and carbon, mean takes a gauge anyway")
        return self


class EvaluationConfig(BaseModel):
    """How slof evaluate weighs the runs of an experiment"""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    window: Window = "treatment"
    """The part of every run the SLOs and costs are evaluated over"""
    step: int = Field(default=30, gt=0)
    """Seconds between the samples of the responses oxn records for the queries of costs"""
    left_window: str = Field(default="60s", pattern=TIME_STRING)
    """How long before the load the responses of costs start. Counters need a sample before the evaluation window"""
    right_window: str = Field(default="0s", pattern=TIME_STRING)
    """How long after the load the responses of costs end"""
    costs: List[Cost] = Field(default_factory=list)
    """Lower is better for every cost. The optimized SLOs are traded against them"""

    @model_validator(mode="after")
    def _unique_names(self) -> "EvaluationConfig":
        names = [cost.name for cost in self.costs]
        if len(names) != len(set(names)):
            raise ValueError("cost names must be unique")
        return self

    def cost_responses(self) -> Dict[str, str]:
        """
        The response every cost reads, by cost name: the one it names, or cost:<name> of the first cost with the same
        query and target
        """
        first: Dict[Tuple[str, Optional[str]], str] = {}
        result = {}
        for cost in self.costs:
            if cost.response is not None:
                result[cost.name] = cost.response
            else:
                assert cost.query is not None
                result[cost.name] = first.setdefault((cost.query, cost.target), cost_response_name(cost.name))
        return result

    def recorded_costs(self) -> List[Cost]:
        """The costs whose query oxn records, one per response"""
        responses = self.cost_responses()
        return [
            cost
            for cost in self.costs
            if cost.query is not None and responses[cost.name] == cost_response_name(cost.name)
        ]


def cost_response_name(name: str) -> str:
    """The name of the response oxn records for the query of a cost"""
    return f"cost:{name}"


def from_spec_yaml(spec_yaml: str) -> EvaluationConfig:
    """The evaluation section of a stored spec, the defaults if it has none"""
    try:
        spec: Any = yaml.safe_load(spec_yaml)
    except yaml.YAMLError:
        return EvaluationConfig()
    section: Optional[Dict[str, Any]] = None
    if isinstance(spec, dict) and isinstance(spec.get("experiment"), dict):
        section = spec["experiment"].get("evaluation")
    return EvaluationConfig.model_validate(section or {})
