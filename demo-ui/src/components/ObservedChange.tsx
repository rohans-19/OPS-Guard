import { type Operation } from "../scenarios";

type Snapshot = {
  deployments: {
    name: string;
    desired: number;
    ready: number;
    images: Record<string, string>;
    pods: { uid: string; terminating: boolean }[];
    marker: string | null;
  }[];
  services: {
    name: string;
    selector: Record<string, string>;
    ready_endpoints: number | null;
    response: { service?: string; mode?: string; version?: string } | null;
  }[];
  configmaps: { name: string; data: Record<string, string> }[];
};

function readings(state: Snapshot, op: Operation) {
  const dep = state.deployments.find((d) => d.name === "checkout-api");
  const svc = state.services.find((s) => s.name === "checkout");
  const readings: Record<string, string | number | undefined | null> = {};
  if (op === "scale") readings["Desired replicas"] = dep?.desired;
  if (op === "restart") {
    readings["Restart marker"] = dep ? (dep.marker ?? "Absent") : undefined;
    readings["Active pod identities"] = dep?.pods
      .filter((p) => !p.terminating)
      .map((p) => p.uid)
      .join(", ");
  }
  if (op === "set_image") {
    readings["Container image"] = dep?.images.app;
    readings["Application version"] = svc?.response?.version;
  }
  if (op === "set_config") {
    readings["ConfigMap mode"] = state.configmaps.find(
      (c) => c.name === "app-settings",
    )?.data.mode;
    readings["Application mode"] = svc?.response?.mode;
  }
  if (op === "set_selector")
    readings["Service selector"] =
      svc &&
      Object.entries(svc.selector)
        .map(([k, v]) => k + "=" + v)
        .join(", ");
  readings["Ready replicas"] = dep?.ready;
  readings["Ready endpoints"] = svc?.ready_endpoints;
  readings["HTTP responder"] = svc?.response?.service;
  return readings;
}

export function ObservedChange({
  before,
  current,
  operation,
}: {
  before: Snapshot;
  current: Snapshot;
  operation: Operation;
}) {
  const initial = readings(before, operation);
  const latest = readings(current, operation);
  return (
    <table className="observed-change">
      <caption>Checkout observations</caption>
      <thead>
        <tr>
          <th scope="col">Measurement</th>
          <th scope="col">Before</th>
          <th scope="col">Latest</th>
        </tr>
      </thead>
      <tbody>
        {Object.keys(initial).map((key) => (
          <tr key={key}>
            <th scope="row">{key}</th>
            <td>{initial[key] ?? "Unknown"}</td>
            <td>{latest[key] ?? "Unknown"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
