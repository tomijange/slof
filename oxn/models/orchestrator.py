"""
Purpose: Defines what oxn needs from an orchestrator.
Functionality: Orchestrator is the interface the engine, the load generators, the observability clients and the
    treatments use to deploy the SUE, reach its services and change it. Workloads are addressed with a
    WorkloadSelector, so nothing in the interface depends on Kubernetes.
Connection: Implemented by oxn.orchestration.kubernetes_orchestrator.KubernetesOrchestrator. Treatments that only work
    on Kubernetes subclass oxn.treatments.kubernetes.KubernetesTreatment instead of using Kubernetes types here.
"""

from abc import ABC, abstractmethod
from typing import List, Optional, Tuple

import requests
from urllib3.util import Retry

from oxn.models.experiment_spec import ServiceReference
from oxn.models.workload import (
    AutoscalerSettings,
    ContainerLog,
    ContainerResources,
    WorkloadInstance,
    WorkloadSelector,
)


class Orchestrator(ABC):
    """
    Abstract base class for orchestrators

    Methods that change a workload raise an oxn.common.errors.OrchestratorException if they fail, and an
    OrchestratorResourceNotFoundException if the workload does not exist.
    """

    # Lifecycle of the SUE

    @abstractmethod
    def orchestrate(self):
        """Deploy the SUE, or do nothing if the spec expects it to be running already"""

    @abstractmethod
    def ready(self, expected_services: List[ServiceReference] | None = None, timeout: float = 120) -> bool:
        """Return true if the expected services, by default the required services of the spec, are running"""

    @abstractmethod
    def teardown(self):
        """Remove the SUE, or do nothing if orchestrate() did not deploy it"""

    # Addresses. An external url is reachable from where oxn runs, with the session of http_session(). An internal
    # url is reachable from inside the SUE's network without credentials, for example for Grafana.

    @abstractmethod
    def get_address_for_service(self, namespace: str, name: str) -> str:
        """Return the address of a service inside the SUE's network, for example to send load to"""

    @abstractmethod
    def get_prometheus_url(self, target: str, internal: bool = False) -> str:
        """Return the root url of the Prometheus of a target, sue or oxn, ending in a slash"""

    @abstractmethod
    def get_jaeger_url(self, internal: bool = False) -> str:
        """Return the root url of the query service of Jaeger, ending in a slash"""

    @abstractmethod
    def http_session(self, max_retries: Optional[Retry] = None) -> requests.Session:
        """Return a session for external urls, with the credentials they need"""

    # Workloads
    #
    # Methods that change a workload return right after the change. A caller that needs the change in place, as most
    # treatments do, calls wait_for_rollout. So a treatment can change several workloads before it waits for them.
    # restart is the exception: it waits, as the setters of the telemetry configuration rely on it.

    @abstractmethod
    def get_instances(self, workload: WorkloadSelector) -> List[WorkloadInstance]:
        """Return the copies of a workload, at least one, running or not"""

    @abstractmethod
    def kill_instance(self, instance: WorkloadInstance) -> None:
        """Stop one copy of a workload immediately, without a grace period"""

    @abstractmethod
    def get_replicas(self, workload: WorkloadSelector) -> int:
        """Return how many copies of a workload should run"""

    @abstractmethod
    def scale(self, workload: WorkloadSelector, replicas: int) -> None:
        """Set how many copies of a workload should run. wait_for_rollout waits until that many are available"""

    @abstractmethod
    def restart(self, workload: WorkloadSelector) -> None:
        """Restart every copy of a workload and wait until it is ready again"""

    @abstractmethod
    def is_ready(self, workload: WorkloadSelector) -> bool:
        """Return true if every copy of a workload is ready"""

    @abstractmethod
    def get_environment_variable(self, workload: WorkloadSelector, name: str) -> Optional[str]:
        """Return the value of an environment variable of the main container of a workload, None if it is not set"""

    @abstractmethod
    def set_environment_variable(self, workload: WorkloadSelector, name: str, value: str) -> None:
        """Set an environment variable of the main container of a workload, which replaces its copies"""

    @abstractmethod
    def get_image(self, workload: WorkloadSelector, container: Optional[str] = None) -> str:
        """Return the image of a container of a workload, by default of its main container"""

    @abstractmethod
    def set_image(self, workload: WorkloadSelector, image: str, container: Optional[str] = None) -> None:
        """
        Change the image of a container of a workload, by default of its main container

        Replaces the copies of the workload. wait_for_rollout waits until every copy runs the new image.
        """

    @abstractmethod
    def get_resources(self, workload: WorkloadSelector, container: Optional[str] = None) -> ContainerResources:
        """Return the resource requests and limits of a container of a workload, by default of its main container"""

    @abstractmethod
    def set_resources(
        self, workload: WorkloadSelector, resources: ContainerResources, container: Optional[str] = None
    ) -> None:
        """
        Set the resource requests and limits of a container of a workload, by default of its main container

        The container gets exactly these requests and limits, resources missing from them are removed. Replaces the
        copies of the workload. wait_for_rollout waits until every copy runs with them.
        """

    @abstractmethod
    def resize_instances(
        self, workload: WorkloadSelector, resources: ContainerResources, container: Optional[str] = None
    ) -> int:
        """
        Set the resource requests and limits of a container in every running copy of a workload, without replacing
        the copies, by default of its main container

        The container gets exactly these requests and limits, as with set_resources, but the workload's own
        configuration keeps its resources, so copies started later run with those. Copies that already run with these
        resources are left alone. Returns how many copies were changed. wait_for_resize waits until they run with them.
        """

    @abstractmethod
    def wait_for_resize(self, workload: WorkloadSelector, reason: str) -> None:
        """
        Wait until every running copy of a workload runs with the resources resize_instances gave it

        reason says what changed, for the log. Raises an OrchestratorException if a resize cannot be done, for example
        because the node lacks the resources, or does not finish in time.
        """

    @abstractmethod
    def get_autoscaler(self, workload: WorkloadSelector) -> Optional[AutoscalerSettings]:
        """Return the load-based autoscaler of a workload, None if it has none"""

    @abstractmethod
    def set_autoscaler(self, workload: WorkloadSelector, settings: AutoscalerSettings) -> None:
        """
        Give a workload a load-based autoscaler with these settings, or change the one set_autoscaler gave it

        From then on the autoscaler sets the replicas of the workload, and scale should not be called. Returns right
        away: the autoscaler changes the replicas when it next decides, not when this returns.
        """

    @abstractmethod
    def remove_autoscaler(self, workload: WorkloadSelector) -> None:
        """
        Remove the autoscaler set_autoscaler gave a workload, if there is one

        The workload keeps the replicas the autoscaler last set, so call scale afterwards to set them.
        """

    @abstractmethod
    def wait_for_rollout(self, workload: WorkloadSelector, reason: str) -> None:
        """
        Wait until every copy of a workload runs its current configuration and is available

        Returns right away if nothing changed. reason says what changed, for the log. Raises an OrchestratorException
        if the rollout does not finish in time.
        """

    @abstractmethod
    def get_logs(
        self, workload: WorkloadSelector, container: Optional[str] = None, tail_lines: Optional[int] = None
    ) -> List[ContainerLog]:
        """
        Return the logs of the containers of every copy of a workload, or of one container, the last tail_lines
        lines of each, all of them for None

        A container that restarted gets its previous log as well, so the reason it stopped is not lost. Copies that
        are gone are not covered: their logs went with them. Raises an OrchestratorResourceNotFoundException if no
        copy exists.
        """

    # Configuration files, reloaded in place by the copies of a workload

    @abstractmethod
    def get_config_file(self, namespace: str, name: str, key: str) -> str:
        """
        Return the text of a configuration file, on Kubernetes the value of key in the ConfigMap name

        Raises an OrchestratorResourceNotFoundException if the file does not exist.
        """

    @abstractmethod
    def set_config_file(self, namespace: str, name: str, key: str, text: str) -> None:
        """
        Write the text of a configuration file and return right away

        The copies of a workload that mount it see the new text later, see watch_config_file and
        wait_for_config_reload.
        """

    @abstractmethod
    def watch_config_file(
        self, workload: WorkloadSelector, name: str, key: str, container: Optional[str] = None
    ) -> None:
        """
        Make every copy of a workload reload a configuration file in place whenever its text changes

        The main process of the container, the first one by default, gets SIGHUP, which an OpenTelemetry collector
        answers by reloading its config without a restart. Returns when every copy watches the file. Copies that
        watch it already are left alone. A copy started later does not watch it.
        """

    @abstractmethod
    def wait_for_config_reload(self, workload: WorkloadSelector, text: str, reason: str, timeout: float = 300) -> None:
        """
        Wait until every copy of a workload that watches a configuration file has reloaded it with this text

        Raises an OrchestratorException if a copy failed to signal its process or the timeout passes first.
        """

    # Network faults with tc netem, inside every copy of a workload

    @abstractmethod
    def prepare_network_faults(self, workload: WorkloadSelector) -> None:
        """
        Make the copies of a workload able to take network faults, for example by adding a helper container

        That can replace the copies. wait_for_rollout waits until they run again.
        """

    @abstractmethod
    def set_network_delay(
        self, workload: WorkloadSelector, interface: str, delay_time: str, jitter: str, correlation: str
    ) -> None:
        """Delay the packets on an interface, see tc netem delay"""

    @abstractmethod
    def set_network_loss(self, workload: WorkloadSelector, interface: str, loss: float) -> None:
        """Drop a percentage of the packets on an interface, see tc netem loss random"""

    @abstractmethod
    def set_network_corruption(
        self, workload: WorkloadSelector, interface: str, percentage: str, correlation: str
    ) -> None:
        """Corrupt a percentage of the packets on an interface, see tc netem corrupt"""

    @abstractmethod
    def remove_network_faults(self, workload: WorkloadSelector, interface: str) -> None:
        """Remove the netem queueing discipline from an interface"""

    # Configuration of the SUE's telemetry components

    @abstractmethod
    def get_prometheus_scrape_values(self) -> Tuple[str, str, str]:
        """Return the global scrape interval, evaluation interval and scrape timeout of the SUE's Prometheus"""

    @abstractmethod
    def set_prometheus_scrape_values(self, scrape_interval: str, evaluation_interval: str, scrape_timeout: str) -> None:
        """Change the global scrape values of the SUE's Prometheus and restart it so they take effect"""

    @abstractmethod
    def get_otel_collector_probabilistic_sampling_values(self) -> Tuple[str, str]:
        """Return the sampling percentage and hash seed of the collector's probabilistic sampler"""

    @abstractmethod
    def set_otel_collector_probabilistic_sampling_values(self, sampling_percentage: float, hash_seed: int) -> None:
        """Change the collector's probabilistic sampler and restart the collector so it takes effect"""
