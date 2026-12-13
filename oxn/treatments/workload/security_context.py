"""Patch the security context of a deployment"""

import logging
from typing import List

from pydantic import Field

from oxn.common.errors import OxnException
from oxn.models.treatment_params import PodSelectorParams, TreatmentParams
from oxn.treatments.kubernetes import KubernetesTreatment

logger = logging.getLogger(__name__)


class Capabilities(TreatmentParams):
    """Linux capabilities of a Kubernetes security context"""

    add: List[str] = Field(min_length=1)
    drop: List[str] = Field(default_factory=list)


class SecurityContextParams(PodSelectorParams):
    """Params of security_context_kubernetes"""

    capabilities: Capabilities
    """Applied to every container of the deployment"""


class KubernetesApplySecurityContextTreatment(KubernetesTreatment[SecurityContextParams]):
    """
    Treatment to escalate the privileges of a service account in a Kubernetes cluster

    Kubernetes only, it patches the security context in the pod template of a deployment.
    """

    action = "security_context_kubernetes"
    Params = SecurityContextParams

    def clean(self) -> None:
        """Leave the security context in place: the capabilities from before are not recorded"""

    def inject(self) -> None:
        super().inject()
        self.kubernetes.set_security_context(self.params.workload, self.params.capabilities.model_dump())
        try:
            self.orchestrator.wait_for_rollout(self.params.workload, "applying the security context")
        except OxnException as e:
            self.messages.append(str(e.message))

    def preconditions(self) -> bool:
        return True
