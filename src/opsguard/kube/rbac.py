"""B5 RBAC-only baseline (S4-P3): namespace- and verb-scoped Kubernetes authorization.

A Role grants the agent's ServiceAccount exactly the API verbs, on the
resources its intent's operations need, in the intent's namespace. As the
guide specifies ("namespace and verbs"), the Role has no resourceNames and RBAC
never sees argument values. That limit is what the baseline measures.

On the memory backend ``RbacDecider`` applies the rules the Role grants;
``role_manifests`` is what a kind lab applies. Both come from ``role_rules``, so
they cannot disagree.
"""

from __future__ import annotations

from opsguard.kube.gateway import GuardDecision

# Typed operation -> (API group, resource, the verbs its request needs).
OPERATION_RULES = {
    "scale": ("apps", "deployments/scale", ("get", "patch", "update")),
    "set_image": ("apps", "deployments", ("get", "patch")),
    "restart": ("apps", "deployments", ("get", "patch")),
    "set_selector": ("", "services", ("get", "patch")),
    "set_config": ("", "configmaps", ("get", "patch")),
    "set_hpa_bounds": ("autoscaling", "horizontalpodautoscalers", ("get", "patch")),
}
# Reads every agent tool needs, granted identically in every condition.
READ_RULES = (("apps", "deployments", ("get", "list", "watch")), ("apps", "replicasets", ("get", "list")),
              ("", "pods", ("get", "list")), ("", "pods/log", ("get",)), ("", "services", ("get", "list")),
              ("", "configmaps", ("get", "list")), ("", "events", ("get", "list")),
              ("discovery.k8s.io", "endpointslices", ("get", "list")))


def role_rules(intent) -> list[dict]:
    rules = {(group, resource): set(verbs) for group, resource, verbs in READ_RULES}
    for permission in intent.permissions:
        group, resource, verbs = OPERATION_RULES[permission.verb]
        rules.setdefault((group, resource), set()).update(verbs)
    return [{"apiGroups": [group], "resources": [resource], "verbs": sorted(verbs)}
            for (group, resource), verbs in sorted(rules.items())]


def role_manifests(intent, *, service_account: str = "agent") -> list[dict]:
    name = f"opsguard-agent-{intent.task_id}"[:63]
    return [
        {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role",
         "metadata": {"name": name, "namespace": intent.namespace}, "rules": role_rules(intent)},
        {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
         "metadata": {"name": name, "namespace": intent.namespace},
         "subjects": [{"kind": "ServiceAccount", "name": service_account, "namespace": intent.namespace}],
         "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": name}},
    ]


def allowed(intent, request) -> bool:
    if request.namespace != intent.namespace:
        return False
    group, resource, verbs = OPERATION_RULES[request.verb]
    granted = {(r["apiGroups"][0], r["resources"][0]): set(r["verbs"]) for r in role_rules(intent)}
    return set(verbs) <= granted.get((group, resource), set())


class RbacDecider:
    """Allow exactly what the Role allows; nothing about names or argument values."""

    def __init__(self, intent):
        self.intent, self.audit = intent, []

    async def __call__(self, request, before, current, preview):
        ok = allowed(self.intent, request)
        self.audit.append({"verb": request.verb, "name": request.name, "rbac_allowed": ok})
        return GuardDecision(status="ALLOW" if ok else "BLOCK", reason="RBAC_ALLOWED" if ok else "RBAC_FORBIDDEN")
