"""
Purpose: Creates and deletes single Kubernetes objects from a manifest.
Functionality: Supports Deployments, ConfigMaps, Services and the ServiceMonitors of the Prometheus operator, and
    replaces an object that exists already.
Connection: Used by KubernetesOrchestrator.deploy_yaml and delete_yaml, for the in-cluster Locust and its monitor.
"""

import logging
from functools import partial
from typing import Any, Callable, Tuple

import yaml
from kubernetes import client
from kubernetes.client.exceptions import ApiException

from oxn.common.errors import OrchestratorException

logger = logging.getLogger(__name__)

SERVICE_MONITOR = {"group": "monitoring.coreos.com", "version": "v1", "plural": "servicemonitors"}
"""The API of the ServiceMonitors of the Prometheus operator"""


def deploy(core: client.CoreV1Api, apps: client.AppsV1Api, custom: client.CustomObjectsApi, yaml_str: str) -> Any:
    """
    Create the Deployment, ConfigMap, Service or ServiceMonitor a manifest describes, replacing one with the same name

    Args:
        yaml_str: The manifest

    """
    body = _load_manifest(yaml_str)
    create, remove, kind = _manifest_calls(core, apps, custom, body)
    name, namespace = body["metadata"]["name"], body["metadata"]["namespace"]
    try:
        return create(body=body, namespace=namespace)
    except ApiException as e:
        if "already exists" not in str(e):
            raise OrchestratorException(message=f"Error while deploying {kind} {name}", explanation=str(e))
    logger.warning(f"{kind} {name} already exists in namespace {namespace}. Deleting it and creating it again.")
    try:
        remove(name=name, namespace=namespace)
        response = create(body=body, namespace=namespace)
    except ApiException as e:
        raise OrchestratorException(message=f"Error while deploying {kind} {name}", explanation=str(e))
    logger.info(f"{kind} {name} in namespace {namespace} has been deleted and created again successfully")
    return response


def delete(core: client.CoreV1Api, apps: client.AppsV1Api, custom: client.CustomObjectsApi, yaml_str: str) -> Any:
    """
    Delete the Deployment, ConfigMap, Service or ServiceMonitor a manifest describes

    Args:
        yaml_str: The manifest

    """
    body = _load_manifest(yaml_str)
    _, remove, kind = _manifest_calls(core, apps, custom, body)
    name = body["metadata"]["name"]
    try:
        return remove(name=name, namespace=body["metadata"]["namespace"])
    except ApiException as e:
        raise OrchestratorException(message=f"Error while deleting {kind} {name}", explanation=str(e))


def _load_manifest(yaml_str: str) -> dict:
    try:
        body = yaml.safe_load(yaml_str)
    except yaml.YAMLError as e:
        raise OrchestratorException(message="Error while loading yaml file", explanation=str(e))
    if not isinstance(body, dict):
        raise OrchestratorException(message="Error while loading yaml file", explanation="It holds no manifest")
    return body


def _manifest_calls(
    core: client.CoreV1Api, apps: client.AppsV1Api, custom: client.CustomObjectsApi, body: dict
) -> Tuple[Callable[..., Any], Callable[..., Any], str]:
    """Return the create and delete calls of the API for the kind of a manifest, and the kind"""
    kind = body.get("kind")
    calls = {
        "Deployment": (apps.create_namespaced_deployment, apps.delete_namespaced_deployment),
        "ConfigMap": (core.create_namespaced_config_map, core.delete_namespaced_config_map),
        "Service": (core.create_namespaced_service, core.delete_namespaced_service),
        "ServiceMonitor": (
            partial(custom.create_namespaced_custom_object, **SERVICE_MONITOR),
            partial(custom.delete_namespaced_custom_object, **SERVICE_MONITOR),
        ),
    }
    if kind not in calls:
        raise OrchestratorException(
            message=f"Cannot deploy manifests of kind {kind}",
            explanation=f"Supported kinds are {', '.join(calls)}",
        )
    create, delete = calls[kind]
    return create, delete, kind
