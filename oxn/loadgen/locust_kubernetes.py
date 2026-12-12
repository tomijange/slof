import logging
import os
from typing import Dict, List, Optional

import requests
from jinja2 import Environment as JinjaEnvironment
from jinja2 import FileSystemLoader

import oxn.common.utils as utils
from oxn.common.errors import LocustException, OxnException
from oxn.common.log import log_exception
from oxn.common.settings import LOCUST_IMAGE
from oxn.models.experiment_spec import ExperimentSpec
from oxn.models.load_generator import BaseLoadGenerator
from oxn.orchestration.kubernetes_orchestrator import KubernetesOrchestrator

logger = logging.getLogger(__name__)

TEMPLATES_DIR = os.path.join(os.path.dirname(__file__), "kubernetes")
"""The Jinja templates of the in-cluster Locust"""
METRICS_FILE = os.path.join(TEMPLATES_DIR, "oxn_metrics.py")
"""Shipped with the locust files of every in-cluster Locust, it adds /metrics to the master"""
METRICS_TARGET = "oxn"
"""The Prometheus target that scrapes the metrics of the in-cluster Locust"""
LOCUST_DIR = "/home/locust"
"""Where the pods mount the ConfigMap with the locust files, the working directory of the locustio/locust image.
The pods start locust with absolute paths, so an image of the spec may have another working directory"""


class LocustKubernetesLoadgenerator(BaseLoadGenerator):
    """
    Runs Locust in the cluster: a master and workers from the Jinja templates in TEMPLATES_DIR, in the namespace of
    loadgen. oxn does not import Locust or the locust files, the image of the pods runs them.
    """

    def __init__(self, orchestrator: KubernetesOrchestrator, config: ExperimentSpec):
        super().__init__(orchestrator, config)
        self.run_time: int = 0  # total desired run time (in seconds)
        self.locust_files = None  # list of locust file definitions
        self._read_config()

    def _read_config(self):
        """Read the load generation section of an experiment specification."""
        loadgen_section = self.config.experiment.loadgen
        self.run_time = int(utils.time_string_to_seconds(loadgen_section.run_time))
        self.locust_files = loadgen_section.locust_files
        self.data_files = loadgen_section.data_files
        self.namespace = loadgen_section.namespace
        self.image = loadgen_section.image or LOCUST_IMAGE
        self.deployed: List[str] = []
        """The manifests start() applied in the cluster, removed by stop() and kill()"""
        self.loadgen_start_time: Optional[float] = None
        """When start() started the load, a UTC unix timestamp in seconds"""
        self.loadgen_stop_time: Optional[float] = None
        """When stop() stopped the load, a UTC unix timestamp in seconds"""
        self.stats: Optional[dict] = None
        """The statistics the in-cluster Locust master returned when stop() was called"""

        self.target = loadgen_section.target
        self.max_users = loadgen_section.max_users
        self.spawn_rate = loadgen_section.spawn_rate
        if not isinstance(self.orchestrator, KubernetesOrchestrator):
            raise LocustException("The in-cluster Locust needs a KubernetesOrchestrator")
        self.base_address = self.orchestrator.get_address_for_service(
            name=self.target.name, namespace=self.target.namespace
        )
        self.port = self.target.port
        logger.info(f"Base address for load generation set to {self.base_address}:{self.port}")
        for locust_file in self.locust_files:
            # The pods run the locust files in the image of the spec, which may have packages that oxn lacks,
            # such as Playwright. Only check that they are Python.
            self._check_locust_file(locust_file.path)

    def _check_locust_file(self, path: str) -> None:
        """Compile a locust file without running it, so a syntax error stops the run before anything is deployed"""
        try:
            with open(path, "r") as fp:
                compile(fp.read(), path, "exec")
        except (OSError, SyntaxError) as e:
            raise LocustException(f"Could not read locust file {path}: {e}") from e

    def _shipped_files(self) -> Dict[str, str]:
        """
        The locust files and data files by file name, as the ConfigMap mounts them into LOCUST_DIR of the pods

        All locust files run, so their user classes need distinct names. Data files are read by the locust files, which
        find them next to themselves.
        """
        assert self.locust_files, "The spec lists no locust files"
        files: Dict[str, str] = {}
        for path in [locust_file.path for locust_file in self.locust_files] + list(self.data_files) + [METRICS_FILE]:
            name = os.path.basename(path)
            if name in files:
                raise LocustException(f"Two load generation files are named {name}, the pods need distinct names")
            with open(path, "r") as fp:
                files[name] = fp.read()
        return files

    def _locustfile_paths(self) -> str:
        """The -f argument of master and workers: every locust file in the order of the spec, then the metrics module"""
        assert self.locust_files, "The spec lists no locust files"
        paths = [locust_file.path for locust_file in self.locust_files] + [METRICS_FILE]
        return ",".join(f"{LOCUST_DIR}/{os.path.basename(path)}" for path in paths)

    def _generate_k8s_yaml(self, service_monitor_labels: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        """
        The manifests of the in-cluster Locust, rendered from the templates in TEMPLATES_DIR, in the order to apply them

        With service_monitor_labels, they include a ServiceMonitor with these labels, so Prometheus scrapes the
        metrics of the master.
        """
        jinja_env = JinjaEnvironment(loader=FileSystemLoader(TEMPLATES_DIR), trim_blocks=True, lstrip_blocks=True)
        common = {"namespace": self.namespace, "image": self.image}
        manifests = {
            "configmap": jinja_env.get_template("configmap.yaml").render(files=self._shipped_files(), **common),
            "master": jinja_env.get_template("master.yaml").render(
                max_users=self.max_users,
                spawn_rate=self.spawn_rate,
                run_time=self.run_time,
                base_address=self.base_address,
                port=self.port,
                locustfiles=self._locustfile_paths(),
                **common,
            ),
            "worker": jinja_env.get_template("worker.yaml").render(
                worker_replicas=2, master_host="locust-master", locustfiles=self._locustfile_paths(), **common
            ),
            "service": jinja_env.get_template("service.yaml").render(**common),
        }
        if service_monitor_labels is not None:
            manifests["servicemonitor"] = jinja_env.get_template("servicemonitor.yaml").render(
                labels=service_monitor_labels, **common
            )
        return manifests

    def start(self):
        """Deploy master and workers, which start the load"""
        logger.info(
            f"Starting load generation against {self.base_address}:{self.port} with {self.max_users} users, "
            f"spawn rate {self.spawn_rate}/s, run time {self.run_time}s"
        )
        assert isinstance(self.orchestrator, KubernetesOrchestrator)
        labels = self.orchestrator.get_service_monitor_labels(METRICS_TARGET)
        if labels is None:
            logger.warning(
                f"No Prometheus operator manages the Prometheus of target {METRICS_TARGET}, "
                "so the metrics of Locust are not scraped"
            )
        self.resources = self._generate_k8s_yaml(service_monitor_labels=labels)
        self.orchestrator.ensure_namespace(self.namespace)
        for manifest in self.resources.values():
            # appended first, so kill() also removes a resource whose creation failed halfway
            self.deployed.append(manifest)
            self.orchestrator.deploy_yaml(manifest)
        logger.info(f"Deployed locust master and worker pods in namespace {self.namespace}")
        self.loadgen_start_time = utils.utc_timestamp()

    def stop(self):
        """Read the statistics of the master, then remove master and workers"""
        self.stats = self.get_stats_from_master()
        requests_sent = sum(entry["num_requests"] for entry in self.stats["stats"])
        failures = sum(entry["num_failures"] for entry in self.stats["stats"])
        logger.info(f"Load generation sent {requests_sent} requests, {failures} failed")
        self._remove_deployed()
        logger.info(f"Removed the locust pods from namespace {self.namespace}")
        self.loadgen_stop_time = utils.utc_timestamp()

    def kill(self):
        """
        Stop the load at once, after an error or ctrl-c

        Removes the in-cluster Locust, which runs outside the SUE's namespace and would otherwise outlive the SUE and
        send load to the next run.
        """
        if self.deployed:
            self._remove_deployed(ignore_errors=True)
            logger.info(f"Removed the locust pods from namespace {self.namespace}")

    def _remove_deployed(self, ignore_errors: bool = False) -> None:
        """Delete the manifests start() applied, in reverse order"""
        assert isinstance(self.orchestrator, KubernetesOrchestrator), "Orchestrator must be KubernetesOrchestrator"
        while self.deployed:
            manifest = self.deployed.pop()
            try:
                self.orchestrator.delete_yaml(manifest)
            except OxnException as e:
                if not ignore_errors:
                    raise
                log_exception(logger, e, "Could not remove a locust resource, proceeding", level=logging.WARNING)

    def request_stats(self) -> List[Dict]:
        """
        The request statistics of the load, one entry per endpoint and method, after stop()

        Each entry has method, name, num_requests, num_failures and the avg, min, max and median response time in
        milliseconds. The master also returns its total as an entry named Aggregated.
        """
        return list(self.stats["stats"]) if self.stats is not None else []

    def get_stats_from_master(self):
        """Get the stats from the locust master."""
        assert isinstance(self.orchestrator, KubernetesOrchestrator), "Orchestrator must be KubernetesOrchestrator"
        # Build the URL for the stats endpoint.
        cluster_proxy = self.orchestrator.cluster_proxy
        url = cluster_proxy.service_url(self.namespace, "locust-master", 8089, "stats/requests")
        try:
            with cluster_proxy.session() as session:
                response = session.get(url, timeout=5)
            response.raise_for_status()
            stats = response.json()  # Convert JSON response into Python dict.
            return stats
        except requests.RequestException as e:
            raise Exception(f"Error fetching stats from master: {e}")
