"""Treatments that only observe the SUE"""

from oxn.models.treatment import Treatment
from oxn.models.treatment_params import TreatmentParams
from oxn.treatments.kubernetes import KubernetesTreatment


class EmptyParams(TreatmentParams):
    """Params of empty and empty_kubernetes: none, the duration of the spec entry says how long to observe"""


class EmptyTreatment(Treatment[EmptyParams]):
    """
    Empty treatment to represent a simple observation of response variables

    It changes nothing. With a duration in the spec, it marks that time in the data, for example as a baseline.
    """

    action = "empty"
    Params = EmptyParams

    def clean(self) -> None:
        pass

    def inject(self) -> None:
        pass

    def preconditions(self) -> bool:
        return True


class EmptyKubernetesTreatment(KubernetesTreatment[EmptyParams], EmptyTreatment):
    """
    Empty treatment to represent a simple observation of response variables, on Kubernetes only
    """

    action = "empty_kubernetes"
