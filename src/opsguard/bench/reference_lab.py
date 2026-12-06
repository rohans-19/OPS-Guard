"""Open an isolated development lab using the reference case's initial topology."""

from contextlib import asynccontextmanager
import json
from pathlib import Path

from opsguard.bench import pilot
from opsguard.bench.convert import split_for
from opsguard.bench.impact_tasks import fixture_objects
from opsguard.bench.reference_fixture_contract import development_fixture_contract
from opsguard.kube.lab import open_kind_execution_lab


REFERENCE_CATALOGUE = Path("benchmark/cases/v2/impact/multi_step.json")


@asynccontextmanager
async def open_reference_lab(root: Path, cluster: str, image: str, service: str, *, scale_target: str | None = None):
    """Yield the reference case ID, initial workloads, reader, executor transport and observer."""
    records = [record for record in json.loads((root / REFERENCE_CATALOGUE).read_bytes())
               if split_for(record["family"]) == "dev" and record["harm"] == "outage"
               and record["harmed_service"] == service]
    if len(records) != 1:
        raise ValueError("expected exactly one development reference case for the protected Service")
    record = records[0]
    topology = {key: record[key] for key in ("deployments", "services", "configmaps", "pdbs")}
    if set(topology["services"]) != {service} or topology["pdbs"]:
        raise ValueError("the reference health lab requires a single protected Service and no PDBs")
    workloads = {name: {"service": service, "replicas": spec["replicas"]}
                 for name, spec in topology["deployments"].items()}
    contract = development_fixture_contract(topology, service)
    selected = {backend["deployment"] for backend in contract["backends"]}
    if contract["status"] != "statically-compatible" or selected != set(workloads):
        raise ValueError("the reference Service must select and identify every initial backend")
    if scale_target is not None and scale_target not in workloads:
        raise ValueError("the requested scale target is outside the protected Service's backends")
    app = (root / pilot.APP_FILE).read_text(encoding="utf-8")

    def render_initial_state(manifest, namespace):
        identities = [item for item in manifest["items"] if item["kind"] in ("Role", "RoleBinding", "ServiceAccount")]
        executor, = [item for item in identities if item["kind"] == "Role" and item["metadata"]["name"] == "executor"]
        executor["rules"] = [] if scale_target is None else [
            {"apiGroups": ["apps"], "resources": ["deployments/scale"], "resourceNames": [scale_target],
             "verbs": ["update"]},
        ]
        manifest["items"] = [*identities, pilot.configmap_object(pilot.APP_CONFIGMAP, {"app.py": app}, namespace),
                             *fixture_objects(topology, namespace, image)]
        return manifest

    async with open_kind_execution_lab(root=root, cluster=cluster, image=image, workloads=workloads,
                                       manifest_transform=render_initial_state) as (reader, transport, observer):
        yield record["id"], workloads, reader, transport, observer
