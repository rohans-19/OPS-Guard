"""Audit declared application edges against Kubernetes-visible fixture facts."""

import argparse
import json
from pathlib import Path

from opsguard.impact.graph import EffectGraph
from opsguard.impact.state import ClusterState
from opsguard.impact.validate import get_fixture


def audit_fixture(fixture):
    namespace = "topology-audit"
    objects = fixture.manifest(namespace, "audit")
    state = ClusterState.from_objects(namespace, objects, read={obj["kind"] for obj in objects})
    graph = EffectGraph(state, fixture.topology).graph
    static = {(src.name, dst.name) for src, dst, edge in graph.edges(data=True)
              if src.kind == "ConfigMap" and dst in state.workloads() and edge["source"] == "static"
              and edge["type"] in {"mounts", "env"}}
    declared = {(setting.configmap, setting.consumer) for setting in fixture.topology.settings}
    workloads = {ref.name for ref in state.workloads()}
    services = {ref.name for ref in state.items("Service")}
    declared_calls = {(edge.caller, edge.service) for edge in fixture.topology.calls}
    address_hints = set()
    for ref, workload in state.workloads().items():
        template = workload["spec"].get("template", {})
        for container in template.get("spec", {}).get("containers", ()):
            for env in container.get("env", ()):
                if not env["name"].endswith("_ADDR"):
                    continue
                host, separator, port = env.get("value", "").rpartition(":")
                if separator and port.isdigit() and host in services:
                    address_hints.add((ref.name, host))
    return {
        "fixture": fixture.name,
        "pod_spec_configmap_workload_pairs": sorted(static),
        "declared_setting_pairs": sorted(declared),
        "explicit_references_without_setting_contract": sorted(static - declared),
        "declared_pairs_without_explicit_reference": sorted(declared - static),
        "call_declarations": len(fixture.topology.calls),
        "configured_service_address_hints": sorted(address_hints),
        "address_hints_without_call_declaration": sorted(address_hints - declared_calls),
        "call_declarations_with_missing_endpoint": sorted((edge.caller, edge.service)
                for edge in fixture.topology.calls if edge.caller not in workloads or edge.service not in services),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", action="append", required=True)
    parser.add_argument("--boutique-manifest", type=Path)
    args = parser.parse_args()
    if "online-boutique" in args.fixture and args.boutique_manifest is None:
        parser.error("provide the locked Online Boutique manifest")
    print(json.dumps([audit_fixture(get_fixture(name, args.boutique_manifest)) for name in args.fixture], indent=2))


if __name__ == "__main__":
    main()
