"""Kill instances of a workload"""

import logging
from typing import List

from pydantic import Field

from oxn.common.errors import OxnException
from oxn.models.treatment import Treatment
from oxn.models.treatment_params import PodSelectorParams
from oxn.models.workload import WorkloadInstance

logger = logging.getLogger(__name__)


class KillParams(PodSelectorParams):
    """Params of kubernetes_kill"""

    amount_to_kill: int = Field(ge=1)
    """How many of the matching instances to kill"""


class KillTreatment(Treatment[KillParams]):
    """
    Kill instances of a workload, pods on Kubernetes

    The instances are picked when the treatment is injected, from the ones running then, so a scale step earlier in
    the load stage is taken into account.
    """

    action = "kubernetes_kill"
    Params = KillParams

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.killed: List[WorkloadInstance] = []
        """The instances inject killed"""

    def preconditions(self) -> bool:
        """Check that the workload exists. How many instances run is checked on inject, as it can change until then"""
        super().preconditions()
        try:
            self.orchestrator.get_instances(self.params.workload)
        except OxnException as e:
            self.messages.append(str(e.message))
            return False
        return True

    def inject(self) -> None:
        super().inject()
        workload = self.params.workload
        amount_to_kill = self.params.amount_to_kill
        try:
            running = [instance for instance in self.orchestrator.get_instances(workload) if instance.running]
        except OxnException as e:
            self.messages.append(str(e.message))
            return
        if len(running) < amount_to_kill:
            self.messages.append(
                f"Killed no instance of the workload with {workload}: {amount_to_kill} to kill, "
                f"but only {len(running)} running"
            )
            logger.error(self.messages[-1])
            return
        self.killed = running[:amount_to_kill]
        for instance in self.killed:
            self.orchestrator.kill_instance(instance)
        logger.info(f"Killed {', '.join(instance.name for instance in self.killed)}")

    def clean(self) -> None:
        """Wait until the workload replaced the killed instances"""
        super().clean()
        if not self.killed:
            return
        try:
            self.orchestrator.wait_for_rollout(self.params.workload, f"killing {len(self.killed)} instances")
        except OxnException as e:
            self.messages.append(str(e.message))
