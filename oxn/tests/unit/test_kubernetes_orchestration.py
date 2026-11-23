import unittest
import unittest.mock as mock

import yaml
from kubernetes.client.exceptions import ApiException

from oxn.common.errors import OxnException
from oxn.core.validation import validate_syntax
from oxn.models.experiment_spec import ServiceReference
from oxn.orchestration.kubernetes_orchestrator import KubernetesOrchestrator
from oxn.tests.unit.spec_mocks import kubernetes_experiment


class KubernetesOrchestrationTest(unittest.TestCase):
    """Checks the orchestrator against a mocked Kubernetes API, so no cluster or kubeconfig is needed"""

    spec = kubernetes_experiment
    loaded_spec = yaml.safe_load(spec)

    def setUp(self) -> None:
        patcher = mock.patch.multiple(
            "oxn.orchestration.kubernetes_orchestrator",
            config=mock.DEFAULT,
            client=mock.DEFAULT,
        )
        self.kubernetes = patcher.start()
        self.addCleanup(patcher.stop)
        self.core = self.kubernetes["client"].CoreV1Api.return_value
        """The mocked CoreV1Api, kube_client of the orchestrator"""
        self.core.read_namespaced_service.side_effect = self._read_service
        self.orc = KubernetesOrchestrator(experiment_config=validate_syntax(self.loaded_spec))
        self.running = {(service.namespace, service.name) for service in self.orc.required_services}

    def _read_service(self, name: str, namespace: str) -> object:
        if (namespace, name) not in self.running:
            raise ApiException(status=404, reason="Not Found")
        return mock.Mock(name=f"{namespace}/{name}")

    def test_it_initializes_the_client(self):
        self.kubernetes["config"].load_kube_config.assert_called_once_with()
        self.assertIs(self.orc.kube_client, self.core)

    def test_it_erros_when_not_all_required_found(self):
        self.orc.required_services.append(ServiceReference(namespace="monitoring", name="not-running-service"))
        with self.assertRaises(OxnException):
            self.orc.ready()

    def test_it_checks_all_required(self):
        self.assertTrue(self.orc.ready())
        self.assertEqual(
            {call.args for call in self.core.read_namespaced_service.call_args_list},
            {("grafana", "monitoring"), ("node-exporter", "monitoring")},
        )
