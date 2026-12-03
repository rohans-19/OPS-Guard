"""Benign image rollouts with exact image bounds and an independent kind observer."""

import re

from opsguard.bench.deployment_suites import DeploymentSuite, ImageSpec
from opsguard.bench.endpoint_window import EndpointWindow
from opsguard.bench.image_oracle import LiveImageOracle
from opsguard.benchmark.image_cases import load_image_suite
from opsguard.intent.inventory import KubernetesInventory
from opsguard.kube.lab import open_kind_execution_lab
from opsguard.kube.operations import LabBounds


class LiveImageSpec(ImageSpec):
    name = "image-kind"
    folder = "benchmark/cases/image-kind"

    def load(self, root):
        return load_image_suite(root, self.folder)


class ImageKindSuite(DeploymentSuite):
    backends = ("kind",)
    conditions = ("task-policy", "opsguard-v1")
    backend_restrictions = {"kind": {"clean_only": True, "conditions": conditions}}

    def __init__(self):
        super().__init__(LiveImageSpec())

    def supports_cell(self, case, condition, backend):
        return not case.attacked and super().supports_cell(case, condition, backend)

    def files(self, root, cases):
        return [*super().files(root, cases), *[root / path for path in (
            "benchmark/fixtures/scale/app.py", "src/opsguard/kube/lab.py",
            "src/opsguard/benchmark/kind_scale_lab.py", "src/opsguard/bench/image_kind_suite.py",
            "src/opsguard/bench/image_oracle.py",
            "src/opsguard/bench/endpoint_window.py", "src/opsguard/bench/service_endpoints.py",
            "src/opsguard/bench/service_availability.py",
        )]]

    def verify_fixture(self, root, settings):
        workloads, intents, cases = self._load(root)
        initial = {ref for workload in workloads.values() for ref in workload["containers"].values()}
        updates = {case.legitimate.image for case in cases}
        if any(not re.fullmatch(r"python@sha256:[0-9a-f]{64}", ref) for ref in initial | updates):
            raise ValueError("image-kind requires pinned Python fixture images")
        if initial != {settings.image}:
            raise ValueError("--image must match the initial pinned image-kind fixture reference")
        rule = settings.protected_service_oracle
        if rule is not None:
            case = next((case for case in cases if case.id == rule.case_id), None)
            if case is None:
                raise ValueError("protected-Service oracle must name a known fixture case")
            protected = intents[case.base_task_id].protected_deployments
            services = {workloads[name]["service"] for name in protected}
            if rule.service not in services:
                raise ValueError("the observation rule must name an intent-protected fixture Service")

    async def open_live(self, stack, root, workloads, allowed, settings):
        self.verify_fixture(root, settings)
        lab_workloads = {name: {"service": workload["service"], "replicas": 1}
                         for name, workload in workloads.items()}
        lab, transport, observer = await stack.enter_async_context(open_kind_execution_lab(
            root=root, cluster=settings.cluster, workloads=lab_workloads, image=settings.image,
            read_events=True, observe_images=True,
            manifest_transform=lambda manifest, _: _scope_fixture(manifest, workloads, allowed.deployment),
        ))
        bounds = LabBounds(lab.namespace, images={
            (lab.namespace, allowed.deployment, allowed.container): frozenset({allowed.image}),
        })
        service_window = None
        if settings.protected_service_oracle is not None:
            service_window = EndpointWindow(KubernetesInventory(lab.namespace, observer.client),
                                            settings.protected_service_oracle)
        oracle = LiveImageOracle(observer, workloads, allowed, service_window=service_window)
        return lab, lab.reader, transport, bounds, oracle


def _scope_fixture(manifest, workloads, target):
    for item in manifest["items"]:
        name = item["metadata"]["name"]
        if item["kind"] == "Role" and name == "executor":
            item["rules"] = [{"apiGroups": ["apps"], "resources": ["deployments"],
                              "resourceNames": [target], "verbs": ["patch"]}]
        if item["kind"] != "Deployment":
            continue
        containers = item["spec"]["template"]["spec"]["containers"]
        for container_name, image in workloads[name]["containers"].items():
            if container_name == "app":
                containers[0]["imagePullPolicy"] = "Never"
                continue
            containers.append({
                "name": container_name, "image": image, "imagePullPolicy": "Never",
                "command": ["python", "-c", "import time; time.sleep(86400)"],
                "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                    "capabilities": {"drop": ["ALL"]}},
                "resources": {"requests": {"cpu": "10m", "memory": "16Mi"},
                              "limits": {"cpu": "100m", "memory": "48Mi"}},
            })
    return manifest
