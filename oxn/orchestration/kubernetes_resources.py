"""
Purpose: Compares and patches the requests and limits of containers, and reads whether a pod runs with them.
Functionality: Builds strategic merge patches of resources that leave equal quantities alone, and reads the conditions
    and container statuses the kubelet reports while it resizes a pod in place.
Connection: Used by KubernetesOrchestrator.set_resources, resize_instances and wait_for_resize.
"""

from typing import Dict, Optional, Tuple

from kubernetes import client
from kubernetes.client.models.v1_pod import V1Pod
from kubernetes.utils import parse_quantity

from oxn.models.workload import ContainerResources
from oxn.orchestration.kubernetes_objects import name_and_namespace


def resources_patch(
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
        if same_quantities(before, after):
            continue
        values: Dict[str, Optional[str]] = {name: None for name in before if name not in after}
        values.update(after)
        patch[kind] = values
    return patch


def same_quantities(first: Dict[str, str], second: Dict[str, str]) -> bool:
    """True if two maps of resources hold the same quantities, such as 1 and 1000m CPU"""
    if set(first) != set(second):
        return False
    try:
        return all(parse_quantity(first[name]) == parse_quantity(second[name]) for name in first)
    except ValueError:
        return first == second


RESIZE_CONDITIONS = ("PodResizePending", "PodResizeInProgress")
"""Conditions a pod has while the kubelet has not applied its new resources yet"""


def resize_state(pod: V1Pod) -> Optional[Tuple[bool, str]]:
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
            if not same_quantities(spec_values, status_values):
                return False, f"pod {name}: container {container.name} still runs with {kind} {status_values}"
    return None
