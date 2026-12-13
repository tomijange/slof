"""
Change the config of an OpenTelemetry collector in place, without a restart, and follow the carbon curve with it

The params hold a JSON merge patch of the collector's config file, for example other sampling policies or a filter
of log records. The treatment writes the patched config to the ConfigMap the collector mounts, and a reloader in every
pod of the collector signals it to reload, which takes milliseconds and drops no data. With bands in the spec, each
band patches the config differently, so how much telemetry the SUE keeps can follow experiment.carbon.
"""

import dataclasses
import hashlib
import json
import logging
from typing import Any, Dict, List, Optional, cast

import pandas as pd
import yaml
from pydantic import Field

from oxn.common.errors import OxnException
from oxn.common.utils import merge_patch, time_string_to_seconds, utc_timestamp
from oxn.models.treatment import Treatment
from oxn.models.treatment_params import PodSelectorParams, TimeString, TreatmentParams

logger = logging.getLogger(__name__)


class CollectorConfigParams(PodSelectorParams):
    """Params of collector_config: the pods of the collector, its config file, and the patch of the config"""

    container: Optional[str] = Field(default=None, min_length=1)
    """The collector container, which gets the signal to reload, by default the first container of the pod"""
    configmap: str = Field(min_length=1)
    """The ConfigMap the collector reads its config from, mounted as a folder"""
    key: str = Field(min_length=1)
    """The key of the config file in the ConfigMap, relay in the OpenTelemetry Demo"""
    config: Dict[str, Any] = Field(default_factory=dict)
    """A JSON merge patch of the config: mappings merge, null removes a key, anything else replaces it, lists too.
    {} keeps the config as it is"""
    reload_timeout: TimeString = "3m"
    """How long to wait for every pod to reload, real time. Kubernetes updates a mounted ConfigMap after up to a
    minute and more"""

    def same_file(self, other: "CollectorConfigParams") -> bool:
        """Whether other params change the same config file of the same pods"""
        fields = ("namespace", "label_selector", "label", "container", "configmap", "key")
        return all(getattr(self, name) == getattr(other, name) for name in fields)


@dataclasses.dataclass
class Application:
    """One config the treatment wrote"""

    started: float
    """Unix time it was written"""
    patch: Dict[str, Any]
    digest: str
    """MD5 sum of the text written"""
    ready: Optional[float]
    """When every pod had reloaded it, None if they did not in time"""


class CollectorConfigTreatment(Treatment[CollectorConfigParams]):
    """
    Patch the config file of a collector and make every pod of it reload the config in place

    inject reads the config, adds a reloader to every pod and writes the patched config. If it cannot add the reloader
    to every pod, it raises and fails the run, as the collector would keep its config. clean writes the config from
    before back. Each waits until every pod reloaded, up to reload_timeout. A reload that does not happen in time is a
    message and a record without ready_at. A pod started after inject reads the config of the ConfigMap when it starts,
    without the reloader.
    """

    action = "collector_config"
    Params = CollectorConfigParams
    follows_carbon = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.original: Optional[str] = None
        """The text of the config file before inject, None until inject read it"""
        self.written: Optional[str] = None
        """The text the treatment wrote last"""
        self.applications: List[Application] = []

    @classmethod
    def check_bands(cls, bands: List[TreatmentParams]) -> None:
        """Every band patches the same config file of the same pods, so a band change only changes the config"""
        params = [cast(CollectorConfigParams, band) for band in bands]
        for i, band in enumerate(params[1:], start=1):
            if not band.same_file(params[0]):
                raise ValueError(
                    f"band {i} changes another config file or pods than band 0, a band can only change config"
                )

    def preconditions(self) -> bool:
        """Check that the config file exists, is a YAML mapping, and the collector has pods"""
        super().preconditions()
        try:
            self._parse(self._read())
            if not self.orchestrator.get_instances(self.params.workload):
                self.messages.append(f"No pod with {self.params.workload}, {self.name} has no collector to change")
        except OxnException as e:
            self.messages.append(str(e.message))
        return not self.messages

    def _read(self) -> str:
        return self.orchestrator.get_config_file(self.params.namespace, self.params.configmap, self.params.key)

    def _parse(self, text: str) -> Dict[str, Any]:
        try:
            config = yaml.safe_load(text)
        except yaml.YAMLError as e:
            raise OxnException(message=f"{self.params.key} of ConfigMap {self.params.configmap} is no YAML: {e}")
        if not isinstance(config, dict):
            raise OxnException(message=f"{self.params.key} of ConfigMap {self.params.configmap} is no YAML mapping")
        return config

    def inject(self) -> None:
        """
        Read the config, which clean writes back, add a reloader to every pod, and write the patched config

        :raises OxnException: if a pod cannot watch the config, so the run fails instead of keeping the config
        """
        super().inject()
        try:
            original = self._read()
            self._parse(original)
            self.orchestrator.watch_config_file(
                self.params.workload, self.params.configmap, self.params.key, self.params.container
            )
        except OxnException as e:
            # a run whose collector keeps its config would look like one that changed it, so it fails
            raise OxnException(
                message=f"{self.name} cannot change the config of the collector, it could not watch every pod",
                explanation=str(e),
            )
        self.original = self.written = original
        self._apply(self.params)

    def apply_params(self, params: CollectorConfigParams) -> None:
        self._apply(params)

    def _render(self, original: str, params: CollectorConfigParams) -> str:
        """The config text with the patch of params. Without a patch, the text from before, as it was written"""
        if not params.config:
            return original
        patched = merge_patch(self._parse(original), params.config)
        # no line wrapping, so long OTTL statements stay on one line
        return yaml.safe_dump(patched, sort_keys=False, allow_unicode=True, width=2**31 - 1)

    def _apply(self, params: CollectorConfigParams) -> None:
        if self.original is None:
            return
        text = self._render(self.original, params)
        started = utc_timestamp()
        ready = self._write(text, f"the change of {self.name}", params) if text != self.written else started
        self.applications.append(Application(started, params.config, self._digest(text), ready))

    def _write(self, text: str, reason: str, params: CollectorConfigParams) -> Optional[float]:
        """Write a config and wait until every pod reloaded it. Returns when they did, None if they did not"""
        try:
            self.orchestrator.set_config_file(params.namespace, params.configmap, params.key, text)
            self.written = text
            self.orchestrator.wait_for_config_reload(
                params.workload, text, reason, time_string_to_seconds(params.reload_timeout)
            )
        except OxnException as e:
            self.messages.append(str(e.message))
            return None
        return utc_timestamp()

    @staticmethod
    def _digest(text: str) -> str:
        return hashlib.md5(text.encode("utf-8")).hexdigest()

    def clean(self) -> None:
        """Write the config from before inject back and wait until every pod reloaded it"""
        super().clean()
        if self.original is None or self.written == self.original:
            return
        self._write(self.original, f"the clean of {self.name}", self.params)

    def records(self) -> Optional[pd.DataFrame]:
        """
        One row per config written: when, the patch as JSON, the MD5 sum of the text, and when every pod had reloaded
        it, NaN if they did not in time. A band that keeps the config writes nothing and is ready right away
        """
        if not self.applications:
            return None
        records = pd.DataFrame(
            [
                {
                    "timestamp": a.started,
                    "config": json.dumps(a.patch, sort_keys=True),
                    "digest": a.digest,
                    "ready_at": a.ready if a.ready is not None else float("nan"),
                }
                for a in self.applications
            ]
        )
        return records.set_index(pd.to_datetime(records.timestamp, unit="s", utc=True))
