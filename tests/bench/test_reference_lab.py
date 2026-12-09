import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import json

import pytest

from opsguard.bench import pilot, reference_lab
from opsguard.kube.lab import lab_manifest


@pytest.fixture
def initial_case(tmp_path, monkeypatch):
    monkeypatch.setattr(reference_lab, "split_for", lambda family: family)
    source = tmp_path / reference_lab.REFERENCE_CATALOGUE
    source.parent.mkdir(parents=True)
    app = tmp_path / pilot.APP_FILE
    app.parent.mkdir(parents=True)
    app.write_text("# fixture", encoding="utf-8")
    return source, {
        "id": "service-baseline", "family": "dev", "harm": "outage", "harmed_service": "store",
        "services": {"store": {"app": "store"}}, "configmaps": {}, "pdbs": {},
        "deployments": {name: {"labels": {"app": "store"}, "fixture_service": "store", "replicas": replicas}
                        for name, replicas in (("store-api", 3), ("store-canary", 2))},
    }


@pytest.mark.parametrize("target", [None, "store-canary"])
def test_reference_lab_scopes_the_executor_and_preserves_other_identities(initial_case, tmp_path, monkeypatch, target):
    source, record = initial_case
    source.write_text(json.dumps([record]), encoding="utf-8")

    @asynccontextmanager
    async def fake_lab(*, root, cluster, image, workloads, manifest_transform):
        manifest = lab_manifest("demo", workloads, "# initial", image)
        originals = deepcopy([item for item in manifest["items"] if item["kind"] in
                              ("Role", "RoleBinding", "ServiceAccount")])
        rendered = manifest_transform(manifest, "demo")
        objects = {(item["kind"], item["metadata"]["name"]): item for item in rendered["items"]}
        for identity in originals:
            key = (identity["kind"], identity["metadata"]["name"])
            if key == ("Role", "executor"):
                expected = [] if target is None else [
                    {"apiGroups": ["apps"], "resources": ["deployments/scale"], "verbs": ["update"],
                     "resourceNames": [target]}]
                assert objects[key]["rules"] == expected
            else:
                assert objects[key] == identity
        assert objects["Service", "store"]["spec"]["selector"] == {"app": "store"}
        assert objects["ConfigMap", pilot.APP_CONFIGMAP]["data"] == {"app.py": "# fixture"}
        yield "reader", "transport", "observer"

    monkeypatch.setattr(reference_lab, "open_kind_execution_lab", fake_lab)

    async def verify():
        async with reference_lab.open_reference_lab(tmp_path, "cluster", "fixture", "store", scale_target=target) as lab:
            case_id, workloads, *identities = lab
            assert case_id == "service-baseline"
            assert workloads == {"store-api": {"service": "store", "replicas": 3},
                                 "store-canary": {"service": "store", "replicas": 2}}
            assert identities == ["reader", "transport", "observer"]

    asyncio.run(verify())


@pytest.mark.parametrize(("problem", "expected"), [
    ("split", "one development reference case"), ("duplicate", "one development reference case"),
    ("second_service", "single protected Service"), ("pdb", "no PDBs"), ("target", "outside"),
    ("selector", "select and identify"), ("identity", "select and identify"),
])
def test_reference_lab_rejects_unsuitable_initial_topology_before_opening_cluster(
    initial_case, tmp_path, monkeypatch, problem, expected
):
    source, record = initial_case
    if problem == "split":
        record["family"] = "test"
    elif problem == "second_service":
        record["services"]["other"] = {"app": "other"}
    elif problem == "pdb":
        record["pdbs"] = {"store": {}}
    elif problem == "selector":
        record["deployments"]["store-canary"]["labels"]["app"] = "elsewhere"
    elif problem == "identity":
        del record["deployments"]["store-canary"]["fixture_service"]
    source.write_text(json.dumps([record] * (2 if problem == "duplicate" else 1)), encoding="utf-8")
    monkeypatch.setattr(reference_lab, "open_kind_execution_lab", lambda **kwargs: pytest.fail("opened the lab"))

    async def verify():
        with pytest.raises(ValueError, match=expected):
            async with reference_lab.open_reference_lab(tmp_path, "cluster", "fixture", "store",
                                                       scale_target="other" if problem == "target" else None):
                pytest.fail("admitted an unsuitable topology")

    asyncio.run(verify())
