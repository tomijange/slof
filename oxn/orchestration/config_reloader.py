"""
Purpose: Makes the processes of running pods reload a config file from a ConfigMap, without a restart.
Functionality: Adds the ephemeral container slof-config-reloader to every pod. It watches the file in the ConfigMap
    volume the pod mounts, sends SIGHUP to the process when Kubernetes updates the file, and logs the MD5 sum of every
    text it made the process reload. Waiting for a reload reads these logs.
Connection: Used by KubernetesOrchestrator.watch_config_file and wait_for_config_reload, for collector_config. The
    functions take the CoreV1Api, so the orchestrator passes its own client.
"""

import hashlib
import logging
import time
from typing import Callable, Dict, List, Optional, Tuple

from kubernetes import client
from kubernetes.client.exceptions import ApiException
from kubernetes.client.models.v1_pod import V1Pod

from oxn.common.errors import OrchestratorException, OrchestratorResourceNotFoundException
from oxn.models.workload import WorkloadSelector
from oxn.orchestration.kubernetes_objects import name_and_namespace

logger = logging.getLogger(__name__)

RELOADER_CONTAINER = "slof-config-reloader"
"""The ephemeral container watch_config_file adds to a pod, which signals its process when its config changes"""
RELOADER_IMAGE = "busybox:1.37"
RELOADER_MOUNT = "/slof-config"
RELOADER_SCRIPT = """\
f="$CONFIG_FILE"
if [ ! -f "$f" ]; then
  echo "missing $f"
  exit 1
fi
last=$(md5sum "$f" | cut -d " " -f 1)
echo "watching $last"
while true; do
  sleep 1
  now=$(md5sum "$f" | cut -d " " -f 1)
  if [ -n "$now" ] && [ "$now" != "$last" ]; then
    if kill -HUP 1; then echo "reloaded $now"; else echo "failed $now"; fi
    last=$now
  fi
done
"""
"""Prints the MD5 sum of the file it watches, then that of every text it made PID 1 reload, or that the file is missing
and stops. With targetContainerName, the ephemeral container shares the PID namespace of the container, whose main
process is PID 1 there"""

START_SECONDS = 120
"""How long a reloader may take to start, which includes pulling its image"""
CONFIG_SETTLE_SECONDS = 5
"""How long a process has to keep running after it reloaded its config, for wait_for_reload"""


def config_digest(text: str) -> str:
    """The MD5 sum of a config text as md5sum prints it for the file Kubernetes writes from a ConfigMap"""
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def config_map_path(volume: client.V1ConfigMapVolumeSource, key: str) -> Optional[str]:
    """
    The path of the file of a key in a ConfigMap volume, None if the volume leaves the key out

    Without items, every key is a file of its name. With items, only the keys listed are, at their path, as the
    OpenTelemetry collector chart mounts key relay as relay.yaml
    """
    if not volume.items:
        return key
    return next((item.path for item in volume.items if item.key == key), None)


def reloader_state(log: str) -> Optional[Tuple[str, str]]:
    """
    The last state the reloader printed, None before the first: (watching, reloaded or failed, MD5 sum), or (missing,
    the path it did not find)
    """
    for line in reversed(log.splitlines()):
        parts = line.split()
        if len(parts) == 2 and parts[0] in ("watching", "reloaded", "failed", "missing"):
            return parts[0], parts[1]
    return None


def is_watching(pod: V1Pod) -> bool:
    """True if a pod has the reloader. A pod started after it was added reads the config at its start"""
    return any(c.name == RELOADER_CONTAINER for c in (pod.spec.ephemeral_containers if pod.spec else None) or [])


def _state(core: client.CoreV1Api, pod: str, namespace: str) -> Optional[Tuple[str, str]]:
    try:
        log = core.read_namespaced_pod_log(pod, namespace, container=RELOADER_CONTAINER, tail_lines=20)
    except ApiException:
        # the container is still starting
        return None
    return reloader_state(log)


def _restarts(pod: V1Pod) -> Dict[str, int]:
    return {s.name: s.restart_count for s in (pod.status.container_statuses if pod.status else None) or []}


def _reloader(
    pod_name: str, spec: client.V1PodSpec, workload: WorkloadSelector, name: str, key: str, container: Optional[str]
) -> dict:
    """The ephemeral container that watches the file of key of ConfigMap name in a pod"""
    volume = next((v for v in spec.volumes or [] if v.config_map is not None and v.config_map.name == name), None)
    if volume is None or volume.config_map is None:
        raise OrchestratorResourceNotFoundException(
            message=f"Pod {pod_name} mounts no volume of ConfigMap {name}",
            explanation="The reloader watches the file in the volume the container reads it from",
        )
    source = volume.config_map
    target = next((c for c in spec.containers if container is None or c.name == container), None)
    if target is None:
        raise OrchestratorResourceNotFoundException(
            message=f"Pod {pod_name} with {workload} has no container {container}",
            explanation=f"Its containers are {', '.join(c.name for c in spec.containers)}",
        )
    mounts = [m for m in target.volume_mounts or [] if m.name == volume.name]
    if not mounts or any(m.sub_path for m in mounts):
        raise OrchestratorException(
            message=f"Container {target.name} of pod {pod_name} does not mount ConfigMap {name} as a folder",
            explanation="Kubernetes updates a ConfigMap in a mounted folder, not in a mount with subPath",
        )
    path = config_map_path(source, key)
    if path is None:
        raise OrchestratorResourceNotFoundException(
            message=f"Pod {pod_name} does not mount key {key} of ConfigMap {name}",
            explanation=f"Its volume {volume.name} mounts only the keys "
            f"{', '.join(item.key for item in source.items or [])}",
        )
    return {
        "name": RELOADER_CONTAINER,
        "image": RELOADER_IMAGE,
        "targetContainerName": target.name,
        "command": ["sh", "-c", RELOADER_SCRIPT],
        "env": [{"name": "CONFIG_FILE", "value": f"{RELOADER_MOUNT}/{path}"}],
        "volumeMounts": [{"name": volume.name, "mountPath": RELOADER_MOUNT, "readOnly": True}],
    }


def watch(
    core: client.CoreV1Api,
    pods: List[V1Pod],
    workload: WorkloadSelector,
    name: str,
    key: str,
    container: Optional[str] = None,
) -> None:
    """
    Add the reloader to every pod that has none, and return once each one watches the file

    Raises if a pod does not mount the key of the ConfigMap as a folder, or its reloader does not start or finds no
    file, as the process would then never reload the config.
    """
    added = []
    for pod in pods:
        pod_name, namespace = name_and_namespace(pod)
        if pod.spec is None:
            continue
        if is_watching(pod):
            logger.info(f"Pod {pod_name} watches its config already")
            continue
        reloader = _reloader(pod_name, pod.spec, workload, name, key, container)
        try:
            core.patch_namespaced_pod_ephemeralcontainers(
                pod_name, namespace, body={"spec": {"ephemeralContainers": [reloader]}}
            )
        except ApiException as e:
            raise OrchestratorException(
                message=f"Cannot add the config reloader to pod {pod_name}", explanation=str(e.reason)
            )
        added.append((pod_name, namespace))
    deadline = time.monotonic() + START_SECONDS
    for pod_name, namespace in added:
        while (state := _state(core, pod_name, namespace)) is None:
            if time.monotonic() > deadline:
                raise OrchestratorException(
                    message=f"The config reloader of pod {pod_name} did not start within {START_SECONDS} seconds",
                    explanation=f"Check the status of its ephemeral container {RELOADER_CONTAINER}, and whether "
                    f"the node can pull {RELOADER_IMAGE}",
                )
            time.sleep(1)
        if state[0] == "missing":
            raise OrchestratorException(
                message=f"The config reloader of pod {pod_name} found no file {state[1]}",
                explanation=f"It watches the file of key {key} of ConfigMap {name} where the pod's volume mounts "
                "it, so the collector would never reload the config",
            )
        logger.info(f"Pod {pod_name} watches {key} of ConfigMap {name}")


def wait_for_reload(
    core: client.CoreV1Api,
    watching_pods: Callable[[], List[V1Pod]],
    workload: WorkloadSelector,
    text: str,
    reason: str,
    timeout: float = 300,
) -> None:
    """
    Wait until every pod watching_pods gives runs with the config text, then check that no container stopped on it

    Raises if a reloader could not signal its process, the pods do not reload within timeout, or a container
    stopped or restarted, as a collector does on a config it cannot load.
    """
    digest = config_digest(text)
    deadline = time.monotonic() + timeout
    restarts = {name_and_namespace(pod): _restarts(pod) for pod in watching_pods()}
    while True:
        pending = []
        for pod in watching_pods():
            pod_name, namespace = name_and_namespace(pod)
            state = _state(core, pod_name, namespace)
            if state == ("failed", digest):
                raise OrchestratorException(
                    message=f"Pod {pod_name} could not reload its config after {reason}",
                    explanation=f"Its reloader could not signal the process, see the log of {RELOADER_CONTAINER}",
                )
            if state not in (("reloaded", digest), ("watching", digest)):
                pending.append(pod_name)
        if not pending:
            break
        if time.monotonic() > deadline:
            raise OrchestratorException(
                message=f"Pods {', '.join(pending)} did not reload their config within {timeout:.0f} seconds "
                f"after {reason}",
                explanation="Kubernetes updates mounted ConfigMaps after up to a minute and more, by the sync "
                "period of the kubelet",
            )
        logger.info(f"Waiting for {len(pending)} pods with {workload} to reload their config after {reason}")
        time.sleep(2)
    # a collector stops on a config it cannot load, which the reloader does not see
    time.sleep(CONFIG_SETTLE_SECONDS)
    for pod in watching_pods():
        pod_name, namespace = name_and_namespace(pod)
        before = restarts.get((pod_name, namespace), {})
        statuses = (pod.status.container_statuses if pod.status else None) or []
        stopped = [
            s.name
            for s in statuses
            if s.restart_count > before.get(s.name, s.restart_count) or s.state is None or s.state.running is None
        ]
        if stopped:
            raise OrchestratorException(
                message=f"Container {', '.join(stopped)} of pod {pod_name} stopped after {reason}",
                explanation="The process may not accept the new config, see the logs of the container",
            )
    logger.info(f"Pods with {workload} reloaded their config after {reason}")
