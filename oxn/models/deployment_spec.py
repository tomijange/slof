"""
The deployment section of the experiment spec: Helm releases, plain manifests and images, as ordered steps
"""

import json
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from pydantic import BeforeValidator, Field, ValidationInfo, field_validator

from oxn.models.spec_model import SpecModel, flatten_entry
from oxn.models.treatment_params import resolve_spec_path

DEFAULT_TIMEOUT = "15m"
"""Default time to wait for a single deployment step"""


class HelmRelease(SpecModel):
    """A helm chart installed as one deployment step"""

    kind: Literal["helm"] = "helm"
    release: str
    chart: str
    namespace: str
    repo: Optional[str] = None
    version: Optional[str] = None
    values: List[str] = Field(default_factory=list)
    set: Dict[str, Any] = Field(default_factory=dict)
    """Individual value overrides, applied after all values files"""
    timeout: str = DEFAULT_TIMEOUT

    @field_validator("values")
    @classmethod
    def _values_next_to_the_spec(cls, values: List[str], info: ValidationInfo) -> List[str]:
        return [resolve_spec_path(path, info) for path in values]

    def install_command(self) -> List[str]:
        command = ["helm", "upgrade", "--install", self.release, self.chart]
        if self.repo:
            command += ["--repo", self.repo]
        if self.version:
            command += ["--version", self.version]
        command += ["--namespace", self.namespace, "--create-namespace"]
        for path in self.values:
            command += ["--values", path]
        for key, value in self.set.items():
            command += ["--set-json", f"{key}={json.dumps(value)}"]
        command += ["--wait", "--timeout", self.timeout]
        return command

    def status_command(self) -> List[str]:
        return ["helm", "status", self.release, "--namespace", self.namespace]

    def uninstall_command(self) -> List[str]:
        return ["helm", "uninstall", self.release, "--namespace", self.namespace, "--wait", "--timeout", self.timeout]

    def __str__(self):
        return f"helm release {self.namespace}/{self.release}"


class Manifests(SpecModel):
    """Plain kubernetes manifests applied with kubectl as one deployment step"""

    kind: Literal["manifests"] = "manifests"
    paths: List[str]
    namespace: Optional[str] = None
    wait_for: List[str] = Field(default_factory=list)
    """Resources like deployment/elasticsearch whose rollout must finish before the next step starts"""
    timeout: str = DEFAULT_TIMEOUT

    @field_validator("paths")
    @classmethod
    def _paths_next_to_the_spec(cls, paths: List[str], info: ValidationInfo) -> List[str]:
        return [resolve_spec_path(path, info) for path in paths]

    def _namespace_args(self) -> List[str]:
        return ["--namespace", self.namespace] if self.namespace else []

    def apply_commands(self) -> List[List[str]]:
        return [["kubectl", "apply", *self._namespace_args(), "-f", path] for path in self.paths]

    def wait_commands(self) -> List[List[str]]:
        return [
            ["kubectl", "rollout", "status", *self._namespace_args(), resource, f"--timeout={self.timeout}"]
            for resource in self.wait_for
        ]

    def delete_commands(self) -> List[List[str]]:
        return [
            ["kubectl", "delete", *self._namespace_args(), "-f", path, "--ignore-not-found", "--wait"]
            for path in reversed(self.paths)
        ]

    def __str__(self):
        return f"manifests {', '.join(self.paths)}"


def has_pinned_tag(name: str) -> bool:
    """True if an image reference ends in a tag other than latest, or a digest"""
    last = name.rsplit("/", 1)[-1]
    if "@" in last:
        return True
    return ":" in last and last.rsplit(":", 1)[1] not in ("", "latest")


class ImageBuild(SpecModel):
    """
    A container image built with docker buildx and made available to the cluster, as one deployment step

    The step only builds and delivers the image. A treatment such as deployment_image, or the values of a Helm step,
    makes pods use it.
    """

    kind: Literal["image"] = "image"
    name: str
    """The image reference the pods use, with a tag other than latest, like ghcr.io/me/recommendation-rust:0.1.0"""
    context: str
    """The folder to build"""
    dockerfile: Optional[str] = None
    """The Dockerfile, by default the Dockerfile in context"""
    build_args: Dict[str, str] = Field(default_factory=dict)
    delivery: Literal["push", "import"] = "push"
    """push: push the image to the registry in name, the nodes pull it from there. import: import it into the
    containerd of every node through a short-lived privileged pod, without a registry"""
    platforms: List[str] = Field(default_factory=list)
    """For push, the platforms to build, like linux/amd64. By default, and always for import, the ones of the nodes"""

    @field_validator("context", "dockerfile")
    @classmethod
    def _paths_next_to_the_spec(cls, path: Optional[str], info: ValidationInfo) -> Optional[str]:
        return None if path is None else resolve_spec_path(path, info)

    @field_validator("name")
    @classmethod
    def _pinned(cls, name: str) -> str:
        # Kubernetes pulls latest images on every start, which fails for imported images and is not reproducible
        if not has_pinned_tag(name):
            raise ValueError(f"Expected an image with a tag other than latest, like {name.split(':')[0]}:0.1.0")
        return name

    @field_validator("platforms")
    @classmethod
    def _platforms_only_for_push(cls, platforms: List[str], info: ValidationInfo) -> List[str]:
        if platforms and info.data.get("delivery") == "import":
            raise ValueError("An imported image is built for the platform of each node, leave out platforms")
        return platforms

    def build_command(self, platforms: List[str], output: str) -> List[str]:
        command = ["docker", "buildx", "build", "--platform", ",".join(platforms), "--tag", self.name]
        if self.dockerfile:
            command += ["--file", self.dockerfile]
        for key, value in self.build_args.items():
            command += ["--build-arg", f"{key}={value}"]
        return command + ["--output", output, self.context]

    def push_command(self, platforms: List[str]) -> List[str]:
        """Build for the platforms and push to the registry in name"""
        return self.build_command(platforms, "type=registry")

    def archive_command(self, platform: str, path: str) -> List[str]:
        """Build for one platform into an image archive at path, which ctr images import reads"""
        return self.build_command([platform], f"type=docker,dest={path}")

    def __str__(self):
        return f"image {self.name}"


DeploymentStep = Annotated[
    Union[HelmRelease, Manifests, ImageBuild],
    Field(discriminator="kind"),
    BeforeValidator(flatten_entry("kind")),
]


class Namespace(SpecModel):
    """A namespace owned by the experiment, deleted on teardown"""

    name: str
    labels: Dict[str, str] = Field(default_factory=dict)


class DeploymentDescription(SpecModel):
    """
    The deployment section: Helm releases, plain manifests and images that make up the SUE and its observability stack

    The section looks like this (see experiments/ for complete examples):

        deployment:
          namespaces:
            - name: system-under-evaluation
              labels: {istio-injection: enabled}
          steps:
            - helm:
                release: astronomy-shop
                chart: opentelemetry-demo
                repo: https://open-telemetry.github.io/opentelemetry-helm-charts
                version: 0.42.6
                namespace: system-under-evaluation
                values: [../deployments/values/values_opentelemetry_demo.yaml]
                set: {components.recommendation.resources.limits.cpu: 500m}
            - manifests:
                paths: [../k8s/elasticsearch/]
                namespace: system-under-evaluation
                wait_for: [deployment/elasticsearch]
            - image:
                name: slof.local/recommendation-rust:0.1.0
                context: images/recommendation-rust
                delivery: import

    Relative paths are resolved against the folder of the spec file, like the other paths in an experiment spec.
    """

    namespaces: List[Namespace] = Field(default_factory=list)
    steps: List[DeploymentStep]
    """The ordered deployment steps"""
