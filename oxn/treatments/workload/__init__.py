"""Workload treatments: replicas, resources, image and security context of a deployment of the SUE"""

from oxn.treatments.workload.carbon_autoscale import CarbonAutoscaleTreatment
from oxn.treatments.workload.deployment_image import DeploymentImageTreatment
from oxn.treatments.workload.deployment_resources import DeploymentResourcesTreatment
from oxn.treatments.workload.deployment_scale import DeploymentScaleTreatment
from oxn.treatments.workload.security_context import KubernetesApplySecurityContextTreatment

__all__ = [
    "DeploymentScaleTreatment",
    "DeploymentResourcesTreatment",
    "DeploymentImageTreatment",
    "KubernetesApplySecurityContextTreatment",
    "CarbonAutoscaleTreatment",
]
