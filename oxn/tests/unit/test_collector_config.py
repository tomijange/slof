"""Test collector_config: patching the collector config, reloading it in place, and the reloader on Kubernetes"""

import copy
import hashlib
import unittest
from typing import Any, Dict, List, Optional, cast
from unittest import mock

import yaml
from kubernetes import client
from kubernetes.client.exceptions import ApiException

from oxn.common.errors import OrchestratorException, OrchestratorResourceNotFoundException, OxnException
from oxn.core.validation import validate_syntax
from oxn.models.orchestrator import Orchestrator
from oxn.models.workload import WorkloadInstance, WorkloadSelector
from oxn.orchestration.config_reloader import RELOADER_CONTAINER, config_digest, reloader_state
from oxn.orchestration.kubernetes_orchestrator import KubernetesOrchestrator
from oxn.tests.unit.spec_mocks import experiment_spec_mock
from oxn.tests.unit.test_carbon import CARBON
from oxn.treatments.telemetry.collector_config import CollectorConfigParams, CollectorConfigTreatment

COLLECTOR = WorkloadSelector(namespace="sue", label_selector="app.kubernetes.io/name", label="otel-collector")
RELAY = """\
processors:
  tail_sampling:
    policies:
      - { name: share, type: probabilistic, probabilistic: { sampling_percentage: 100 } }
  filter/severity:
    logs: { log_record: ["false"] }
service:
  pipelines:
    traces: { receivers: [otlp], exporters: [otlp] }
"""
PARAMS: Dict[str, Any] = {
    "namespace": "sue",
    "label_selector": "app.kubernetes.io/name",
    "label": "otel-collector",
    "configmap": "otel-collector-agent",
    "key": "relay",
}
REDUCED = {"processors": {"filter/severity": {"logs": {"log_record": ["severity_number < SEVERITY_NUMBER_WARN"]}}}}


def params(**changes) -> Dict[str, Any]:
    result = copy.deepcopy(PARAMS)
    result.update(changes)
    return result


def orchestrator(text: str = RELAY) -> mock.Mock:
    """An orchestrator of the interface with one config file, which remembers what was written to it"""
    result = mock.Mock(spec=Orchestrator)
    files = {("sue", "otel-collector-agent", "relay"): text}
    result.get_config_file.side_effect = lambda namespace, name, key: files[(namespace, name, key)]
    result.set_config_file.side_effect = lambda namespace, name, key, text: files.update({(namespace, name, key): text})
    result.get_instances.return_value = [WorkloadInstance("otel-0", "sue", "Running", True)]
    result.files = files
    return result


def written(sue: mock.Mock) -> List[Dict[str, Any]]:
    """Every config written, parsed"""
    return [yaml.safe_load(call.args[3]) for call in sue.set_config_file.call_args_list]


class TreatmentTest(unittest.TestCase):
    def _treatment(self, sue, **changes) -> CollectorConfigTreatment:
        return CollectorConfigTreatment(params=params(**changes), name="telemetry", orchestrator=sue)

    def test_inject_watches_every_pod_and_writes_the_patched_config(self):
        sue = orchestrator()
        treatment = self._treatment(sue, config=REDUCED)
        self.assertTrue(treatment.preconditions())
        treatment.inject()
        self.assertEqual(
            [call[0] for call in sue.mock_calls if call[0] != "get_instances"],
            ["get_config_file", "get_config_file", "watch_config_file", "set_config_file", "wait_for_config_reload"],
        )
        sue.watch_config_file.assert_called_once_with(COLLECTOR, "otel-collector-agent", "relay", None)
        (config,) = written(sue)
        self.assertEqual(config["processors"]["filter/severity"], REDUCED["processors"]["filter/severity"])
        # the rest of the config stays
        self.assertEqual(config["processors"]["tail_sampling"], yaml.safe_load(RELAY)["processors"]["tail_sampling"])
        text = sue.set_config_file.call_args.args[3]
        sue.wait_for_config_reload.assert_called_once_with(COLLECTOR, text, "the change of telemetry", 180.0)
        self.assertEqual(treatment.messages, [])

    def test_a_band_change_patches_the_config_from_before(self):
        sue = orchestrator()
        treatment = self._treatment(sue, config=REDUCED)
        treatment.inject()
        sampled = {"processors": {"tail_sampling": {"policies": [{"name": "errors", "type": "status_code"}]}}}
        treatment.change_params(params(config=sampled))
        config = written(sue)[-1]
        # lists are replaced, and the patch of the earlier band is gone
        self.assertEqual(config["processors"]["tail_sampling"]["policies"], [{"name": "errors", "type": "status_code"}])
        self.assertEqual(config["processors"]["filter/severity"], {"logs": {"log_record": ["false"]}})
        treatment.change_params(params(config={"processors": {"filter/severity": None}}))
        self.assertNotIn("filter/severity", written(sue)[-1]["processors"])

    def test_no_patch_writes_the_text_from_before_and_the_same_config_writes_nothing(self):
        sue = orchestrator()
        treatment = self._treatment(sue)
        treatment.inject()
        sue.set_config_file.assert_not_called()
        treatment.change_params(params(config=REDUCED))
        treatment.change_params(params(config=REDUCED))
        self.assertEqual(sue.set_config_file.call_count, 1)
        treatment.change_params(params())
        self.assertEqual(sue.set_config_file.call_args.args[3], RELAY)
        records = treatment.records()
        assert records is not None
        self.assertEqual(len(records), 4)
        digests = list(records.digest)
        self.assertEqual(digests[0], hashlib.md5(RELAY.encode()).hexdigest())
        self.assertEqual((digests[1] == digests[2], digests[3]), (True, digests[0]))
        self.assertEqual(
            records.config.iloc[1],
            '{"processors": {"filter/severity": {"logs": {"log_record": ["severity_number < SEVERITY_NUMBER_WARN"]}}}}',
        )
        self.assertFalse(records.ready_at.isna().any())

    def test_clean_writes_the_config_from_before_back(self):
        sue = orchestrator()
        treatment = self._treatment(sue, config=REDUCED)
        treatment.inject()
        sue.reset_mock()
        treatment.clean()
        sue.set_config_file.assert_called_once_with("sue", "otel-collector-agent", "relay", RELAY)
        sue.wait_for_config_reload.assert_called_once_with(COLLECTOR, RELAY, "the clean of telemetry", 180.0)
        self.assertEqual(sue.files[("sue", "otel-collector-agent", "relay")], RELAY)

    def test_clean_writes_nothing_if_the_config_is_as_before(self):
        sue = orchestrator()
        treatment = self._treatment(sue, config=REDUCED)
        treatment.inject()
        treatment.change_params(params())
        sue.reset_mock()
        treatment.clean()
        sue.set_config_file.assert_not_called()

    def test_pods_that_cannot_be_watched_fail_the_run_and_change_nothing(self):
        sue = orchestrator()
        sue.watch_config_file.side_effect = OrchestratorException(message="Pod otel-0 mounts no volume")
        treatment = self._treatment(sue, config=REDUCED)
        with self.assertRaises(OxnException) as raised:
            treatment.inject()
        self.assertIn("Pod otel-0 mounts no volume", str(raised.exception.explanation))
        treatment.change_params(params())
        treatment.clean()
        sue.set_config_file.assert_not_called()
        self.assertIsNone(treatment.records())

    def test_a_reload_that_does_not_happen_is_a_message(self):
        sue = orchestrator()
        sue.wait_for_config_reload.side_effect = OrchestratorException(message="Pods otel-0 did not reload")
        treatment = self._treatment(sue, config=REDUCED)
        treatment.inject()
        self.assertIn("Pods otel-0 did not reload", treatment.messages)
        records = treatment.records()
        assert records is not None
        self.assertTrue(records.ready_at.isna().all())

    def test_preconditions_need_a_yaml_mapping_and_pods(self):
        for text, expected in (("- a\n- b\n", "is no YAML mapping"), ("a: [\n", "is no YAML")):
            treatment = self._treatment(orchestrator(text))
            with self.subTest(expected=expected):
                self.assertFalse(treatment.preconditions())
                self.assertIn(expected, treatment.messages[0])
        sue = orchestrator()
        sue.get_instances.return_value = []
        treatment = self._treatment(sue)
        self.assertFalse(treatment.preconditions())
        self.assertIn("has no collector to change", treatment.messages[0])

    def test_bands_need_the_same_file(self):
        same = CollectorConfigParams.model_validate(params(config=REDUCED))
        with self.assertRaises(ValueError) as raised:
            CollectorConfigTreatment.check_bands([same, CollectorConfigParams.model_validate(params(key="other"))])
        self.assertIn("band 1 changes another config file or pods than band 0", str(raised.exception))
        CollectorConfigTreatment.check_bands([same, CollectorConfigParams.model_validate(params())])

    def test_bands_in_the_spec_patch_the_patch(self):
        raw = yaml.safe_load(experiment_spec_mock)
        raw["experiment"]["carbon"] = CARBON
        entry = {
            "action": "collector_config",
            "params": params(config={"processors": {"tail_sampling": {"decision_wait": "5s"}}}),
            "bands": [{}, {"config": REDUCED}, {"config": None}],
        }
        raw["experiment"]["treatments"] = [{"telemetry": entry}]
        bands = validate_syntax(raw).experiment.treatments[0].bands or []
        configs = [cast(CollectorConfigParams, band).config for band in bands]
        self.assertEqual(
            configs,
            [
                {"processors": {"tail_sampling": {"decision_wait": "5s"}}},
                {"processors": {"tail_sampling": {"decision_wait": "5s"}, **REDUCED["processors"]}},
                {},
            ],
        )


def collector_pod(
    ephemeral: bool = False,
    sub_path: Optional[str] = None,
    configmap: str = "otel-collector-agent",
    items: Optional[Dict[str, str]] = None,
) -> client.V1Pod:
    """A collector pod that mounts a ConfigMap, with items as key to path, as the collector chart does"""
    return client.V1Pod(
        metadata=client.V1ObjectMeta(name="otel-0", namespace="sue"),
        spec=client.V1PodSpec(
            containers=[
                client.V1Container(
                    name="opentelemetry-collector",
                    volume_mounts=[
                        client.V1VolumeMount(
                            name="opentelemetry-collector-configmap", mount_path="/conf", sub_path=sub_path
                        )
                    ],
                )
            ],
            volumes=[
                client.V1Volume(
                    name="opentelemetry-collector-configmap",
                    config_map=client.V1ConfigMapVolumeSource(
                        name=configmap,
                        items=[client.V1KeyToPath(key=key, path=path) for key, path in items.items()]
                        if items
                        else None,
                    ),
                )
            ],
            ephemeral_containers=[client.V1EphemeralContainer(name=RELOADER_CONTAINER)] if ephemeral else None,
        ),
    )


class KubernetesConfigFileTest(unittest.TestCase):
    def setUp(self) -> None:
        self.orchestrator = KubernetesOrchestrator.__new__(KubernetesOrchestrator)
        self.core = mock.Mock()
        self.orchestrator.kube_client = self.core
        self.logs: Dict[str, Any] = {}
        self.core.read_namespaced_pod_log.side_effect = lambda pod, namespace, container, **_: self._log(pod)
        sleep = mock.patch("oxn.orchestration.config_reloader.time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def _log(self, pod: str) -> str:
        value = self.logs[pod]
        if isinstance(value, list):
            value = value.pop(0) if len(value) > 1 else value[0]
        if isinstance(value, Exception):
            raise value
        return value

    def _pods(self, *pods: client.V1Pod) -> None:
        self.core.list_namespaced_pod.return_value = client.V1PodList(items=list(pods))

    def test_config_files_are_keys_of_configmaps(self):
        self.core.read_namespaced_config_map.return_value = client.V1ConfigMap(data={"relay": RELAY})
        self.assertEqual(self.orchestrator.get_config_file("sue", "otel-collector-agent", "relay"), RELAY)
        with self.assertRaises(OrchestratorResourceNotFoundException) as raised:
            self.orchestrator.get_config_file("sue", "otel-collector-agent", "other")
        self.assertIn("Its keys are relay", str(raised.exception.explanation))
        self.orchestrator.set_config_file("sue", "otel-collector-agent", "relay", "a: 1\n")
        self.core.patch_namespaced_config_map.assert_called_once_with(
            name="otel-collector-agent", namespace="sue", body={"data": {"relay": "a: 1\n"}}
        )

    def test_the_reloader_shares_the_collector_processes_and_mounts_its_configmap(self):
        self._pods(collector_pod())
        self.logs["otel-0"] = [ApiException(status=400), "", "watching abc\n"]
        self.orchestrator.watch_config_file(COLLECTOR, "otel-collector-agent", "relay")
        args = self.core.patch_namespaced_pod_ephemeralcontainers.call_args
        self.assertEqual(args.args, ("otel-0", "sue"))
        (reloader,) = args.kwargs["body"]["spec"]["ephemeralContainers"]
        self.assertEqual(reloader["name"], RELOADER_CONTAINER)
        self.assertEqual(reloader["targetContainerName"], "opentelemetry-collector")
        self.assertEqual(reloader["env"], [{"name": "CONFIG_FILE", "value": "/slof-config/relay"}])
        self.assertEqual(
            reloader["volumeMounts"],
            [{"name": "opentelemetry-collector-configmap", "mountPath": "/slof-config", "readOnly": True}],
        )
        self.assertIn("kill -HUP 1", reloader["command"][2])
        self.assertEqual(self.core.read_namespaced_pod_log.call_count, 3)

    def test_the_reloader_watches_the_path_of_the_key_in_the_volume(self):
        # the collector chart mounts key relay as relay.yaml, so there is no file relay
        self._pods(collector_pod(items={"relay": "relay.yaml"}))
        self.logs["otel-0"] = "watching abc\n"
        self.orchestrator.watch_config_file(COLLECTOR, "otel-collector-agent", "relay")
        args = self.core.patch_namespaced_pod_ephemeralcontainers.call_args
        (reloader,) = args.kwargs["body"]["spec"]["ephemeralContainers"]
        self.assertEqual(reloader["env"], [{"name": "CONFIG_FILE", "value": "/slof-config/relay.yaml"}])

    def test_a_key_the_volume_leaves_out_is_rejected(self):
        self._pods(collector_pod(items={"other": "other.yaml"}))
        with self.assertRaises(OrchestratorResourceNotFoundException) as raised:
            self.orchestrator.watch_config_file(COLLECTOR, "otel-collector-agent", "relay")
        self.assertIn("does not mount key relay", str(raised.exception.message))
        self.assertIn("only the keys other", str(raised.exception.explanation))
        self.core.patch_namespaced_pod_ephemeralcontainers.assert_not_called()

    def test_a_reloader_that_finds_no_file_fails_right_away(self):
        self._pods(collector_pod())
        self.logs["otel-0"] = [ApiException(status=400), "missing /slof-config/relay\n"]
        with self.assertRaises(OrchestratorException) as raised:
            self.orchestrator.watch_config_file(COLLECTOR, "otel-collector-agent", "relay")
        self.assertIn("found no file /slof-config/relay", str(raised.exception.message))
        self.assertEqual(self.core.read_namespaced_pod_log.call_count, 2)

    def test_a_pod_that_watches_already_is_left_alone(self):
        self._pods(collector_pod(ephemeral=True))
        self.orchestrator.watch_config_file(COLLECTOR, "otel-collector-agent", "relay")
        self.core.patch_namespaced_pod_ephemeralcontainers.assert_not_called()

    def test_pods_that_cannot_see_updates_are_rejected(self):
        cases = [
            (collector_pod(configmap="other"), "mounts no volume of ConfigMap otel-collector-agent"),
            (collector_pod(sub_path="relay"), "does not mount ConfigMap otel-collector-agent as a folder"),
        ]
        for pod, expected in cases:
            self._pods(pod)
            with self.subTest(expected=expected), self.assertRaises(OxnException) as raised:
                self.orchestrator.watch_config_file(COLLECTOR, "otel-collector-agent", "relay")
            self.assertIn(expected, str(raised.exception.message))
        self._pods()
        with self.assertRaises(OrchestratorResourceNotFoundException):
            self.orchestrator.watch_config_file(COLLECTOR, "otel-collector-agent", "relay")
        with self.assertRaises(OrchestratorResourceNotFoundException):
            self._pods(collector_pod())
            self.orchestrator.watch_config_file(COLLECTOR, "otel-collector-agent", "relay", container="other")
        self.core.patch_namespaced_pod_ephemeralcontainers.assert_not_called()

    def test_waiting_for_the_reload_of_a_text(self):
        digest = config_digest(REDUCED_TEXT)
        self._pods(collector_pod(ephemeral=True), collector_pod())
        self.logs["otel-0"] = ["watching abc\n", f"watching abc\nreloaded {digest}\n"]
        self.orchestrator.wait_for_config_reload(COLLECTOR, REDUCED_TEXT, "the change")
        self.assertEqual(self.core.read_namespaced_pod_log.call_count, 2)

        self.logs["otel-0"] = f"watching abc\nfailed {digest}\n"
        with self.assertRaises(OrchestratorException) as raised:
            self.orchestrator.wait_for_config_reload(COLLECTOR, REDUCED_TEXT, "the change")
        self.assertIn("could not reload its config", str(raised.exception.message))

        self.logs["otel-0"] = f"reloaded {digest}\nreloaded abc\n"
        with (
            mock.patch("oxn.orchestration.config_reloader.time.monotonic", side_effect=[0, 0, 10]),
            self.assertRaises(OrchestratorException) as raised,
        ):
            self.orchestrator.wait_for_config_reload(COLLECTOR, REDUCED_TEXT, "the change", timeout=5)
        self.assertIn("Pods otel-0 did not reload their config within 5 seconds", str(raised.exception.message))

    def test_a_collector_that_stops_after_the_reload_is_an_error(self):
        digest = config_digest(REDUCED_TEXT)
        self.logs["otel-0"] = f"reloaded {digest}\n"

        def pod(restarts: int, running: bool) -> client.V1Pod:
            found = collector_pod(ephemeral=True)
            state = client.V1ContainerState(
                running=client.V1ContainerStateRunning() if running else None,
                waiting=None if running else client.V1ContainerStateWaiting(reason="CrashLoopBackOff"),
            )
            found.status = client.V1PodStatus(
                container_statuses=[
                    client.V1ContainerStatus(
                        name="opentelemetry-collector",
                        restart_count=restarts,
                        state=state,
                        image="",
                        image_id="",
                        ready=running,
                    )
                ]
            )
            return found

        for later, stopped in ((pod(0, True), False), (pod(1, True), True), (pod(0, False), True)):
            self.core.list_namespaced_pod.side_effect = [
                client.V1PodList(items=[pod(0, True)]),
                client.V1PodList(items=[pod(0, True)]),
                client.V1PodList(items=[later]),
            ]
            with self.subTest(stopped=stopped):
                if stopped:
                    with self.assertRaises(OrchestratorException) as raised:
                        self.orchestrator.wait_for_config_reload(COLLECTOR, REDUCED_TEXT, "the change")
                    self.assertIn(
                        "Container opentelemetry-collector of pod otel-0 stopped", str(raised.exception.message)
                    )
                else:
                    self.orchestrator.wait_for_config_reload(COLLECTOR, REDUCED_TEXT, "the change")

    def test_the_state_is_the_last_line_of_the_reloader(self):
        self.assertIsNone(reloader_state(""))
        self.assertEqual(reloader_state("watching a\nreloaded b\nsh: noise\n"), ("reloaded", "b"))
        self.assertEqual(reloader_state("missing /slof-config/relay\n"), ("missing", "/slof-config/relay"))
        # what the reloader printed before it checked the file: md5sum found none, so there is no sum
        self.assertIsNone(reloader_state("watching \n"))
        self.assertEqual(config_digest("a: 1\n"), hashlib.md5(b"a: 1\n").hexdigest())


REDUCED_TEXT = yaml.safe_dump(REDUCED)
