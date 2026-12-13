"""
A treatment in the experiment spec: its action, stage and timing, and its params and bands checked against the model
of its treatment class
"""

from typing import Any, List, Literal, Optional, Protocol

import pydantic
from pydantic import Field, SerializeAsAny, ValidationInfo, field_validator, model_validator

from oxn.common.utils import merge_patch, time_string_to_seconds
from oxn.models.spec_model import SpecModel
from oxn.models.treatment_params import TimeString, TreatmentParams, UncheckedParams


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
