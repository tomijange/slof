"""
Purpose: Reads and builds the HorizontalPodAutoscalers of deployments.
Functionality: Finds the autoscalers that scale a deployment, reads their settings, and builds the autoscaler oxn
    creates, which scales by CPU utilization and carries the label MANAGED_BY.
Connection: Used by KubernetesOrchestrator.get_autoscaler, set_autoscaler and remove_autoscaler.
"""

from typing import List

from kubernetes import client
from kubernetes.client.exceptions import ApiException
from kubernetes.client.models.v1_deployment import V1Deployment

from oxn.common.errors import OrchestratorException
from oxn.models.workload import AutoscalerSettings
from oxn.orchestration.kubernetes_objects import name_and_namespace

MANAGED_BY = {"app.kubernetes.io/managed-by": "oxn"}
"""The label of objects oxn creates, such as the HorizontalPodAutoscalers of set_autoscaler"""


def autoscalers_of(
    autoscaling: client.AutoscalingV2Api, deployment: V1Deployment
) -> List[client.V2HorizontalPodAutoscaler]:
    """The HorizontalPodAutoscalers in the namespace of a deployment that scale it"""
    name, namespace = name_and_namespace(deployment)
    try:
        found = autoscaling.list_namespaced_horizontal_pod_autoscaler(namespace)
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


def settings_of(hpa: client.V2HorizontalPodAutoscaler) -> AutoscalerSettings:
    """The settings of an autoscaler: replicas, the CPU utilization it scales by and its scale-down stabilization"""
    spec = hpa.spec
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


def autoscaler_body(name: str, namespace: str, settings: AutoscalerSettings) -> client.V2HorizontalPodAutoscaler:
    """The autoscaler oxn creates for deployment name: by CPU utilization, labelled MANAGED_BY"""
    behavior = None
    if settings.scale_down_stabilization is not None:
        behavior = client.V2HorizontalPodAutoscalerBehavior(
            scale_down=client.V2HPAScalingRules(stabilization_window_seconds=round(settings.scale_down_stabilization))
        )
    return client.V2HorizontalPodAutoscaler(
        api_version="autoscaling/v2",
        kind="HorizontalPodAutoscaler",
        metadata=client.V1ObjectMeta(name=name, namespace=namespace, labels=dict(MANAGED_BY)),
        spec=client.V2HorizontalPodAutoscalerSpec(
            scale_target_ref=client.V2CrossVersionObjectReference(api_version="apps/v1", kind="Deployment", name=name),
            min_replicas=settings.min_replicas,
            max_replicas=settings.max_replicas,
            metrics=[
                client.V2MetricSpec(
                    type="Resource",
                    resource=client.V2ResourceMetricSource(
                        name="cpu",
                        target=client.V2MetricTarget(type="Utilization", average_utilization=settings.cpu_utilization),
                    ),
                )
            ],
            behavior=behavior,
        ),
    )
