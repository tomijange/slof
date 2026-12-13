"""
Purpose: Runs experiments on Kubernetes.
Functionality: Implements oxn.models.orchestrator.Orchestrator with the Kubernetes API: a workload is a deployment,
    its instances are pods, the SUE's Prometheus and collector are configured through ConfigMaps. Network faults go
    through the steering sidecar, see oxn.steering.steering_controller.SteeringController. Methods that take
    V1Deployment and V1Pod objects are Kubernetes only, for treatments based on oxn.treatments.kubernetes.
Connection: Created by the engine for experiment.orchestrator: kubernetes.
"""

import hashlib
import logging
import time
from functools import partial
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests
import yaml
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from kubernetes.client.models.v1_deployment import V1Deployment
from kubernetes.client.models.v1_pod import V1Pod
from kubernetes.utils import parse_quantity
from urllib3.util import Retry

from oxn.common.errors import OrchestratorException, OrchestratorResourceNotFoundException, OxnException
from oxn.common.log import log_exception
from oxn.common.settings import JAEGER_PORT, PROMETHEUS_PORT
from oxn.models.experiment_spec import ExperimentSpec, ServiceReference, Services
from oxn.models.orchestrator import Orchestrator
from oxn.models.workload import (
    AutoscalerSettings,
    ContainerLog,
    ContainerResources,
    WorkloadInstance,
    WorkloadSelector,
)
from oxn.orchestration.cluster_proxy import ClusterProxy
from oxn.orchestration.deployment import Deployment
from oxn.orchestration.kubernetes_objects import name_and_namespace, pod_containers, pod_selector
from oxn.steering.steering_controller import SteeringController

logger = logging.getLogger(__name__)

SUE_NAMESPACE = "system-under-evaluation"
PROMETHEUS_CONFIGMAP = "prometheus"
PROMETHEUS = WorkloadSelector(namespace=SUE_NAMESPACE, label_selector="app.kubernetes.io/name", label="prometheus")
"""The SUE's Prometheus, whose ConfigMap the scrape values are written to"""
PROMETHEUS_CONFIG_KEY = "prometheus.yml"
OTEL_COLLECTOR_CONFIGMAP = "otel-collector"
OTEL_COLLECTOR_CONFIG_KEY = "relay"
OTEL_COLLECTOR = WorkloadSelector(
    namespace=SUE_NAMESPACE, label_selector="app.kubernetes.io/name", label="opentelemetry-collector"
)
"""The SUE's OpenTelemetry collector, whose ConfigMap the sampling values are written to"""


MANAGED_BY = {"app.kubernetes.io/managed-by": "oxn"}
"""The label of objects oxn creates, such as the HorizontalPodAutoscalers of set_autoscaler"""

RELOADER_CONTAINER = "slof-config-reloader"
"""The ephemeral container watch_config_file adds to a pod, which signals its process when its config changes"""
RELOADER_IMAGE = "busybox:1.37"
RELOADER_MOUNT = "/slof-config"
RELOADER_SCRIPT = """\
f="$CONFIG_FILE"
if [ ! -f "$f" ]; then
  echo "missing $f"
  exit 1
fi
last=$(md5sum "$f" | cut -d " " -f 1)
echo "watching $last"
while true; do
  sleep 1
  now=$(md5sum "$f" | cut -d " " -f 1)
  if [ -n "$now" ] && [ "$now" != "$last" ]; then
    if kill -HUP 1; then echo "reloaded $now"; else echo "failed $now"; fi
    last=$now
  fi
done
"""
"""Prints the MD5 sum of the file it watches, then that of every text it made PID 1 reload, or that the file is missing
and stops. With targetContainerName, the ephemeral container shares the PID namespace of the container, whose main
process is PID 1 there"""


CONFIG_SETTLE_SECONDS = 5
"""How long a process has to keep running after it reloaded its config, for wait_for_config_reload"""


def config_digest(text: str) -> str:
    """The MD5 sum of a config text as md5sum prints it for the file Kubernetes writes from a ConfigMap"""
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def config_map_path(volume: client.V1ConfigMapVolumeSource, key: str) -> Optional[str]:
    """
    The path of the file of a key in a ConfigMap volume, None if the volume leaves the key out

    Without items, every key is a file of its name. With items, only the keys listed are, at their path, as the
    OpenTelemetry collector chart mounts key relay as relay.yaml
    """
    if not volume.items:
        return key
    return next((item.path for item in volume.items if item.key == key), None)


def reloader_state(log: str) -> Optional[Tuple[str, str]]:
    """
    The last state the reloader printed, None before the first: (watching, reloaded or failed, MD5 sum), or (missing,
    the path it did not find)
    """
    for line in reversed(log.splitlines()):
        parts = line.split()
        if len(parts) == 2 and parts[0] in ("watching", "reloaded", "failed", "missing"):
            return parts[0], parts[1]
    return None


SERVICE_MONITOR = {"group": "monitoring.coreos.com", "version": "v1", "plural": "servicemonitors"}
"""The API of the ServiceMonitors of the Prometheus operator"""


def _resources_patch(
    current: Optional[client.V1ResourceRequirements], resources: ContainerResources
) -> Dict[str, Dict[str, Optional[str]]]:
    """
    The resources of a strategic merge patch that gives a container exactly these requests and limits, empty if it
    has them already

    A strategic merge patch merges the requests and limits maps, so null removes what the new ones leave out. Values
    that are the same quantity, such as 1 and 1000m CPU, count as unchanged.
    """
    current = current or client.V1ResourceRequirements()
    patch: Dict[str, Dict[str, Optional[str]]] = {}
    for kind, before, after in (
        ("requests", current.requests or {}, resources.requests),
        ("limits", current.limits or {}, resources.limits),
    ):
        if _same_quantities(before, after):
            continue
        values: Dict[str, Optional[str]] = {name: None for name in before if name not in after}
        values.update(after)
        patch[kind] = values
    return patch


def _same_quantities(first: Dict[str, str], second: Dict[str, str]) -> bool:
    """True if two maps of resources hold the same quantities, such as 1 and 1000m CPU"""
    if set(first) != set(second):
        return False
    try:
        return all(parse_quantity(first[name]) == parse_quantity(second[name]) for name in first)
    except ValueError:
        return first == second


RESIZE_CONDITIONS = ("PodResizePending", "PodResizeInProgress")
"""Conditions a pod has while the kubelet has not applied its new resources yet"""


class KubernetesOrchestrator(Orchestrator):
    def __init__(self, experiment_config: ExperimentSpec):
        logger.info("Initializing Kubernetes orchestrator")
        self.experiment_config = experiment_config
        config.load_kube_config()
        self.kube_client = client.CoreV1Api()
        self.api_client = client.AppsV1Api()
        self.custom_client = client.CustomObjectsApi()
        self.autoscaling_client = client.AutoscalingV2Api()
        self.cluster_proxy = ClusterProxy()
        """HTTP access to pods and services, which are not routable from outside the cluster"""
        self.required_services = self.experiment_config.experiment.sue.required
        """The services ready() checks by default"""

        self.steering_controller = SteeringController(api_client=self.api_client, cluster_proxy=self.cluster_proxy)
        """Applies network faults through the steering sidecar"""

        self.deployment = Deployment.from_experiment_spec(self.experiment_config)
        """Deployment of the SUE, None if the spec expects an already running SUE"""

    def _check_required_services(self, required_services: List[ServiceReference]) -> bool:
        """Raise an OxnException unless every service exists"""
        for service in required_services:
            service_name = service.name
            namespace = service.namespace
            try:
                self.kube_client.read_namespaced_service(service_name, namespace)
                logger.debug(f"Service {service_name} in namespace {namespace} is running")
            except ApiException as e:
                raise OxnException(
                    message=f"Service {service_name} in namespace {namespace} is not running but set as a required service",
                    explanation=str(e),
                )
        logger.info(f"All {len(required_services)} required services are running")
        return True

    def orchestrate(self):
        if self.deployment is None:
            logger.info("No deployment in experiment spec, expecting the SUE to be running already")
            return
        self.deployment.deploy()

    def ready(self, expected_services: List[ServiceReference] | None = None, timeout: float = 120) -> bool:
        if expected_services is None:
            expected_services = self.required_services
        return self._check_required_services(expected_services)

    def teardown(self):
        if self.deployment is None:
            logger.info("No deployment in experiment spec, leaving the SUE running")
            return
        self.deployment.teardown()

    def apply_security_context_to_deployment(
        self, label_selector: str, label: str, namespace: str, capabilities: dict
    ) -> Tuple[int, str]:
        """
        Apply a security context to a deployment

        Args:
            label_selector: The label key that selects the deployment
            label: The value of the label
            namespace: The namespace of the deployment
            capabilities: The Linux capabilities, applied to every container

        Returns:
            0 and "Success", or 1 and the error

        """
        try:
            deployment = self.get_deployment(namespace, label_selector, label)
            name, namespace = name_and_namespace(deployment)
            containers = [
                {"name": container.name, "securityContext": {"capabilities": capabilities}}
                for container in pod_containers(deployment)
            ]
            patch_body = {"spec": {"template": {"spec": {"containers": containers}}}}

            logger.debug(f"Patching deployment {name} with {patch_body}")
            if not self.api_client.patch_namespaced_deployment(name=name, namespace=namespace, body=patch_body):
                message = f"Failed to apply security context to deployment '{name}' in namespace '{namespace}'."
                logger.error(message)
                return 1, message
            return 0, "Success"

        except Exception as e:
            log_exception(logger, e, "Failed to apply the security context")
            return 1, str(e)

    def get_address_for_service(self, namespace: str, name: str) -> str:
        """
        Get the cluster IP of a service, or the IP of its first pod for a headless service

        Args:
            namespace: The namespace of the service
            name: The name of the service

        Returns:
            The address of the service

        """

        service = self.kube_client.read_namespaced_service(namespace=namespace, name=name)
        if not service:
            raise OrchestratorResourceNotFoundException(
                message=f"No service found for service {name}",
                explanation="No service found for the given service",
            )
        cluster_ip = service.spec.cluster_ip if service.spec else None

        if cluster_ip is None or cluster_ip == "None":
            logger.info(
                f"Service {name} in namespace {namespace} has no cluster IP. Falling back to pod IP by selecting first pod and receiving its IP"
            )
            labels = (service.metadata.labels if service.metadata else None) or {}
            name_label = labels.get("app.kubernetes.io/name")
            if name_label is None:
                raise OrchestratorResourceNotFoundException(
                    message=f"No address found for service {name}",
                    explanation="The service has no cluster IP and no app.kubernetes.io/name label to find its pods",
                )
            pods = self.kube_client.list_namespaced_pod(
                namespace=namespace, label_selector=f"app.kubernetes.io/name={name_label}"
            )
            if not pods.items:
                raise OrchestratorResourceNotFoundException(
                    message=f"No pods found for service {name}",
                    explanation="No pods found for the given service",
                )
            first_pod = pods.items[0]
            cluster_ip = first_pod.status.pod_ip if first_pod.status else None

        if cluster_ip is None:
            raise OrchestratorResourceNotFoundException(
                message=f"No address found for service {name}",
                explanation="Neither the service nor its first pod has an IP",
            )
        return cluster_ip

    def get_jaeger_url(self, internal: bool = False) -> str:
        return self._service_url(self.get_jaeger_service(), JAEGER_PORT, internal)

    def get_jaeger_service(self):
        """
        Get the Jaeger service from the experiment spec

        Returns:
            The name and namespace of the Jaeger service

        """
        return self._services().jaeger

    def _services(self) -> Services:
        services = self.experiment_config.experiment.services
        if services is None:
            raise OrchestratorException(
                message="The spec has no experiment.services",
                explanation="Prometheus and Jaeger are found through experiment.services",
            )
        return services

    def get_prometheus_url(self, target: str, internal: bool = False) -> str:
        return self._service_url(self.get_prometheus_service(target), PROMETHEUS_PORT, internal)

    def http_session(self, max_retries: Optional[Retry] = None) -> requests.Session:
        return self.cluster_proxy.session(max_retries=max_retries)

    def _service_url(self, service: ServiceReference, port: int, internal: bool) -> str:
        """The cluster DNS name of a service inside the cluster, else its url through the API server proxy"""
        if internal:
            return f"http://{service.name}.{service.namespace}:{port}/"
        return self.cluster_proxy.service_url(service.namespace, service.name, port)

    def get_grafana_service(self) -> ServiceReference:
        """The Grafana service of the spec, which the live dashboards are published to"""
        grafana = self._services().grafana
        if grafana is None:
            raise OrchestratorException(
                message="The spec has no experiment.services.grafana",
                explanation="--dashboard publishes to the Grafana named there, "
                "for oxn setup {name: kube-prometheus-grafana, namespace: oxn-external-monitoring}",
            )
        return grafana

    def get_service_monitor_labels(self, target: str) -> Optional[Dict[str, str]]:
        """
        The labels a ServiceMonitor needs, so that the Prometheus of a target scrapes it

        Read from the serviceMonitorSelector of the Prometheus resource behind the target's service. None if no
        Prometheus operator manages that Prometheus.
        """
        service = self.get_prometheus_service(target)
        try:
            found = self.kube_client.read_namespaced_service(service.name, service.namespace)
            name = ((found.spec.selector if found.spec else None) or {}).get("operator.prometheus.io/name")
            if name is None:
                return None
            prometheus = self.custom_client.get_namespaced_custom_object(
                "monitoring.coreos.com", "v1", service.namespace, "prometheuses", name
            )
        except ApiException as e:
            logger.debug(f"No Prometheus resource for target {target}: {e.status}")
            return None
        if not isinstance(prometheus, dict):
            return None
        selector = (prometheus.get("spec") or {}).get("serviceMonitorSelector") or {}
        return dict(selector.get("matchLabels") or {})

    def ensure_namespace(self, name: str) -> None:
        """Create a namespace unless it exists. It is left in place afterwards"""
        try:
            self.kube_client.read_namespace(name)
        except ApiException as e:
            if e.status != 404:
                raise OrchestratorException(message=f"Error while reading namespace {name}", explanation=str(e))
            logger.info(f"Creating namespace {name}")
            self.kube_client.create_namespace(client.V1Namespace(metadata=client.V1ObjectMeta(name=name)))

    def get_prometheus_service(self, target):
        """
        Get the Prometheus service of a target from the experiment spec

        Returns:
            The name and namespace of the Prometheus service

        """
        for prometheus_config in self._services().prometheus:
            if prometheus_config.target == target:
                return prometheus_config

        raise OrchestratorException(
            message=f"No Prometheus configuration found for target {target}",
            explanation="No Prometheus configuration found for the given target",
        )

    # Workloads, see Orchestrator

    def get_instances(self, workload: WorkloadSelector) -> List[WorkloadInstance]:
        instances = []
        for pod in self.get_pods(workload.namespace, workload.label_selector, workload.label):
            name, namespace = name_and_namespace(pod)
            phase = (pod.status.phase if pod.status else None) or "Unknown"
            instances.append(WorkloadInstance(name=name, namespace=namespace, state=phase, running=phase == "Running"))
        return instances

    def get_logs(
        self, workload: WorkloadSelector, container: Optional[str] = None, tail_lines: Optional[int] = None
    ) -> List[ContainerLog]:
        # any pod with the label, so a DaemonSet or StatefulSet such as the collector works as well as a deployment
        logs = []
        for pod in self.get_pods(workload.namespace, workload.label_selector, workload.label):
            name, namespace = name_and_namespace(pod)
            names = [c.name for c in pod.spec.containers] if pod.spec else []
            if container is not None:
                if container not in names:
                    raise OrchestratorResourceNotFoundException(
                        message=f"Pod {name} with {workload} has no container {container}",
                        explanation=f"Its containers are {', '.join(names)}",
                    )
                names = [container]
            restarted = {
                status.name
                for status in (pod.status.container_statuses if pod.status else None) or []
                if status.restart_count
            }
            for each in names:
                for previous in (True, False) if each in restarted else (False,):
                    text = self.kube_client.read_namespaced_pod_log(
                        name,
                        namespace,
                        container=each,
                        previous=previous,
                        tail_lines=tail_lines,
                        timestamps=True,
                    )
                    logs.append(
                        ContainerLog(instance=name, namespace=namespace, container=each, previous=previous, text=text)
                    )
        return logs

    def get_config_file(self, namespace: str, name: str, key: str) -> str:
        try:
            configmap = self.kube_client.read_namespaced_config_map(name=name, namespace=namespace)
        except ApiException as e:
            raise OrchestratorResourceNotFoundException(
                message=f"Cannot read ConfigMap {name} in namespace {namespace}", explanation=str(e.reason)
            )
        data = configmap.data or {}
        if key not in data:
            raise OrchestratorResourceNotFoundException(
                message=f"ConfigMap {name} in namespace {namespace} has no key {key}",
                explanation=f"Its keys are {', '.join(sorted(data)) or 'none'}",
            )
        return data[key]

    def set_config_file(self, namespace: str, name: str, key: str, text: str) -> None:
        try:
            self.kube_client.patch_namespaced_config_map(name=name, namespace=namespace, body={"data": {key: text}})
        except ApiException as e:
            raise OrchestratorException(
                message=f"Cannot write ConfigMap {name} in namespace {namespace}", explanation=str(e.reason)
            )
        logger.info(f"Wrote {key} of ConfigMap {name} in namespace {namespace}, MD5 {config_digest(text)}")

    def watch_config_file(
        self, workload: WorkloadSelector, name: str, key: str, container: Optional[str] = None
    ) -> None:
        pods = self.get_pods(workload.namespace, workload.label_selector, workload.label)
        if not pods:
            raise OrchestratorResourceNotFoundException(
                message=f"No pod with {workload}", explanation="The config file of no pod can be watched"
            )
        added = []
        for pod in pods:
            pod_name, namespace = name_and_namespace(pod)
            spec = pod.spec
            if spec is None:
                continue
            if any(c.name == RELOADER_CONTAINER for c in spec.ephemeral_containers or []):
                logger.info(f"Pod {pod_name} watches its config already")
                continue
            volume = next(
                (v for v in spec.volumes or [] if v.config_map is not None and v.config_map.name == name), None
            )
            if volume is None or volume.config_map is None:
                raise OrchestratorResourceNotFoundException(
                    message=f"Pod {pod_name} mounts no volume of ConfigMap {name}",
                    explanation="The reloader watches the file in the volume the container reads it from",
                )
            source = volume.config_map
            target = next((c for c in spec.containers if container is None or c.name == container), None)
            if target is None:
                raise OrchestratorResourceNotFoundException(
                    message=f"Pod {pod_name} with {workload} has no container {container}",
                    explanation=f"Its containers are {', '.join(c.name for c in spec.containers)}",
                )
            mounts = [m for m in target.volume_mounts or [] if m.name == volume.name]
            if not mounts or any(m.sub_path for m in mounts):
                raise OrchestratorException(
                    message=f"Container {target.name} of pod {pod_name} does not mount ConfigMap {name} as a folder",
                    explanation="Kubernetes updates a ConfigMap in a mounted folder, not in a mount with subPath",
                )
            path = config_map_path(source, key)
            if path is None:
                raise OrchestratorResourceNotFoundException(
                    message=f"Pod {pod_name} does not mount key {key} of ConfigMap {name}",
                    explanation=f"Its volume {volume.name} mounts only the keys "
                    f"{', '.join(item.key for item in source.items or [])}",
                )
            reloader = {
                "name": RELOADER_CONTAINER,
                "image": RELOADER_IMAGE,
                "targetContainerName": target.name,
                "command": ["sh", "-c", RELOADER_SCRIPT],
                "env": [{"name": "CONFIG_FILE", "value": f"{RELOADER_MOUNT}/{path}"}],
                "volumeMounts": [{"name": volume.name, "mountPath": RELOADER_MOUNT, "readOnly": True}],
            }
            try:
                self.kube_client.patch_namespaced_pod_ephemeralcontainers(
                    pod_name, namespace, body={"spec": {"ephemeralContainers": [reloader]}}
                )
            except ApiException as e:
                raise OrchestratorException(
                    message=f"Cannot add the config reloader to pod {pod_name}", explanation=str(e.reason)
                )
            added.append((pod_name, namespace))
        deadline = time.monotonic() + 120
        for pod_name, namespace in added:
            while (state := self._reloader_state(pod_name, namespace)) is None:
                if time.monotonic() > deadline:
                    raise OrchestratorException(
                        message=f"The config reloader of pod {pod_name} did not start within 120 seconds",
                        explanation=f"Check the status of its ephemeral container {RELOADER_CONTAINER}, and whether "
                        f"the node can pull {RELOADER_IMAGE}",
                    )
                time.sleep(1)
            if state[0] == "missing":
                raise OrchestratorException(
                    message=f"The config reloader of pod {pod_name} found no file {state[1]}",
                    explanation=f"It watches the file of key {key} of ConfigMap {name} where the pod's volume mounts "
                    "it, so the collector would never reload the config",
                )
            logger.info(f"Pod {pod_name} watches {key} of ConfigMap {name}")

    def _reloader_state(self, pod: str, namespace: str) -> Optional[Tuple[str, str]]:
        try:
            log = self.kube_client.read_namespaced_pod_log(pod, namespace, container=RELOADER_CONTAINER, tail_lines=20)
        except ApiException:
            # the container is still starting
            return None
        return reloader_state(log)

    def _watching_pods(self, workload: WorkloadSelector) -> List[V1Pod]:
        """The pods of a workload with the reloader. One started after watch_config_file reads the config at its start"""
        return [
            pod
            for pod in self.get_pods(workload.namespace, workload.label_selector, workload.label)
            if any(c.name == RELOADER_CONTAINER for c in (pod.spec.ephemeral_containers if pod.spec else None) or [])
        ]

    @staticmethod
    def _restarts(pod: V1Pod) -> Dict[str, int]:
        return {s.name: s.restart_count for s in (pod.status.container_statuses if pod.status else None) or []}

    def wait_for_config_reload(self, workload: WorkloadSelector, text: str, reason: str, timeout: float = 300) -> None:
        digest = config_digest(text)
        deadline = time.monotonic() + timeout
        restarts = {name_and_namespace(pod): self._restarts(pod) for pod in self._watching_pods(workload)}
        while True:
            pending = []
            for pod in self._watching_pods(workload):
                pod_name, namespace = name_and_namespace(pod)
                state = self._reloader_state(pod_name, namespace)
                if state == ("failed", digest):
                    raise OrchestratorException(
                        message=f"Pod {pod_name} could not reload its config after {reason}",
                        explanation=f"Its reloader could not signal the process, see the log of {RELOADER_CONTAINER}",
                    )
                if state not in (("reloaded", digest), ("watching", digest)):
                    pending.append(pod_name)
            if not pending:
                break
            if time.monotonic() > deadline:
                raise OrchestratorException(
                    message=f"Pods {', '.join(pending)} did not reload their config within {timeout:.0f} seconds "
                    f"after {reason}",
                    explanation="Kubernetes updates mounted ConfigMaps after up to a minute and more, by the sync "
                    "period of the kubelet",
                )
            logger.info(f"Waiting for {len(pending)} pods with {workload} to reload their config after {reason}")
            time.sleep(2)
        # a collector stops on a config it cannot load, which the reloader does not see
        time.sleep(CONFIG_SETTLE_SECONDS)
        for pod in self._watching_pods(workload):
            pod_name, namespace = name_and_namespace(pod)
            before = restarts.get((pod_name, namespace), {})
            statuses = (pod.status.container_statuses if pod.status else None) or []
            stopped = [
                s.name
                for s in statuses
                if s.restart_count > before.get(s.name, s.restart_count) or s.state is None or s.state.running is None
            ]
            if stopped:
                raise OrchestratorException(
                    message=f"Container {', '.join(stopped)} of pod {pod_name} stopped after {reason}",
                    explanation="The process may not accept the new config, see the logs of the container",
                )
        logger.info(f"Pods with {workload} reloaded their config after {reason}")

    def kill_instance(self, instance: WorkloadInstance) -> None:
        self.kill_pod(client.V1Pod(metadata=client.V1ObjectMeta(name=instance.name, namespace=instance.namespace)))

    def get_replicas(self, workload: WorkloadSelector) -> int:
        spec = self.get_workload_deployment(workload).spec
        # Kubernetes runs one replica if the spec sets none
        return spec.replicas if spec and spec.replicas is not None else 1

    def scale(self, workload: WorkloadSelector, replicas: int) -> None:
        deployment = self.get_workload_deployment(workload)
        if self.scale_deployment(deployment, replicas) is None:
            raise OrchestratorException(
                message=f"Failed to scale the deployment with {workload} to {replicas}",
                explanation="The API server returned an empty response",
            )
        logger.info(f"Deployment with {workload} scaled to {replicas} replicas")

    def wait_for_rollout(self, workload: WorkloadSelector, reason: str) -> None:
        # a new replica count bumps the generation like a new pod template, so this also covers scaling
        self._wait_until_rollout_done(self.get_workload_deployment(workload), reason)

    def restart(self, workload: WorkloadSelector) -> None:
        self.restart_pods_of_deployment(self.get_workload_deployment(workload))

    def is_ready(self, workload: WorkloadSelector) -> bool:
        return self.is_deployment_ready(self.get_workload_deployment(workload))

    def get_environment_variable(self, workload: WorkloadSelector, name: str) -> Optional[str]:
        for env_var in self._main_container(self.get_workload_deployment(workload)).env or []:
            if env_var.name == name:
                return env_var.value
        return None

    def set_environment_variable(self, workload: WorkloadSelector, name: str, value: str) -> None:
        # the deployment is read again on every try, a patch of an outdated object fails
        for i in range(0, 10):
            deployment = self.get_workload_deployment(workload)
            deployment_name, namespace = name_and_namespace(deployment)
            container = self._main_container(deployment)
            if container.env is None:
                container.env = []
            for env_var in container.env:
                if env_var.name == name:
                    env_var.value = value
                    break
            else:
                container.env.append(client.V1EnvVar(name=name, value=value))
            try:
                self.api_client.patch_namespaced_deployment(name=deployment_name, namespace=namespace, body=deployment)
                return
            except ApiException as e:
                logger.error(
                    f"Error while updating the deployment with {workload}: {e.body}. Waiting for 1 second and retrying. Retry {i}"
                )
                time.sleep(1)

        raise OrchestratorException(
            message=f"Error while updating the deployment with {workload}",
            explanation=f"Setting the environment variable {name} failed 10 times",
        )

    def get_image(self, workload: WorkloadSelector, container: Optional[str] = None) -> str:
        deployment = self.get_workload_deployment(workload)
        found = self._container(deployment, container)
        if not found.image:
            raise OrchestratorException(
                message=f"Container {found.name} of the deployment with {workload} has no image",
                explanation="Its pod template sets none",
            )
        return found.image

    def set_image(self, workload: WorkloadSelector, image: str, container: Optional[str] = None) -> None:
        deployment = self.get_workload_deployment(workload)
        deployment_name, namespace = name_and_namespace(deployment)
        container_name = self._container(deployment, container).name
        # a strategic merge patch, which matches containers by name and leaves the others as they are
        body = {"spec": {"template": {"spec": {"containers": [{"name": container_name, "image": image}]}}}}
        try:
            self.api_client.patch_namespaced_deployment(name=deployment_name, namespace=namespace, body=body)
        except ApiException as e:
            raise OrchestratorException(
                message=f"Error while changing the image of the deployment with {workload}: {e.body}",
                explanation=str(e),
            )
        logger.info(f"Image of container {container_name} of deployment {deployment_name} set to {image}")

    def get_resources(self, workload: WorkloadSelector, container: Optional[str] = None) -> ContainerResources:
        resources = self._container(self.get_workload_deployment(workload), container).resources
        if resources is None:
            return ContainerResources()
        return ContainerResources(requests=dict(resources.requests or {}), limits=dict(resources.limits or {}))

    def set_resources(
        self, workload: WorkloadSelector, resources: ContainerResources, container: Optional[str] = None
    ) -> None:
        deployment = self.get_workload_deployment(workload)
        deployment_name, namespace = name_and_namespace(deployment)
        found = self._container(deployment, container)
        patch = _resources_patch(found.resources, resources)
        if not patch:
            logger.info(f"Resources of container {found.name} of deployment {deployment_name} are already set")
            return
        body = {"spec": {"template": {"spec": {"containers": [{"name": found.name, "resources": patch}]}}}}
        try:
            self.api_client.patch_namespaced_deployment(name=deployment_name, namespace=namespace, body=body)
        except ApiException as e:
            raise OrchestratorException(
                message=f"Error while changing the resources of the deployment with {workload}: {e.body}",
                explanation=str(e),
            )
        logger.info(
            f"Resources of container {found.name} of deployment {deployment_name} set to "
            f"requests {resources.requests or 'none'} and limits {resources.limits or 'none'}"
        )

    def resize_instances(
        self, workload: WorkloadSelector, resources: ContainerResources, container: Optional[str] = None
    ) -> int:
        """Patch the resize subresource of every running pod of the deployment, which changes no pod template"""
        deployment = self.get_workload_deployment(workload)
        container_name = self._container(deployment, container).name
        resized = 0
        for pod in self._running_pods(deployment):
            name, namespace = name_and_namespace(pod)
            found = next((c for c in pod.spec.containers if c.name == container_name), None) if pod.spec else None
            if found is None:
                continue
            patch = _resources_patch(found.resources, resources)
            if not patch:
                continue
            body = {"spec": {"containers": [{"name": container_name, "resources": patch}]}}
            try:
                self.kube_client.patch_namespaced_pod_resize(name=name, namespace=namespace, body=body)
            except ApiException as e:
                raise OrchestratorException(
                    message=f"Error while resizing pod {name} of the deployment with {workload}: {e.body}",
                    explanation="A resize must not change the QoS class of the pod, and must fit on its node",
                )
            resized += 1
        logger.info(
            f"Resized container {container_name} of {resized} pods of the deployment with {workload} to requests "
            f"{resources.requests or 'none'} and limits {resources.limits or 'none'}"
        )
        return resized

    def _running_pods(self, deployment: V1Deployment) -> List[V1Pod]:
        """The pods of a deployment that run and are not being deleted"""
        return [
            pod
            for pod in self.pods_of_deployment(deployment)
            if pod.status is not None
            and pod.status.phase == "Running"
            and (pod.metadata is None or pod.metadata.deletion_timestamp is None)
        ]

    def wait_for_resize(self, workload: WorkloadSelector, reason: str, timeout: float = 300) -> None:
        deployment = self.get_workload_deployment(workload)
        name, _ = name_and_namespace(deployment)
        deadline = time.monotonic() + timeout
        while True:
            pending = [self._resize_state(pod) for pod in self._running_pods(deployment)]
            pending = [state for state in pending if state is not None]
            if not pending:
                break
            infeasible = [message for done, message in pending if done]
            if infeasible:
                raise OrchestratorException(
                    message=f"Deployment {name} cannot be resized after {reason}: {'; '.join(infeasible)}",
                    explanation="The node of a pod does not have the resources the resize asks for",
                )
            if time.monotonic() > deadline:
                raise OrchestratorException(
                    message=f"The pods of deployment {name} were not resized within {timeout:.0f} seconds after "
                    f"{reason}: {'; '.join(message for _, message in pending)}",
                    explanation="Check the PodResizePending and PodResizeInProgress conditions of its pods",
                )
            logger.info(f"Waiting for the pods of deployment {name} to be resized after {reason}")
            time.sleep(1)
        logger.info(f"Pods of deployment {name} resized after {reason}")

    @staticmethod
    def _resize_state(pod: V1Pod) -> Optional[Tuple[bool, str]]:
        """
        None if a pod runs with the resources of its spec. Otherwise whether its resize failed for good, and why

        The kubelet sets PodResizePending or PodResizeInProgress while it works on a resize, and reports the
        resources it applied in the status of every container. Right after the patch it may not have seen the resize
        yet, so the resources of the status are compared to the spec as well.
        """
        name, _ = name_and_namespace(pod)
        for condition in (pod.status.conditions if pod.status else None) or []:
            if condition.type in RESIZE_CONDITIONS and condition.status == "True":
                text = f"pod {name}: {condition.type} {condition.reason or ''} {condition.message or ''}".strip()
                return condition.type == "PodResizePending" and condition.reason == "Infeasible", text
        statuses = {status.name: status for status in (pod.status.container_statuses if pod.status else None) or []}
        for container in (pod.spec.containers if pod.spec else None) or []:
            status = statuses.get(container.name)
            if status is None or status.resources is None:
                continue
            wanted = container.resources or client.V1ResourceRequirements()
            applied = status.resources
            # the status lists the requests and limits the kubelet applied, only for cpu and memory
            for kind, spec_values, status_values in (
                ("requests", wanted.requests or {}, applied.requests or {}),
                ("limits", wanted.limits or {}, applied.limits or {}),
            ):
                spec_values = {k: v for k, v in spec_values.items() if k in ("cpu", "memory")}
                status_values = {k: v for k, v in status_values.items() if k in ("cpu", "memory")}
                if not _same_quantities(spec_values, status_values):
                    return False, f"pod {name}: container {container.name} still runs with {kind} {status_values}"
        return None

    def _autoscalers(self, deployment: V1Deployment) -> List[client.V2HorizontalPodAutoscaler]:
        """The HorizontalPodAutoscalers in the namespace of a deployment that scale it"""
        name, namespace = name_and_namespace(deployment)
        try:
            found = self.autoscaling_client.list_namespaced_horizontal_pod_autoscaler(namespace)
        except ApiException as e:
            raise OrchestratorException(
                message=f"Error while reading the HorizontalPodAutoscalers in namespace {namespace}: {e.body}",
                explanation=str(e),
            )
        return [
            hpa
            for hpa in found.items
            if hpa.spec is not None
            and hpa.spec.scale_target_ref.kind == "Deployment"
            and hpa.spec.scale_target_ref.name == name
        ]

    def get_autoscaler(self, workload: WorkloadSelector) -> Optional[AutoscalerSettings]:
        autoscalers = self._autoscalers(self.get_workload_deployment(workload))
        if not autoscalers:
            return None
        spec = autoscalers[0].spec
        utilization = None
        for metric in spec.metrics or []:
            resource = metric.resource
            if metric.type == "Resource" and resource is not None and resource.name == "cpu":
                if resource.target.type == "Utilization":
                    utilization = resource.target.average_utilization
        scale_down = spec.behavior.scale_down if spec.behavior is not None else None
        return AutoscalerSettings(
            # Kubernetes runs at least one replica if the spec sets no minimum
            min_replicas=spec.min_replicas if spec.min_replicas is not None else 1,
            max_replicas=spec.max_replicas,
            cpu_utilization=utilization,
            scale_down_stabilization=(
                float(scale_down.stabilization_window_seconds)
                if scale_down is not None and scale_down.stabilization_window_seconds is not None
                else None
            ),
        )

    def set_autoscaler(self, workload: WorkloadSelector, settings: AutoscalerSettings) -> None:
        """Create or replace a HorizontalPodAutoscaler named after the deployment, labelled as oxn's"""
        deployment = self.get_workload_deployment(workload)
        name, namespace = name_and_namespace(deployment)
        if settings.cpu_utilization is None:
            raise OrchestratorException(
                message=f"The autoscaler of the deployment with {workload} needs a CPU utilization to scale by",
                explanation="SLOF only creates HorizontalPodAutoscalers that scale by CPU utilization",
            )
        behavior = None
        if settings.scale_down_stabilization is not None:
            behavior = client.V2HorizontalPodAutoscalerBehavior(
                scale_down=client.V2HPAScalingRules(
                    stabilization_window_seconds=round(settings.scale_down_stabilization)
                )
            )
        body = client.V2HorizontalPodAutoscaler(
            api_version="autoscaling/v2",
            kind="HorizontalPodAutoscaler",
            metadata=client.V1ObjectMeta(name=name, namespace=namespace, labels=dict(MANAGED_BY)),
            spec=client.V2HorizontalPodAutoscalerSpec(
                scale_target_ref=client.V2CrossVersionObjectReference(
                    api_version="apps/v1", kind="Deployment", name=name
                ),
                min_replicas=settings.min_replicas,
                max_replicas=settings.max_replicas,
                metrics=[
                    client.V2MetricSpec(
                        type="Resource",
                        resource=client.V2ResourceMetricSource(
                            name="cpu",
                            target=client.V2MetricTarget(
                                type="Utilization", average_utilization=settings.cpu_utilization
                            ),
                        ),
                    )
                ],
                behavior=behavior,
            ),
        )
        existing = [str(hpa.metadata.name) for hpa in self._autoscalers(deployment) if hpa.metadata is not None]
        if any(other != name for other in existing):
            raise OrchestratorException(
                message=f"The deployment with {workload} already has a HorizontalPodAutoscaler: {', '.join(existing)}",
                explanation="Two autoscalers of one deployment would fight over its replicas",
            )
        try:
            if existing:
                self.autoscaling_client.replace_namespaced_horizontal_pod_autoscaler(name, namespace, body)
            else:
                self.autoscaling_client.create_namespaced_horizontal_pod_autoscaler(namespace, body)
        except ApiException as e:
            raise OrchestratorException(
                message=f"Error while setting the HorizontalPodAutoscaler of the deployment with {workload}: {e.body}",
                explanation=str(e),
            )
        logger.info(
            f"HorizontalPodAutoscaler of deployment {name} set to {settings.min_replicas}-{settings.max_replicas} "
            f"replicas at {settings.cpu_utilization}% CPU"
        )

    def remove_autoscaler(self, workload: WorkloadSelector) -> None:
        deployment = self.get_workload_deployment(workload)
        name, namespace = name_and_namespace(deployment)
        for hpa in self._autoscalers(deployment):
            labels = (hpa.metadata.labels if hpa.metadata is not None else None) or {}
            if hpa.metadata is None or hpa.metadata.name != name or not MANAGED_BY.items() <= labels.items():
                # not one set_autoscaler created
                continue
            try:
                self.autoscaling_client.delete_namespaced_horizontal_pod_autoscaler(name, namespace)
            except ApiException as e:
                if e.status == 404:
                    continue
                raise OrchestratorException(
                    message=f"Error while removing the HorizontalPodAutoscaler of the deployment with {workload}: "
                    f"{e.body}",
                    explanation=str(e),
                )
            logger.info(f"HorizontalPodAutoscaler of deployment {name} removed")

    def _container(self, deployment: V1Deployment, name: Optional[str]) -> client.V1Container:
        """The container of the pod template with a name, by default the main container"""
        if name is None:
            return self._main_container(deployment)
        for container in pod_containers(deployment):
            if container.name == name:
                return container
        raise OrchestratorResourceNotFoundException(
            message=f"Deployment {name_and_namespace(deployment)[0]} has no container {name}",
            explanation=f"Its containers are {', '.join(c.name for c in pod_containers(deployment))}",
        )

    @staticmethod
    def _main_container(deployment: V1Deployment) -> client.V1Container:
        """The first container of the pod template, the one environment variables are read from and written to"""
        containers = pod_containers(deployment)
        if not containers:
            raise OrchestratorException(
                message=f"Deployment {name_and_namespace(deployment)[0]} has no containers",
                explanation="Its pod template lists none",
            )
        return containers[0]

    # Network faults, through the steering sidecar

    def prepare_network_faults(self, workload: WorkloadSelector) -> None:
        self.steering_controller.add_sidecar(self.get_workload_deployment(workload))

    def set_network_delay(
        self, workload: WorkloadSelector, interface: str, delay_time: str, jitter: str, correlation: str
    ) -> None:
        self.steering_controller.set_network_delay(
            self._workload_pods(workload), interface, delay_time, jitter, correlation
        )

    def set_network_loss(self, workload: WorkloadSelector, interface: str, loss: float) -> None:
        self.steering_controller.set_network_loss(self._workload_pods(workload), interface, loss)

    def set_network_corruption(
        self, workload: WorkloadSelector, interface: str, percentage: str, correlation: str
    ) -> None:
        self.steering_controller.set_network_corruption(
            self._workload_pods(workload), interface, percentage, correlation
        )

    def remove_network_faults(self, workload: WorkloadSelector, interface: str) -> None:
        self.steering_controller.remove_netem(self._workload_pods(workload), interface)

    def _workload_pods(self, workload: WorkloadSelector) -> List[V1Pod]:
        pods = self.pods_of_deployment(self.get_workload_deployment(workload))
        if not pods:
            raise OrchestratorResourceNotFoundException(
                message=f"No pods found for the deployment with {workload}",
                explanation="The deployment has no pods to apply the network fault to",
            )
        return pods

    # Kubernetes only

    def get_workload_deployment(self, workload: WorkloadSelector) -> V1Deployment:
        """Return the deployment of a workload"""
        return self.get_deployment(workload.namespace, workload.label_selector, workload.label)

    def get_deployment(self, namespace, label_selector, label) -> V1Deployment:
        """
        Get the deployment for a service

        Args:
            namespace: The namespace of the service
            label_selector: The label selector for the service
            label: The label of the service

        Returns:
            The deployment of the service

        """
        deployments = self.api_client.list_namespaced_deployment(namespace, label_selector=f"{label_selector}={label}")
        if not deployments.items:
            raise OrchestratorResourceNotFoundException(
                message=f"No deployments found for service {label}",
                explanation="No deployments found for the given service",
            )
        if len(deployments.items) > 1:
            raise OrchestratorException(
                message=f"Multiple deployments found for service {label}",
                explanation="Multiple deployments found for the given service",
            )
        return deployments.items[0]

    def scale_deployment(self, deployment: V1Deployment, replicas: int):
        """
        Scale a deployment

        Args:
            deployment: The deployment to scale
            replicas: The number of replicas

        """
        name, namespace = name_and_namespace(deployment)
        return self.api_client.patch_namespaced_deployment_scale(
            name=name, namespace=namespace, body={"spec": {"replicas": replicas}}
        )

    def get_pods(self, namespace, label_selector, label) -> List[V1Pod]:
        """
        Get the pods for a service

        Args:
            namespace: The namespace of the service
            label_selector: The label selector for the service
            label: The label of the service

        Returns:
            The pods of the service

        """
        pods = self.kube_client.list_namespaced_pod(namespace, label_selector=f"{label_selector}={label}")
        if not pods.items:
            raise OrchestratorResourceNotFoundException(
                message=f"No pods found with the given label selector {label_selector}={label}",
                explanation="No pods found with the given label selector {label_selector}={label}",
            )
        return pods.items

    def kill_pod(self, pod: V1Pod):
        """
        Kill a pod

        Args:
            pod: The pod to kill

        """
        name, namespace = name_and_namespace(pod)
        try:
            return self.kube_client.delete_namespaced_pod(name=name, namespace=namespace, grace_period_seconds=0)
        except ApiException as e:
            raise OrchestratorException(
                message=f"Error while deleting pod {name} in namespace {namespace}: {e.body}",
                explanation=str(e),
            )

    def is_deployment_ready(self, deployment: V1Deployment) -> bool:
        """
        Check if a deployment is ready

        Args:
            deployment: The deployment to check

        Returns:
            True if the deployment is ready, False otherwise

        """
        name, namespace = name_and_namespace(deployment)
        # the status of the given object is outdated
        status = self.api_client.read_namespaced_deployment_status(name=name, namespace=namespace).status
        if status is None:
            return False
        replicas = status.replicas or 0
        return status.ready_replicas == replicas and replicas > 0

    def get_prometheus_scrape_values(self) -> Tuple[str, str, str]:
        """Read the global scrape interval, evaluation interval and scrape timeout from the Prometheus ConfigMap"""
        _, prometheus_config = self._read_configmap_yaml(PROMETHEUS_CONFIGMAP, PROMETHEUS_CONFIG_KEY)
        scrape = prometheus_config["global"]
        return scrape["scrape_interval"], scrape["evaluation_interval"], scrape["scrape_timeout"]

    def set_prometheus_scrape_values(self, scrape_interval: str, evaluation_interval: str, scrape_timeout: str) -> None:
        """Write the global scrape values to the Prometheus ConfigMap and restart Prometheus"""
        configmap, prometheus_config = self._read_configmap_yaml(PROMETHEUS_CONFIGMAP, PROMETHEUS_CONFIG_KEY)
        prometheus_config["global"].update(
            scrape_interval=scrape_interval, evaluation_interval=evaluation_interval, scrape_timeout=scrape_timeout
        )
        self._write_configmap_yaml(PROMETHEUS_CONFIGMAP, configmap, PROMETHEUS_CONFIG_KEY, prometheus_config)
        self.restart(PROMETHEUS)

    def get_otel_collector_probabilistic_sampling_values(self) -> Tuple[str, str]:
        """Read the sampling percentage and hash seed of the probabilistic sampler from the collector ConfigMap"""
        _, collector_config = self._read_configmap_yaml(OTEL_COLLECTOR_CONFIGMAP, OTEL_COLLECTOR_CONFIG_KEY)
        sampler = collector_config["processors"]["probabilistic_sampler"]
        return sampler["sampling_percentage"], sampler["hash_seed"]

    def set_otel_collector_probabilistic_sampling_values(self, sampling_percentage: float, hash_seed: int) -> None:
        """
        Write the sampling percentage to the collector ConfigMap, in proportional mode, and restart the collector

        The hash seed is not written, the sampler keeps the one from the ConfigMap.
        """
        configmap, collector_config = self._read_configmap_yaml(OTEL_COLLECTOR_CONFIGMAP, OTEL_COLLECTOR_CONFIG_KEY)
        sampler = collector_config["processors"]["probabilistic_sampler"]
        sampler["sampling_percentage"] = float(sampling_percentage)
        sampler["mode"] = "proportional"
        self._write_configmap_yaml(OTEL_COLLECTOR_CONFIGMAP, configmap, OTEL_COLLECTOR_CONFIG_KEY, collector_config)
        # TODO: it seems there might be a way to reload config maps without restarting the pods in some cases. This should be investigated (https://kubernetes.io/docs/concepts/configuration/configmap/#mounted-configmaps-are-updated-automatically)
        self.restart(OTEL_COLLECTOR)

    def _read_configmap_yaml(self, name: str, key: str) -> Tuple[client.V1ConfigMap, dict]:
        """Read a ConfigMap of the SUE and parse the YAML file stored under key"""
        try:
            configmap = self.kube_client.read_namespaced_config_map(name=name, namespace=SUE_NAMESPACE)
        except ApiException as e:
            raise OrchestratorException(
                message=f"Error while reading ConfigMap {name} in namespace {SUE_NAMESPACE}: {e.body}",
                explanation=str(e),
            )
        content = (configmap.data or {}).get(key)
        if not content:
            raise OrchestratorException(
                message=f"{key} not found in ConfigMap {name} in namespace {SUE_NAMESPACE}",
                explanation=f"The ConfigMap has no key {key}",
            )
        return configmap, yaml.safe_load(content)

    def _write_configmap_yaml(self, name: str, configmap: client.V1ConfigMap, key: str, content: dict) -> None:
        """Store content as YAML under key in a ConfigMap read with _read_configmap_yaml"""
        configmap.data = {**(configmap.data or {}), key: yaml.dump(content, default_flow_style=False)}
        try:
            self.kube_client.patch_namespaced_config_map(name=name, namespace=SUE_NAMESPACE, body=configmap)
        except ApiException as e:
            raise OrchestratorException(
                message=f"Error while updating ConfigMap {name} in namespace {SUE_NAMESPACE}: {e.body}",
                explanation=str(e),
            )
        logger.info(f"ConfigMap {name} updated successfully.")

    def restart_pods_of_deployment(self, deployment: V1Deployment):
        """
        Restart the pods of a deployment and wait until it is ready

        Args:
            deployment: The deployment to restart the pods for

        """
        name, namespace = name_and_namespace(deployment)
        pods = self.pods_of_deployment(deployment)
        if not pods:
            raise OrchestratorResourceNotFoundException(
                message=f"No pods found for deployment {name}",
                explanation="No pods found for the given deployment",
            )

        for pod in pods:
            self.kill_pod(pod)
            logger.info(f"Pod {name_and_namespace(pod)[0]} in namespace {namespace} has been killed because of restart")

        self._wait_until_deployment_ready(deployment, "restart")

    def _wait_until_deployment_ready(self, deployment: V1Deployment, reason: str) -> None:
        """Wait up to about 90 seconds for a deployment to be ready after a change that replaces its pods"""
        name, _ = name_and_namespace(deployment)
        time.sleep(4)
        for i in range(0, 10):
            if self.is_deployment_ready(deployment):
                logger.info(f"Deployment {name} is ready after {reason}")
                return
            time.sleep(i * 2)
            logger.info(f"Waiting for deployment {name} to be ready after {reason}. Retry {i}")
        logger.warning(f"Deployment {name} is still not ready after {reason}")

    def is_rollout_done(self, deployment: V1Deployment) -> bool:
        """
        Check if every replica of a deployment runs its current pod template and is available

        The same checks as kubectl rollout status. During a rolling update the old pods are still ready, so
        is_deployment_ready can be true before the new pods run.
        """
        name, namespace = name_and_namespace(deployment)
        current = self.api_client.read_namespaced_deployment_status(name=name, namespace=namespace)
        status, spec = current.status, current.spec
        if status is None or spec is None:
            return False
        generation = current.metadata.generation if current.metadata else None
        if (status.observed_generation or 0) < (generation or 0):
            return False
        replicas = spec.replicas if spec.replicas is not None else 1
        updated = status.updated_replicas or 0
        return updated >= replicas and (status.replicas or 0) <= updated and (status.available_replicas or 0) >= updated

    def _wait_until_rollout_done(self, deployment: V1Deployment, reason: str, timeout: float = 300) -> None:
        """Wait until a change to the pod template of a deployment rolled out, see is_rollout_done"""
        name, _ = name_and_namespace(deployment)
        deadline = time.monotonic() + timeout
        while not self.is_rollout_done(deployment):
            if time.monotonic() > deadline:
                raise OrchestratorException(
                    message=f"Deployment {name} did not roll out within {timeout:.0f} seconds after {reason}",
                    explanation="Check its pods, for example for an image that cannot be pulled, requests that no "
                    "node has room for, or a memory limit the container exceeds",
                )
            logger.info(f"Waiting for deployment {name} to roll out after {reason}")
            time.sleep(2)
        logger.info(f"Deployment {name} rolled out after {reason}")

    def pods_of_deployment(self, deployment: V1Deployment) -> List[V1Pod]:
        """
        List the pods that the selector of a deployment matches

        Args:
            deployment: The deployment to list the pods for

        """
        _, namespace = name_and_namespace(deployment)
        return self.kube_client.list_namespaced_pod(namespace=namespace, label_selector=pod_selector(deployment)).items

    def deploy_yaml(self, yaml_str: str):
        """
        Create the Deployment, ConfigMap, Service or ServiceMonitor a manifest describes, replacing one with the same name

        Args:
            yaml_str: The manifest

        """
        body = self._load_manifest(yaml_str)
        create, delete, kind = self._manifest_calls(body)
        name, namespace = body["metadata"]["name"], body["metadata"]["namespace"]
        try:
            return create(body=body, namespace=namespace)
        except ApiException as e:
            if "already exists" not in str(e):
                raise OrchestratorException(message=f"Error while deploying {kind} {name}", explanation=str(e))
        logger.warning(f"{kind} {name} already exists in namespace {namespace}. Deleting it and creating it again.")
        try:
            delete(name=name, namespace=namespace)
            response = create(body=body, namespace=namespace)
        except ApiException as e:
            raise OrchestratorException(message=f"Error while deploying {kind} {name}", explanation=str(e))
        logger.info(f"{kind} {name} in namespace {namespace} has been deleted and created again successfully")
        return response

    def delete_yaml(self, yaml_str: str):
        """
        Delete the Deployment, ConfigMap, Service or ServiceMonitor a manifest describes

        Args:
            yaml_str: The manifest

        """
        body = self._load_manifest(yaml_str)
        _, delete, kind = self._manifest_calls(body)
        name = body["metadata"]["name"]
        try:
            return delete(name=name, namespace=body["metadata"]["namespace"])
        except ApiException as e:
            raise OrchestratorException(message=f"Error while deleting {kind} {name}", explanation=str(e))

    @staticmethod
    def _load_manifest(yaml_str: str) -> dict:
        try:
            body = yaml.safe_load(yaml_str)
        except yaml.YAMLError as e:
            raise OrchestratorException(message="Error while loading yaml file", explanation=str(e))
        if not isinstance(body, dict):
            raise OrchestratorException(message="Error while loading yaml file", explanation="It holds no manifest")
        return body

    def _manifest_calls(self, body: dict) -> Tuple[Callable[..., Any], Callable[..., Any], str]:
        """Return the create and delete calls of the API for the kind of a manifest, and the kind"""
        kind = body.get("kind")
        calls = {
            "Deployment": (self.api_client.create_namespaced_deployment, self.api_client.delete_namespaced_deployment),
            "ConfigMap": (self.kube_client.create_namespaced_config_map, self.kube_client.delete_namespaced_config_map),
            "Service": (self.kube_client.create_namespaced_service, self.kube_client.delete_namespaced_service),
            "ServiceMonitor": (
                partial(self.custom_client.create_namespaced_custom_object, **SERVICE_MONITOR),
                partial(self.custom_client.delete_namespaced_custom_object, **SERVICE_MONITOR),
            ),
        }
        if kind not in calls:
            raise OrchestratorException(
                message=f"Cannot deploy manifests of kind {kind}",
                explanation=f"Supported kinds are {', '.join(calls)}",
            )
        create, delete = calls[kind]
        return create, delete, kind
