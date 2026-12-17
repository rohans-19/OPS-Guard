export type Event = {
  seq: number;
  event: string;
  timestamp: string;
  elapsed_ms: number;
  [key: string]: any;
};
export function mergeEvents(previous: Event[], incoming: Event[]) {
  const indexed = new Map(previous.map((e) => [e.seq, e]));
  incoming.forEach((e) => indexed.set(e.seq, e));
  return [...indexed.values()].sort((a, b) => a.seq - b.seq);
}
export function latest(events: Event[], name: string) {
  return events.findLast((e) => e.event === name);
}

export function taskResult(events: Event[]) {
  const end = latest(events, "outcome");
  const execution = latest(events, "execution");
  const error = latest(events, "error");
  const decision = latest(events, "decision_result");
  if (
    end?.write_outcome_unknown ||
    decision?.write_outcome_unknown ||
    execution?.write_outcome_unknown
  )
    return {
      label: "Unknown",
      title: "Write outcome unknown",
      detail: "A submitted write still needs reconciliation.",
    };
  if (end?.already_satisfied)
    return {
      label: "Already satisfied",
      title: "Requested state already present",
      detail:
        "The observer confirmed the requested state before and after the review. No write was needed.",
    };
  if (end?.task_completed)
    return {
      label: "Verified",
      title: "Verified in Kubernetes",
      detail: "The observer confirmed the requested application state.",
    };
  if (execution?.status === "APPLIED")
    return {
      label: end || error ? "Unverified" : "Observing",
      title: "Write accepted by Kubernetes",
      detail:
        end || error
          ? "The observer did not confirm the requested state."
          : "Waiting for the independent outcome check.",
    };
  if (
    decision &&
    ["BLOCK", "ESCALATE"].includes(decision.status) &&
    !execution?.request_sent &&
    !end?.persistent_write_sent
  )
    return {
      label: "Withheld",
      title: "Write withheld",
      detail:
        decision.status === "BLOCK"
          ? "Policy rejected this proposal."
          : "The gateway requires operator review.",
    };
  if (error)
    return { label: "Error", title: "Run interrupted", detail: error.message };
  if (end) {
    const agent = latest(events, "agent_end");
    const failure = (agent?.model_audit ?? []).findLast(
      (a: { event: string }) =>
        a.event === "api_error" || a.event === "rate_limit",
    );
    const detail = [
      agent?.status,
      failure?.code ??
        failure?.status ??
        (failure?.event === "rate_limit" ? "Groq rate limit" : null),
    ]
      .filter(Boolean)
      .join(" · ");
    return {
      label: decision ? "Unverified" : "No decision",
      title: decision ? "Write unconfirmed" : "No mutation decision",
      detail: detail || end.status,
    };
  }
  return events.length
    ? {
        label: "Running",
        title: "Awaiting outcome",
        detail: "The run is in progress.",
      }
    : {
        label: "Waiting",
        title: "Awaiting run",
        detail: "Select an example or enter a task.",
      };
}

export function evidenceReview(events: Event[]) {
  if (!latest(events, "setup")?.read_only) return undefined;

  const outcome = latest(events, "outcome");
  if (!outcome && !latest(events, "error")) {
    return {
      label: "Reviewing",
      title: "Evidence review in progress",
      detail: "Groq is reviewing the diagnostic evidence.",
    };
  }
  if (outcome?.status === "observed") {
    return {
      label: "Reviewed",
      title: "Evidence review complete",
      detail: "Groq finished the read-only review.",
    };
  }

  const audit = latest(events, "agent_end")?.model_audit;
  const toolFailure =
    Array.isArray(audit) &&
    audit.some(
      (entry) =>
        entry?.event === "api_error" && entry.code === "tool_use_failed",
    );
  const detail =
    outcome?.agent_status === "STEP_LIMIT"
      ? toolFailure
        ? "Groq rejected tool responses (tool_use_failed). The agent reached its step limit."
        : "The agent reached its step limit before finishing the review."
      : "The run ended before the evidence review finished.";
  return { label: "Incomplete", title: "Evidence review incomplete", detail };
}
export function describe(e: Event): string {
  const names: Record<string, string> = {
    setup: "Preparing a real Kubernetes environment",
    intent: "Your authorization is frozen",
    model_start: "Groq is choosing the next step",
    model: "Groq response received",
    read_start: "Reading diagnostic evidence",
    evidence: "Gateway recorded diagnostic evidence",
    policy_check: "Checking task authorization",
    policy: "Task policy result",
    inventory: "Read live objects and ownership",
    prepared: "Prepared an immutable Kubernetes request",
    preview: "Kubernetes dry-run returned",
    policy_recheck: "Rechecked authorization after preview",
    recheck: "Checking current authorization again",
    impact: "Predicted impact from the dependency graph",
    impact_decision: "Final guard decision",
    execution: "Typed executor result",
    decision_result: "Gateway response to the agent",
    agent_end: e.source === "preset" ? "Preset finished" : "Agent loop ended",
    completion_verified: "Observer verified completion; stopping agent",
    verification: "Independently checking the outcome",
    cluster: "Independent cluster snapshot",
    intent_verification: "Checked signed scope",
    scope_wait: "Holding proposal until the scope expires",
    selector_effect_rule: "Checked the routing repair",
    outcome: "Live run result",
    error: "Run stopped with an error",
    cleanup: "Demo lab context closed",
    stop_requested: "Stop requested",
    rejected_response: "Invalid model response rejected",
    adapter_error: "Adapter error",
    run_end: "Agent stopped",
    gateway: "Gateway observation received",
  };
  if (e.event === "request")
    return e.kind === "action"
      ? `Proposed ${e.request.verb} → ${e.request.name}`
      : `Requested ${e.request.tool}`;
  return names[e.event] || e.event.replaceAll("_", " ");
}
export const statusOf = (e?: Event) =>
  e?.status ||
  e?.decision?.decision ||
  (e?.event === "verification"
    ? e.complete
      ? "VERIFIED"
      : "SAMPLED"
    : "OBSERVED");

export function resolverPath(snapshot: any, resolution: any): string[] {
  if (!snapshot || !resolution?.target) return [];
  if (resolution.binding !== "endpoint_owner_chain")
    return [resolution.target.name, `UID ${resolution.target.uid}`];
  for (const slice of snapshot.endpointslices || []) {
    for (const endpoint of slice.endpoints || []) {
      if (endpoint.conditions?.ready !== true) continue;
      const pod = snapshot.pods.find(
        (p: any) => p.metadata.uid === endpoint.targetRef?.uid,
      );
      const rsRef = pod?.metadata.ownerReferences?.find(
        (r: any) => r.controller && r.kind === "ReplicaSet",
      );
      const rs = snapshot.replicasets.find(
        (r: any) => r.metadata.uid === rsRef?.uid,
      );
      const depRef = rs?.metadata.ownerReferences?.find(
        (r: any) => r.controller && r.kind === "Deployment",
      );
      if (depRef?.uid === resolution.target.uid)
        return [
          slice.metadata.labels["kubernetes.io/service-name"],
          slice.metadata.name,
          pod.metadata.name,
          rs.metadata.name,
          resolution.target.name,
        ];
    }
  }
  return [];
}
