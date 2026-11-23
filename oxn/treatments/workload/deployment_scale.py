"""Scale a workload to a number of replicas"""

import logging
from typing import Optional

from pydantic import Field

from oxn.common.errors import OxnException
from oxn.models.treatment import Treatment
from oxn.models.treatment_params import PodSelectorParams

logger = logging.getLogger(__name__)


class DeploymentScaleParams(PodSelectorParams):
    """Params of scale_deployment"""

    scale_to: int = Field(ge=0)
    """The number of replicas while the treatment is in place"""


class DeploymentScaleTreatment(Treatment[DeploymentScaleParams]):
    """
    Will scale a workload to scale_to replicas and back to the original number of replicas.

    Both inject and clean return when the workload runs that many available replicas, so a wait or duration in the
    spec counts from then.
    """

    action = "scale_deployment"
    Params = DeploymentScaleParams

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.replicas_before: Optional[int] = None

    def preconditions(self) -> bool:
        """Check if the deployment exists"""
        super().preconditions()
        return True

    def inject(self) -> None:
        super().inject()
        workload = self.params.workload
        scale_to = self.params.scale_to
        try:
            self.replicas_before = self.orchestrator.get_replicas(workload)
            self.orchestrator.scale(workload, scale_to)
            self.orchestrator.wait_for_rollout(workload, f"scaling to {scale_to} replicas")
        except OxnException as e:
            self.messages.append(str(e.message))
            return
        logger.info(f"Workload with {workload} scaled to {scale_to}")

    def clean(self) -> None:
        """Scale the workload back to the original number of replicas"""
        super().clean()
        if self.replicas_before is None:
            # inject did not get to read the replicas, so it did not scale either
            return
        workload = self.params.workload
        try:
            self.orchestrator.scale(workload, self.replicas_before)
            self.orchestrator.wait_for_rollout(workload, f"scaling back to {self.replicas_before} replicas")
        except OxnException as e:
            self.messages.append(str(e.message))
            return
        logger.info(f"Workload with {workload} scaled to {self.replicas_before}")
