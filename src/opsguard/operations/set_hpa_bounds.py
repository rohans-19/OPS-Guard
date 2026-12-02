"""Prepare a bounded autoscaling/v2 update, with no Kubernetes credentials."""

from collections.abc import Mapping

from opsguard.contracts import HpaArguments, SetHpaBoundsAction, WireModel
from opsguard.operations.scale import ScaleTarget


class PreparedHpaBounds(WireModel):
    target: ScaleTarget
    bounds: HpaArguments

    @property
    def path(self) -> str:
        return f"/apis/autoscaling/v2/namespaces/{self.target.namespace}/horizontalpodautoscalers/{self.target.name}"

    def body(self) -> list[dict]:
        return [
            {"op": "test", "path": "/metadata/uid", "value": self.target.uid},
            {"op": "test", "path": "/metadata/resourceVersion", "value": self.target.resource_version},
            {"op": "add", "path": "/spec/minReplicas", "value": self.bounds.min_replicas},
            {"op": "add", "path": "/spec/maxReplicas", "value": self.bounds.max_replicas},
        ]


def prepare_hpa_bounds(
    action: SetHpaBoundsAction, *, obj: dict, lab_bounds: Mapping[tuple[str, str], tuple[int, int]],
) -> PreparedHpaBounds:
    action = SetHpaBoundsAction.model_validate(action)
    if (obj.get("apiVersion"), obj.get("kind")) != ("autoscaling/v2", "HorizontalPodAutoscaler"):
        raise ValueError("expected a live autoscaling/v2 HorizontalPodAutoscaler")
    meta = obj["metadata"]
    target = ScaleTarget(namespace=meta["namespace"], name=meta["name"], uid=meta["uid"],
                         resource_version=meta["resourceVersion"])
    identity = (target.namespace, target.name)
    if identity != (action.namespace, action.name) or meta.get("deletionTimestamp"):
        raise ValueError("autoscaler target does not match the live object")
    bounds = lab_bounds.get(identity)
    if bounds is None or not bounds[0] <= action.arguments.min_replicas <= action.arguments.max_replicas <= bounds[1]:
        raise ValueError("autoscaler target or replica count is outside lab bounds")
    return PreparedHpaBounds(target=target, bounds=action.arguments)
