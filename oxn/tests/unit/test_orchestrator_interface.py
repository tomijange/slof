import unittest
from typing import Dict, List, Optional
from unittest import mock

import yaml
from kubernetes import client
from kubernetes.client.exceptions import ApiException

from oxn.common.errors import OrchestratorException, OrchestratorResourceNotFoundException, OxnException
from oxn.core.validation import validate_syntax
from oxn.models.orchestrator import Orchestrator
from oxn.models.workload import (
    AutoscalerSettings,
    ContainerLog,
    ContainerResources,
    WorkloadInstance,
    WorkloadSelector,
)
from oxn.orchestration.kubernetes_autoscalers import MANAGED_BY
from oxn.orchestration.kubernetes_orchestrator import PROMETHEUS, KubernetesOrchestrator
from oxn.steering.steering_controller import SIDECAR_CONTAINER_NAME, SteeringController
from oxn.tests.unit.spec_mocks import kubernetes_experiment
from oxn.treatments.empty import EmptyKubernetesTreatment
from oxn.treatments.fault import KillTreatment, NetworkDelayTreatment
from oxn.treatments.registry import TreatmentRegistry
from oxn.treatments.telemetry import MetricsExportIntervalTreatment
from oxn.treatments.workload import (
    DeploymentImageTreatment,
    DeploymentResourcesTreatment,
    DeploymentScaleTreatment,
    KubernetesApplySecurityContextTreatment,
)

SELECTOR = {"namespace": "sue", "label_selector": "app.kubernetes.io/name", "label": "ad"}
WORKLOAD = WorkloadSelector(namespace="sue", label_selector="app.kubernetes.io/name", label="ad")
KUBERNETES_ONLY = {"empty_kubernetes", "security_context_kubernetes"}


def running(name: str) -> WorkloadInstance:
    return WorkloadInstance(name=name, namespace="sue", state="Running", running=True)


def generic_orchestrator() -> mock.Mock:
    """An orchestrator that only has the methods of the interface, as a Docker Compose one would"""
    return mock.Mock(spec=Orchestrator)


def deployment(*containers: str) -> client.V1Deployment:
    return client.V1Deployment(
        metadata=client.V1ObjectMeta(name="ad", namespace="sue"),
        spec=client.V1DeploymentSpec(
            selector=client.V1LabelSelector(match_labels={"app.kubernetes.io/name": "ad"}),
            template=client.V1PodTemplateSpec(
                spec=client.V1PodSpec(containers=[client.V1Container(name=name) for name in containers])
            ),
        ),
    )


def containers(found: client.V1Deployment) -> List[client.V1Container]:
    assert found.spec is not None
    assert found.spec.template.spec is not None
    return found.spec.template.spec.containers


class TreatmentOrchestratorTest(unittest.TestCase):
    def test_only_kubernetes_treatments_reject_other_orchestrators(self):
        registry = TreatmentRegistry()
        for action in registry.actions:
            treatment_class = registry.treatment_class(action)
            treatment = treatment_class.__new__(treatment_class)
            treatment.name = action
            treatment.messages = []
            with self.subTest(action=action):
                treatment.orchestrator = generic_orchestrator()
                self.assertIs(treatment._validate_orchestrator(), action not in KUBERNETES_ONLY)
                treatment.orchestrator = mock.Mock(spec=KubernetesOrchestrator)
                self.assertTrue(treatment._validate_orchestrator())

    def test_building_a_kubernetes_treatment_for_another_orchestrator_fails(self):
        with self.assertRaises(OxnException) as raised:
            EmptyKubernetesTreatment(params={}, name="wait", orchestrator=generic_orchestrator())
        self.assertIn("only supported for Kubernetes", str(raised.exception.explanation))

    def test_network_treatments_use_the_interface(self):
        orchestrator = generic_orchestrator()
        params = {**SELECTOR, "interface": "eth0", "delay_time": "90ms"}
        treatment = NetworkDelayTreatment(params=params, name="delay", orchestrator=orchestrator)

        self.assertTrue(treatment.preconditions())
        treatment.inject()
        treatment.clean()

        orchestrator.prepare_network_faults.assert_called_once_with(WORKLOAD)
        orchestrator.set_network_delay.assert_called_once_with(
            WORKLOAD, interface="eth0", delay_time="90ms", jitter="0ms", correlation="0%"
        )
        orchestrator.remove_network_faults.assert_called_once_with(WORKLOAD, "eth0")

    def test_kill_only_needs_the_workload_to_exist_before_the_load(self):
        orchestrator = generic_orchestrator()
        orchestrator.get_instances.side_effect = OrchestratorResourceNotFoundException(message="No pods found")
        treatment = KillTreatment(params={**SELECTOR, "amount_to_kill": 3}, name="k", orchestrator=orchestrator)
        self.assertFalse(treatment.preconditions())
        self.assertIn("No pods found", treatment.messages[0])

        orchestrator.get_instances.side_effect = None
        orchestrator.get_instances.return_value = [running("ad-0")]
        treatment = KillTreatment(params={**SELECTOR, "amount_to_kill": 3}, name="k", orchestrator=orchestrator)
        # three to kill and one running is fine here, a scale step in the load can add more
        self.assertTrue(treatment.preconditions())
        orchestrator.kill_instance.assert_not_called()

    def test_kill_picks_running_instances_when_it_is_injected(self):
        orchestrator = generic_orchestrator()
        orchestrator.get_instances.return_value = [running("ad-0")]
        treatment = KillTreatment(params={**SELECTOR, "amount_to_kill": 2}, name="k", orchestrator=orchestrator)
        self.assertTrue(treatment.preconditions())

        # a scale step in the load replaced the pod the preconditions saw
        pending = WorkloadInstance(name="ad-3", namespace="sue", state="Pending", running=False)
        orchestrator.get_instances.return_value = [running("ad-1"), pending, running("ad-2")]
        treatment.inject()
        self.assertEqual(
            orchestrator.kill_instance.call_args_list, [mock.call(running("ad-1")), mock.call(running("ad-2"))]
        )
        self.assertEqual([instance.name for instance in treatment.killed], ["ad-1", "ad-2"])

    def test_kill_kills_nothing_if_too_few_instances_run(self):
        orchestrator = generic_orchestrator()
        pending = WorkloadInstance(name="ad-1", namespace="sue", state="Pending", running=False)
        orchestrator.get_instances.return_value = [running("ad-0"), pending]
        treatment = KillTreatment(params={**SELECTOR, "amount_to_kill": 2}, name="k", orchestrator=orchestrator)
        treatment.inject()
        orchestrator.kill_instance.assert_not_called()
        self.assertIn("2 to kill, but only 1 running", treatment.messages[0])

    def test_scaling_goes_back_to_the_replicas_before(self):
        orchestrator = generic_orchestrator()
        orchestrator.get_replicas.return_value = 1
        treatment = DeploymentScaleTreatment(params={**SELECTOR, "scale_to": 3}, name="s", orchestrator=orchestrator)
        treatment.inject()
        treatment.clean()
        self.assertEqual(orchestrator.scale.call_args_list, [mock.call(WORKLOAD, 3), mock.call(WORKLOAD, 1)])

    def test_scaling_back_does_nothing_if_the_replicas_could_not_be_read(self):
        orchestrator = generic_orchestrator()
        orchestrator.get_replicas.side_effect = OrchestratorResourceNotFoundException(message="No deployment")
        treatment = DeploymentScaleTreatment(params={**SELECTOR, "scale_to": 3}, name="s", orchestrator=orchestrator)
        treatment.inject()
        treatment.clean()
        orchestrator.scale.assert_not_called()
        self.assertIn("No deployment", treatment.messages[0])

    def test_the_image_is_changed_and_changed_back(self):
        orchestrator = generic_orchestrator()
        orchestrator.get_image.return_value = "ghcr.io/open-telemetry/demo:2.0.2-ad"
        params = {**SELECTOR, "image": "ghcr.io/open-telemetry/demo:1.12.0-ad", "container": "ad"}
        treatment = DeploymentImageTreatment(params=params, name="old ad", orchestrator=orchestrator)

        self.assertTrue(treatment.preconditions())
        treatment.inject()
        treatment.clean()

        orchestrator.get_image.assert_called_once_with(WORKLOAD, "ad")
        self.assertEqual(
            orchestrator.set_image.call_args_list,
            [
                mock.call(WORKLOAD, "ghcr.io/open-telemetry/demo:1.12.0-ad", "ad"),
                mock.call(WORKLOAD, "ghcr.io/open-telemetry/demo:2.0.2-ad", "ad"),
            ],
        )
        self.assertEqual(treatment.messages, [])

    def test_the_image_is_not_changed_back_if_it_could_not_be_read(self):
        orchestrator = generic_orchestrator()
        orchestrator.get_image.side_effect = OrchestratorException(message="no deployment", explanation="")
        treatment = DeploymentImageTreatment(
            params={**SELECTOR, "image": "busybox"}, name="i", orchestrator=orchestrator
        )

        treatment.inject()
        treatment.clean()

        orchestrator.set_image.assert_not_called()
        self.assertEqual(treatment.messages, ["no deployment"])

    def test_the_resources_are_changed_and_changed_back(self):
        orchestrator = generic_orchestrator()
        before = ContainerResources(
            requests={"cpu": "100m", "memory": "128Mi", "ephemeral-storage": "1Gi"}, limits={"memory": "512Mi"}
        )
        orchestrator.get_resources.return_value = before
        params = {**SELECTOR, "requests": {"cpu": "250m"}, "limits": {"cpu": "500m", "memory": "256Mi"}}
        treatment = DeploymentResourcesTreatment(params=params, name="small ad", orchestrator=orchestrator)

        self.assertTrue(treatment.preconditions())
        treatment.inject()
        treatment.clean()

        orchestrator.get_resources.assert_called_once_with(WORKLOAD, None)
        during = ContainerResources(
            requests={"cpu": "250m", "memory": "128Mi", "ephemeral-storage": "1Gi"},
            limits={"memory": "256Mi", "cpu": "500m"},
        )
        self.assertEqual(
            orchestrator.set_resources.call_args_list,
            [mock.call(WORKLOAD, during, None), mock.call(WORKLOAD, before, None)],
        )
        self.assertEqual(treatment.messages, [])

    def test_resources_are_not_changed_if_a_request_would_exceed_a_limit_of_the_chart(self):
        orchestrator = generic_orchestrator()
        orchestrator.get_resources.return_value = ContainerResources(limits={"memory": "300Mi"})
        treatment = DeploymentResourcesTreatment(
            params={**SELECTOR, "requests": {"memory": "512Mi"}}, name="r", orchestrator=orchestrator
        )

        treatment.inject()
        treatment.clean()

        orchestrator.set_resources.assert_not_called()
        self.assertIn("memory request 512Mi is above its limit 300Mi", treatment.messages[0])

    def test_resources_are_not_changed_back_if_they_could_not_be_read(self):
        orchestrator = generic_orchestrator()
        orchestrator.get_resources.side_effect = OrchestratorException(message="no deployment", explanation="")
        treatment = DeploymentResourcesTreatment(
            params={**SELECTOR, "limits": {"cpu": "1"}}, name="r", orchestrator=orchestrator
        )

        treatment.inject()
        treatment.clean()

        orchestrator.set_resources.assert_not_called()
        self.assertEqual(treatment.messages, ["no deployment"])


class ExplicitWaitTest(unittest.TestCase):
    """Orchestrator methods return right after a change, each treatment waits for it with wait_for_rollout"""

    CHANGES = ("scale", "set_image", "set_resources", "set_environment_variable", "prepare_network_faults")

    def _calls(self, orchestrator: mock.Mock) -> List[str]:
        return [
            "wait" if call[0] == "wait_for_rollout" else call[0]
            for call in orchestrator.mock_calls
            if call[0] in self.CHANGES + ("wait_for_rollout", "apply_security_context_to_deployment", "kill_instance")
        ]

    def test_workload_treatments_wait_after_each_change(self):
        cases = [
            (DeploymentScaleTreatment, {**SELECTOR, "scale_to": 3}, ["scale", "wait", "scale", "wait"]),
            (DeploymentImageTreatment, {**SELECTOR, "image": "ad:2"}, ["set_image", "wait", "set_image", "wait"]),
            (
                DeploymentResourcesTreatment,
                {**SELECTOR, "limits": {"cpu": "1"}},
                ["set_resources", "wait", "set_resources", "wait"],
            ),
            (MetricsExportIntervalTreatment, {**SELECTOR, "interval": "1s"}, ["set_environment_variable", "wait"]),
        ]
        for treatment_class, params, expected in cases:
            orchestrator = generic_orchestrator()
            orchestrator.get_resources.return_value = ContainerResources()
            treatment = treatment_class(params=params, name="t", orchestrator=orchestrator)
            treatment.inject()
            treatment.clean()
            with self.subTest(treatment=treatment_class.action):
                self.assertEqual(self._calls(orchestrator), expected)
                self.assertEqual(treatment.messages, [])

    def test_network_treatments_wait_for_the_sidecar(self):
        orchestrator = generic_orchestrator()
        params = {**SELECTOR, "interface": "eth0", "delay_time": "90ms"}
        treatment = NetworkDelayTreatment(params=params, name="delay", orchestrator=orchestrator)
        self.assertTrue(treatment.preconditions())
        self.assertEqual(self._calls(orchestrator), ["prepare_network_faults", "wait"])

    def test_kill_waits_for_the_replaced_instances_on_clean(self):
        orchestrator = generic_orchestrator()
        orchestrator.get_instances.return_value = [running("ad-0")]
        treatment = KillTreatment(params={**SELECTOR, "amount_to_kill": 1}, name="k", orchestrator=orchestrator)
        treatment.inject()
        self.assertEqual(self._calls(orchestrator), ["kill_instance"])
        treatment.clean()
        self.assertEqual(self._calls(orchestrator), ["kill_instance", "wait"])

    def test_the_security_context_waits_for_its_rollout(self):
        orchestrator = mock.Mock(spec=KubernetesOrchestrator)
        orchestrator.apply_security_context_to_deployment.return_value = (200, None)
        params = {**SELECTOR, "capabilities": {"add": ["NET_ADMIN"]}}
        treatment = KubernetesApplySecurityContextTreatment(params=params, name="s", orchestrator=orchestrator)
        treatment.inject()
        self.assertEqual(self._calls(orchestrator), ["apply_security_context_to_deployment", "wait"])

    def test_a_rollout_that_does_not_finish_becomes_a_message(self):
        orchestrator = generic_orchestrator()
        orchestrator.wait_for_rollout.side_effect = OrchestratorException(message="Deployment ad did not roll out")
        treatment = DeploymentImageTreatment(params={**SELECTOR, "image": "ad:2"}, name="t", orchestrator=orchestrator)
        treatment.inject()
        self.assertEqual(treatment.messages, ["Deployment ad did not roll out"])


class KubernetesOrchestratorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.orchestrator = KubernetesOrchestrator.__new__(KubernetesOrchestrator)
        self.apps = mock.Mock()
        self.core = mock.Mock()
        self.custom = mock.Mock()
        self.orchestrator.api_client = self.apps
        self.orchestrator.kube_client = self.core
        self.orchestrator.custom_client = self.custom
        self.autoscaling = mock.Mock()
        self.orchestrator.autoscaling_client = self.autoscaling
        self.autoscaling.list_namespaced_horizontal_pod_autoscaler.return_value = client.V2HorizontalPodAutoscalerList(
            items=[]
        )
        self.orchestrator.steering_controller = SteeringController(self.apps, mock.MagicMock())

    def _deployment(self, *containers: str) -> client.V1Deployment:
        found = deployment(*containers)
        self.apps.list_namespaced_deployment.return_value = client.V1DeploymentList(items=[found])
        return found

    @mock.patch.object(KubernetesOrchestrator, "_wait_until_rollout_done")
    def test_the_sidecar_is_added_once_without_waiting(self, wait):
        found = self._deployment("ad")
        self.orchestrator.prepare_network_faults(WORKLOAD)
        self.assertEqual([c.name for c in containers(found)], ["ad", SIDECAR_CONTAINER_NAME])

        self._deployment("ad", SIDECAR_CONTAINER_NAME)
        self.orchestrator.prepare_network_faults(WORKLOAD)
        self.assertEqual(self.apps.patch_namespaced_deployment.call_count, 1)
        wait.assert_not_called()

    def test_pods_are_instances(self):
        self.core.list_namespaced_pod.return_value = client.V1PodList(
            items=[
                client.V1Pod(
                    metadata=client.V1ObjectMeta(name="ad-0", namespace="sue"),
                    status=client.V1PodStatus(phase="Running"),
                )
            ]
        )
        self.assertEqual(
            self.orchestrator.get_instances(WORKLOAD),
            [WorkloadInstance(name="ad-0", namespace="sue", state="Running", running=True)],
        )
        self.core.list_namespaced_pod.assert_called_once_with("sue", label_selector="app.kubernetes.io/name=ad")

    def _pods_with_containers(self, restarts: Dict[str, int]) -> None:
        self.core.list_namespaced_pod.return_value = client.V1PodList(
            items=[
                client.V1Pod(
                    metadata=client.V1ObjectMeta(name="collector-0", namespace="sue"),
                    spec=client.V1PodSpec(containers=[client.V1Container(name=name) for name in restarts]),
                    status=client.V1PodStatus(
                        container_statuses=[
                            client.V1ContainerStatus(name=name, restart_count=count, image="", image_id="", ready=True)
                            for name, count in restarts.items()
                        ]
                    ),
                )
            ]
        )
        self.core.read_namespaced_pod_log.side_effect = lambda pod, namespace, container, previous, **_: (
            f"{container} {'previous' if previous else 'current'}"
        )

    def test_logs_are_read_from_every_container_with_timestamps(self):
        self._pods_with_containers({"otel": 0, "sidecar": 0})
        logs = self.orchestrator.get_logs(WORKLOAD, tail_lines=100)
        self.assertEqual(
            logs,
            [
                ContainerLog(
                    instance="collector-0", namespace="sue", container="otel", previous=False, text="otel current"
                ),
                ContainerLog(
                    instance="collector-0", namespace="sue", container="sidecar", previous=False, text="sidecar current"
                ),
            ],
        )
        self.assertEqual(
            self.core.read_namespaced_pod_log.call_args.kwargs,
            {"container": "sidecar", "previous": False, "tail_lines": 100, "timestamps": True},
        )

    def test_a_restarted_container_gets_its_previous_log_first(self):
        self._pods_with_containers({"otel": 2, "sidecar": 0})
        logs = self.orchestrator.get_logs(WORKLOAD, container="otel")
        self.assertEqual(
            [(log.container, log.previous, log.text) for log in logs],
            [
                ("otel", True, "otel previous"),
                ("otel", False, "otel current"),
            ],
        )

    def test_logs_of_a_container_the_pods_lack_are_not_found(self):
        self._pods_with_containers({"otel": 0})
        with self.assertRaises(OrchestratorResourceNotFoundException):
            self.orchestrator.get_logs(WORKLOAD, container="other")
        self.core.read_namespaced_pod_log.assert_not_called()

    def test_environment_variables_are_read_from_the_main_container(self):
        found = self._deployment("ad", SIDECAR_CONTAINER_NAME)
        containers(found)[0].env = [client.V1EnvVar(name="OTEL_METRIC_EXPORT_INTERVAL", value="5000")]
        self.assertEqual(self.orchestrator.get_environment_variable(WORKLOAD, "OTEL_METRIC_EXPORT_INTERVAL"), "5000")
        self.assertIsNone(self.orchestrator.get_environment_variable(WORKLOAD, "OTHER"))

        self.orchestrator.set_environment_variable(WORKLOAD, "OTEL_METRIC_EXPORT_INTERVAL", "1000")
        patched = self.apps.patch_namespaced_deployment.call_args.kwargs["body"]
        self.assertEqual(patched.spec.template.spec.containers[0].env[0].value, "1000")

    def test_images_are_read_from_the_main_container_or_a_named_one(self):
        found = self._deployment("ad", SIDECAR_CONTAINER_NAME)
        containers(found)[0].image = "ad:1"
        containers(found)[1].image = "steering:1"
        self.assertEqual(self.orchestrator.get_image(WORKLOAD), "ad:1")
        self.assertEqual(self.orchestrator.get_image(WORKLOAD, SIDECAR_CONTAINER_NAME), "steering:1")
        with self.assertRaises(OrchestratorResourceNotFoundException):
            self.orchestrator.get_image(WORKLOAD, "other")

    @mock.patch.object(KubernetesOrchestrator, "_wait_until_rollout_done")
    def test_changes_return_right_away_and_wait_for_rollout_waits(self, wait):
        found = self._deployment("ad")
        self.orchestrator.scale(WORKLOAD, 3)
        self.apps.patch_namespaced_deployment_scale.assert_called_once_with(
            name="ad", namespace="sue", body={"spec": {"replicas": 3}}
        )
        self.orchestrator.set_resources(WORKLOAD, ContainerResources(limits={"cpu": "1"}))
        self.orchestrator.set_image(WORKLOAD, "ad:2")
        self.assertEqual(self.apps.patch_namespaced_deployment.call_count, 2)
        wait.assert_not_called()
        self.orchestrator.wait_for_rollout(WORKLOAD, "scaling the shop")
        wait.assert_called_once_with(found, "scaling the shop")

    @mock.patch.object(KubernetesOrchestrator, "_wait_until_rollout_done")
    def test_setting_an_image_patches_only_that_container(self, wait):
        self._deployment("ad", SIDECAR_CONTAINER_NAME)
        self.orchestrator.set_image(WORKLOAD, "ad:2")
        self.apps.patch_namespaced_deployment.assert_called_once_with(
            name="ad",
            namespace="sue",
            body={"spec": {"template": {"spec": {"containers": [{"name": "ad", "image": "ad:2"}]}}}},
        )
        wait.assert_not_called()

    def test_resources_are_read_from_the_main_container_or_a_named_one(self):
        found = self._deployment("ad", SIDECAR_CONTAINER_NAME)
        containers(found)[0].resources = client.V1ResourceRequirements(
            requests={"cpu": "100m"}, limits={"memory": "256Mi"}
        )
        self.assertEqual(
            self.orchestrator.get_resources(WORKLOAD), ContainerResources({"cpu": "100m"}, {"memory": "256Mi"})
        )
        self.assertEqual(self.orchestrator.get_resources(WORKLOAD, SIDECAR_CONTAINER_NAME), ContainerResources())
        with self.assertRaises(OrchestratorResourceNotFoundException):
            self.orchestrator.get_resources(WORKLOAD, "other")

    @mock.patch.object(KubernetesOrchestrator, "_wait_until_rollout_done")
    def test_setting_resources_removes_the_ones_left_out(self, wait):
        found = self._deployment("ad", SIDECAR_CONTAINER_NAME)
        containers(found)[0].resources = client.V1ResourceRequirements(
            requests={"cpu": "100m", "memory": "128Mi"}, limits={"memory": "256Mi"}
        )
        self.orchestrator.set_resources(WORKLOAD, ContainerResources(requests={"cpu": "1"}, limits={"cpu": "2"}))
        resources = {"requests": {"memory": None, "cpu": "1"}, "limits": {"memory": None, "cpu": "2"}}
        self.apps.patch_namespaced_deployment.assert_called_once_with(
            name="ad",
            namespace="sue",
            body={"spec": {"template": {"spec": {"containers": [{"name": "ad", "resources": resources}]}}}},
        )
        wait.assert_not_called()

    @mock.patch.object(KubernetesOrchestrator, "_wait_until_rollout_done")
    def test_setting_no_resources_on_a_container_without_any_changes_nothing(self, wait):
        self._deployment("ad")
        self.orchestrator.set_resources(WORKLOAD, ContainerResources())
        self.apps.patch_namespaced_deployment.assert_not_called()
        wait.assert_not_called()

    def _pod(
        self,
        name: str,
        limits: dict,
        applied: Optional[dict] = None,
        phase: str = "Running",
        condition: Optional[client.V1PodCondition] = None,
    ) -> client.V1Pod:
        """A pod of the ad deployment whose container ad has these CPU limits in its spec, and applied in its status"""
        return client.V1Pod(
            metadata=client.V1ObjectMeta(name=name, namespace="sue"),
            spec=client.V1PodSpec(
                containers=[client.V1Container(name="ad", resources=client.V1ResourceRequirements(limits=limits))]
            ),
            status=client.V1PodStatus(
                phase=phase,
                conditions=[condition] if condition else None,
                container_statuses=[
                    client.V1ContainerStatus(
                        name="ad",
                        image="ad:1",
                        image_id="",
                        ready=True,
                        restart_count=0,
                        resources=client.V1ResourceRequirements(limits=applied if applied is not None else limits),
                    )
                ],
            ),
        )

    def _pods(self, *pods: client.V1Pod) -> None:
        self.core.list_namespaced_pod.return_value = client.V1PodList(items=list(pods))

    def test_running_pods_are_resized_in_place_unless_they_have_the_resources(self):
        self._deployment("ad")
        self._pods(
            self._pod("ad-0", {"cpu": "500m"}),
            self._pod("ad-1", {"cpu": "1"}),
            self._pod("ad-2", {"cpu": "500m"}, phase="Pending"),
        )
        resized = self.orchestrator.resize_instances(WORKLOAD, ContainerResources(limits={"cpu": "1000m"}))
        self.assertEqual(resized, 1)
        self.core.patch_namespaced_pod_resize.assert_called_once_with(
            name="ad-0",
            namespace="sue",
            body={"spec": {"containers": [{"name": "ad", "resources": {"limits": {"cpu": "1000m"}}}]}},
        )
        self.apps.patch_namespaced_deployment.assert_not_called()

    def test_a_rejected_resize_names_the_pod(self):
        self._deployment("ad")
        self._pods(self._pod("ad-0", {"cpu": "500m"}))
        self.core.patch_namespaced_pod_resize.side_effect = ApiException(status=422, reason="QoS class may not change")
        with self.assertRaises(OrchestratorException) as raised:
            self.orchestrator.resize_instances(WORKLOAD, ContainerResources(limits={"cpu": "1"}))
        self.assertIn("Error while resizing pod ad-0", str(raised.exception.message))

    @mock.patch("oxn.orchestration.kubernetes_orchestrator.time.sleep")
    def test_waiting_for_a_resize_ends_when_the_status_has_the_resources(self, sleep):
        self._deployment("ad")
        in_progress = client.V1PodCondition(type="PodResizeInProgress", status="True")
        self.core.list_namespaced_pod.side_effect = [
            client.V1PodList(items=[self._pod("ad-0", {"cpu": "1"}, applied={"cpu": "500m"})]),
            client.V1PodList(items=[self._pod("ad-0", {"cpu": "1"}, condition=in_progress)]),
            client.V1PodList(items=[self._pod("ad-0", {"cpu": "1"}, applied={"cpu": "1000m"})]),
        ]
        self.orchestrator.wait_for_resize(WORKLOAD, "a test")
        self.assertEqual(sleep.call_count, 2)

    @mock.patch("oxn.orchestration.kubernetes_orchestrator.time.sleep")
    def test_an_infeasible_resize_fails_right_away(self, sleep):
        self._deployment("ad")
        infeasible = client.V1PodCondition(
            type="PodResizePending", status="True", reason="Infeasible", message="Node didn't have enough capacity"
        )
        self._pods(self._pod("ad-0", {"cpu": "64"}, applied={"cpu": "1"}, condition=infeasible))
        with self.assertRaises(OrchestratorException) as raised:
            self.orchestrator.wait_for_resize(WORKLOAD, "a test")
        self.assertIn("Node didn't have enough capacity", str(raised.exception.message))
        sleep.assert_not_called()

    def test_setting_the_same_quantities_changes_nothing(self):
        found = self._deployment("ad")
        containers(found)[0].resources = client.V1ResourceRequirements(limits={"cpu": "1", "memory": "1Gi"})
        self.orchestrator.set_resources(WORKLOAD, ContainerResources(limits={"cpu": "1000m", "memory": "1024Mi"}))
        self.apps.patch_namespaced_deployment.assert_not_called()

    def _autoscalers(self, *autoscalers: client.V2HorizontalPodAutoscaler) -> None:
        self.autoscaling.list_namespaced_horizontal_pod_autoscaler.return_value = client.V2HorizontalPodAutoscalerList(
            items=list(autoscalers)
        )

    def test_an_autoscaler_is_created_then_replaced_and_read_back(self):
        self._deployment("ad")
        self.assertIsNone(self.orchestrator.get_autoscaler(WORKLOAD))
        settings = AutoscalerSettings(min_replicas=1, max_replicas=3, cpu_utilization=70, scale_down_stabilization=30)
        self.orchestrator.set_autoscaler(WORKLOAD, settings)
        namespace, body = self.autoscaling.create_namespaced_horizontal_pod_autoscaler.call_args.args
        self.assertEqual((namespace, body.metadata.name, body.metadata.labels), ("sue", "ad", MANAGED_BY))
        self.assertEqual((body.spec.scale_target_ref.kind, body.spec.scale_target_ref.name), ("Deployment", "ad"))
        self.assertEqual((body.spec.min_replicas, body.spec.max_replicas), (1, 3))
        self.assertEqual(body.spec.metrics[0].resource.target.average_utilization, 70)
        self.assertEqual(body.spec.behavior.scale_down.stabilization_window_seconds, 30)

        self._autoscalers(body)
        self.assertEqual(self.orchestrator.get_autoscaler(WORKLOAD), settings)
        self.orchestrator.set_autoscaler(WORKLOAD, AutoscalerSettings(1, 2, 70))
        name, namespace, replaced = self.autoscaling.replace_namespaced_horizontal_pod_autoscaler.call_args.args
        self.assertEqual((name, namespace, replaced.spec.max_replicas, replaced.spec.behavior), ("ad", "sue", 2, None))
        self.assertEqual(self.autoscaling.create_namespaced_horizontal_pod_autoscaler.call_count, 1)

    def test_an_autoscaler_of_someone_else_is_neither_replaced_nor_removed(self):
        self._deployment("ad")
        other = client.V2HorizontalPodAutoscaler(
            metadata=client.V1ObjectMeta(name="ad-keda", namespace="sue"),
            spec=client.V2HorizontalPodAutoscalerSpec(
                scale_target_ref=client.V2CrossVersionObjectReference(kind="Deployment", name="ad"), max_replicas=5
            ),
        )
        self._autoscalers(other)
        self.assertEqual(self.orchestrator.get_autoscaler(WORKLOAD), AutoscalerSettings(1, 5, None, None))
        with self.assertRaises(OrchestratorException):
            self.orchestrator.set_autoscaler(WORKLOAD, AutoscalerSettings(1, 3, 70))
        self.orchestrator.remove_autoscaler(WORKLOAD)
        self.autoscaling.delete_namespaced_horizontal_pod_autoscaler.assert_not_called()

    def test_removing_deletes_only_the_autoscaler_oxn_created(self):
        self._deployment("ad")
        self.orchestrator.remove_autoscaler(WORKLOAD)
        self.autoscaling.delete_namespaced_horizontal_pod_autoscaler.assert_not_called()
        self.orchestrator.set_autoscaler(WORKLOAD, AutoscalerSettings(1, 3, 70))
        self._autoscalers(self.autoscaling.create_namespaced_horizontal_pod_autoscaler.call_args.args[1])
        self.orchestrator.remove_autoscaler(WORKLOAD)
        self.autoscaling.delete_namespaced_horizontal_pod_autoscaler.assert_called_once_with("ad", "sue")

    def test_a_rollout_is_done_when_every_replica_runs_the_new_template(self):
        def status(generation=2, observed=2, replicas=2, updated=2, available=2):
            return client.V1Deployment(
                metadata=client.V1ObjectMeta(name="ad", namespace="sue", generation=generation),
                spec=client.V1DeploymentSpec(
                    replicas=2, selector=client.V1LabelSelector(), template=client.V1PodTemplateSpec()
                ),
                status=client.V1DeploymentStatus(
                    observed_generation=observed,
                    replicas=replicas,
                    updated_replicas=updated,
                    available_replicas=available,
                ),
            )

        for kwargs, done in (
            ({}, True),
            ({"observed": 1}, False),
            ({"updated": 1}, False),
            ({"replicas": 3}, False),
            ({"available": 1}, False),
        ):
            self.apps.read_namespaced_deployment_status.return_value = status(**kwargs)
            with self.subTest(**kwargs):
                self.assertIs(self.orchestrator.is_rollout_done(deployment("ad")), done)

    @mock.patch("oxn.orchestration.kubernetes_orchestrator.time")
    def test_a_rollout_that_does_not_finish_fails(self, time):
        time.monotonic.side_effect = [0, 100, 400]
        with mock.patch.object(KubernetesOrchestrator, "is_rollout_done", return_value=False):
            with self.assertRaises(OrchestratorException) as raised:
                self.orchestrator._wait_until_rollout_done(deployment("ad"), "changing the image")
        self.assertIn("did not roll out", str(raised.exception.message))
        time.sleep.assert_called_once_with(2)

    def test_manifests_are_deployed_by_kind_and_replaced_if_they_exist(self):
        manifest = "kind: Service\nmetadata: {name: locust-master, namespace: sue}\n"
        self.core.create_namespaced_service.side_effect = [ApiException(reason="already exists"), "created"]
        self.assertEqual(self.orchestrator.deploy_yaml(manifest), "created")
        self.core.delete_namespaced_service.assert_called_once_with(name="locust-master", namespace="sue")
        self.orchestrator.delete_yaml(manifest.replace("Service", "ConfigMap"))
        self.core.delete_namespaced_config_map.assert_called_once_with(name="locust-master", namespace="sue")
        with self.assertRaises(OrchestratorException):
            self.orchestrator.deploy_yaml(manifest.replace("Service", "Secret"))

    def test_service_monitors_are_custom_objects(self):
        manifest = "kind: ServiceMonitor\nmetadata: {name: locust-master, namespace: oxn-loadgen}\n"
        self.orchestrator.deploy_yaml(manifest)
        kwargs = self.custom.create_namespaced_custom_object.call_args.kwargs
        self.assertEqual(
            (kwargs["group"], kwargs["version"], kwargs["plural"], kwargs["namespace"]),
            ("monitoring.coreos.com", "v1", "servicemonitors", "oxn-loadgen"),
        )
        self.orchestrator.delete_yaml(manifest)
        self.assertEqual(self.custom.delete_namespaced_custom_object.call_args.kwargs["name"], "locust-master")

    def test_service_monitor_labels_come_from_the_prometheus_of_the_target(self):
        self.orchestrator.experiment_config = validate_syntax(yaml.safe_load(kubernetes_experiment))
        self.core.read_namespaced_service.return_value = client.V1Service(
            spec=client.V1ServiceSpec(selector={"operator.prometheus.io/name": "main"})
        )
        self.custom.get_namespaced_custom_object.return_value = {
            "spec": {"serviceMonitorSelector": {"matchLabels": {"release": "kube-prometheus"}}}
        }
        self.assertEqual(self.orchestrator.get_service_monitor_labels("oxn"), {"release": "kube-prometheus"})
        self.core.read_namespaced_service.assert_called_with(
            "kube-prometheus-kube-prome-prometheus", "oxn-external-monitoring"
        )
        self.assertEqual(self.custom.get_namespaced_custom_object.call_args.args[-1], "main")
        # a Prometheus without the operator
        self.core.read_namespaced_service.return_value = client.V1Service(spec=client.V1ServiceSpec(selector={}))
        self.assertIsNone(self.orchestrator.get_service_monitor_labels("oxn"))

    def test_a_missing_namespace_is_created_and_an_existing_one_left_alone(self):
        self.orchestrator.ensure_namespace("oxn-loadgen")
        self.core.create_namespace.assert_not_called()
        self.core.read_namespace.side_effect = ApiException(status=404)
        self.orchestrator.ensure_namespace("oxn-loadgen")
        self.assertEqual(self.core.create_namespace.call_args.args[0].metadata.name, "oxn-loadgen")

    @mock.patch.object(KubernetesOrchestrator, "restart")
    def test_scrape_values_are_written_to_the_configmap(self, restart):
        prometheus_config = {
            "global": {"scrape_interval": "15s", "evaluation_interval": "15s", "scrape_timeout": "10s"}
        }
        self.core.read_namespaced_config_map.return_value = client.V1ConfigMap(
            metadata=client.V1ObjectMeta(name="prometheus"), data={"prometheus.yml": yaml.dump(prometheus_config)}
        )
        self.assertEqual(self.orchestrator.get_prometheus_scrape_values(), ("15s", "15s", "10s"))
        self.orchestrator.set_prometheus_scrape_values("5s", "5s", "3s")
        written = self.core.patch_namespaced_config_map.call_args.kwargs["body"].data["prometheus.yml"]
        self.assertEqual(yaml.safe_load(written)["global"]["scrape_interval"], "5s")
        restart.assert_called_once_with(PROMETHEUS)
