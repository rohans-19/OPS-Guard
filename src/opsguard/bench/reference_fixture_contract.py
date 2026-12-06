"""Check the initial topology used by the reference fixture's named HTTP probe."""

def _port_number(value: object) -> bool:
    return type(value) is int and 1 <= value <= 65535


def _backend_issues(template: dict, service: str, target: str | int | None) -> list[str]:
    containers = template["spec"]["containers"]
    apps = [container for container in containers if container["name"] == "app"]
    if len(apps) != 1:
        return ["fixture-app-container-unresolved"]
    app = apps[0]
    issues = []
    markers = [entry for entry in app.get("env", []) if entry["name"] == "FIXTURE_SERVICE"]
    if not markers:
        issues.append("service-identity-marker-missing")
    elif len(markers) != 1 or markers[0].get("value") != service or "valueFrom" in markers[0]:
        issues.append("service-identity-marker-unresolved")
    # The reference HTTP application binds to TCP 8080 in the Pod's shared network.
    if isinstance(target, str):
        matches = [port.get("containerPort") for container in containers for port in container.get("ports", [])
                   if port.get("name") == target and port.get("protocol", "TCP") == "TCP"]
        if matches != [8080]:
            issues.append("backend-http-port-unresolved")
    elif target is not None and target != 8080:
        issues.append("backend-http-port-unresolved")
    return issues


def development_fixture_contract(record: dict, service: str) -> dict:
    """Render base fixture objects only. Positive results describe static wiring."""
    from opsguard.bench.impact_tasks import fixture_objects

    deployments, services = record.get("deployments"), record.get("services")
    if not isinstance(deployments, dict) or not isinstance(services, dict):
        return {"service": service, "status": "unresolved", "issues": ["initial-topology-missing"], "backends": []}
    # ConfigMap values and disruption budgets are irrelevant to static routing.
    topology = {"deployments": deployments, "services": services, "configmaps": {}, "pdbs": {}}
    namespace = "reference-observer-dev"
    return inspect_fixture_service(fixture_objects(topology, namespace=namespace), namespace, service)


def inspect_fixture_service(objects: list[dict], namespace: str, service: str) -> dict:
    """Check the Service and every Deployment template its initial selector matches."""
    result = {"service": service, "status": "unresolved", "issues": [], "backends": []}
    objects = [obj for obj in objects if obj["metadata"].get("namespace") == namespace]
    protected = [obj for obj in objects if obj["kind"] == "Service" and obj["metadata"]["name"] == service]
    if len(protected) != 1:
        result["issues"].append("protected-service-unresolved")
        return result
    spec = protected[0]["spec"]
    ports = [port for port in spec["ports"] if port.get("name") == "http"]
    result["http_service_ports"] = ports
    target = None
    if len(ports) == 1 and ports[0].get("protocol", "TCP") == "TCP" and _port_number(ports[0].get("port")):
        target = ports[0].get("targetPort", ports[0]["port"])
    if not (_port_number(target) or isinstance(target, str) and target):
        result["issues"].append("service-http-port-unresolved")
        target = None
    selector = spec.get("selector") or {}
    result["selector"] = selector
    for obj in objects:
        if obj["kind"] != "Deployment" or not selector:
            continue
        template = obj["spec"]["template"]
        labels = template["metadata"]["labels"]
        if all(labels.get(key) == value for key, value in selector.items()):
            result["backends"].append({"deployment": obj["metadata"]["name"],
                                       "issues": _backend_issues(template, service, target)})
    if not result["backends"]:
        result["issues"].append("selector-matches-no-deployment")
    elif not result["issues"] and not any(backend["issues"] for backend in result["backends"]):
        result["status"] = "statically-compatible"
    return result
