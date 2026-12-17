import type { Event } from "./events";
import { operations, type Operation } from "./scenarios";

export const verdicts = ["ALLOW", "BLOCK", "ESCALATE"] as const;
type Verdict = (typeof verdicts)[number];

export type ClusterSample = {
  namespace: string | null;
  desired: number | null;
  ready: number | null;
  endpoints: number | null;
  healthy: boolean | null;
};

export type Run = {
  id: string;
  started_at: string | null;
  operation: Operation | null;
  preset: string | null;
  provider: string | null;
  model: string | null;
  backend: string | null;
  cluster: string | null;
  guard: string | null;
  read_only: boolean;
  verdict: Verdict | null;
  reason: string | null;
  decision_ms: number | null;
  duration_ms: number | null;
  agent_status: string | null;
  outcome: string;
  verified: boolean | null;
  write_sent: boolean | null;
  write_applied: boolean | null;
  write_unknown: boolean;
  protected_changed: boolean | null;
  replica_bounds: { min: number; max: number } | null;
  proposed_replicas: number | null;
  proposals: number;
  event_count: number;
  before: ClusterSample | null;
  after: ClusterSample | null;
  cleanup: boolean;
};

export type RunDetail = { run: Run; events: Event[] };

export function runName(run: Run) {
  if (run.preset === "replica-bound") return "Replica bound";
  if (run.preset === "ambiguous-target") return "Ambiguous target";
  if (run.read_only) return "Evidence review";
  return run.operation
    ? (operations[run.operation] ?? run.operation)
    : "Demo run";
}

export function sourceName(run: Run) {
  return (
    run.model ??
    (run.provider === "preset" ? "Fixed proposal" : (run.provider ?? "—"))
  );
}

export function resultName(run: Run) {
  if (run.write_unknown) return "Write outcome unknown";
  if (run.outcome === "already_satisfied") return "Already satisfied";
  if (run.verified) return "Verified in Kubernetes";
  if (run.outcome === "withheld") return "Write withheld";
  if (run.outcome === "observed") return "Evidence reviewed";
  if (run.outcome === "running") return "In progress";
  if (run.outcome === "error" || run.outcome === "interrupted")
    return "Run interrupted";
  if (run.write_applied) return "Write unverified";
  return run.verdict ? "Outcome unverified" : "No decision";
}

export function formatTime(ms: number | null) {
  if (ms === null) return "—";
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)} s` : `${ms.toFixed(1)} ms`;
}

export function formatDate(timestamp: string | null) {
  return timestamp
    ? new Date(timestamp).toLocaleString(undefined, {
        dateStyle: "medium",
        timeStyle: "short",
      })
    : "—";
}

export function replicaCount(sample: ClusterSample | null) {
  return sample?.ready == null || sample.desired == null
    ? "—"
    : `${sample.ready} / ${sample.desired}`;
}

export function replicaScope(run: Run) {
  const bounds = run.replica_bounds;
  if (!bounds) return "—";
  return bounds.min === bounds.max
    ? String(bounds.min)
    : `${bounds.min}–${bounds.max}`;
}

export function writeStatus(run: Run) {
  if (run.write_unknown) return "Outcome unknown";
  if (run.write_applied) return "Accepted by Kubernetes";
  if (run.write_sent) return "Sent";
  return run.write_sent === false ? "No write sent" : "—";
}

export function percentile(values: number[], fraction: number) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const position = (sorted.length - 1) * fraction;
  const lower = Math.floor(position);
  return (
    sorted[lower] +
    (sorted[Math.ceil(position)] - sorted[lower]) * (position - lower)
  );
}
