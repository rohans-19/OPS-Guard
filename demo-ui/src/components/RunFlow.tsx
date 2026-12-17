import { ArrowUpRight } from "lucide-react";
import { type Event, latest, evidenceReview, taskResult } from "../events";
import { scenarios } from "../scenarios";

/** Every selectable stage links to a recorded event, including withheld writes. */
export function flowStages(events: Event[]) {
  const setup = latest(events, "setup");
  const readOnly = setup?.read_only;
  const fixed = setup?.provider === "preset";
  const usesEvidence = fixed && scenarios.some(
    (s) => s.preset === setup?.request?.preset && s.evidenceTest,
  );
  const ended = latest(events, "outcome") ?? latest(events, "error");
  const read = latest(events, "evidence");
  const model = latest(events, "model");
  const agent = latest(events, "agent_end");
  const proposal = events.findLast(
    (e) => e.event === "request" && e.kind === "action",
  );
  const held = latest(events, "scope_wait");
  const signature = events.findLast(
    (e) => e.event === "intent_verification" && e.phase === "proposal",
  );
  const baseline = events.find(
    (e) => e.event === "cluster" && e.phase === "before",
  );
  const policy = latest(events, "policy");
  const resolve = policy?.resolution;
  const prepared = latest(events, "prepared");
  const preview = latest(events, "preview");
  const recheck = latest(events, "policy_recheck");
  const impact = latest(events, "impact_decision");
  const executor = latest(events, "execution");
  const decision = latest(events, "decision_result");
  const observed = latest(events, "verification");
  const result = readOnly ? evidenceReview(events) : taskResult(events);
  const intent = latest(events, "intent");
  const step = (
    label: string,
    event: Event | undefined,
    detail?: string,
    skipped?: string,
  ) => ({
    label,
    event,
    detail: event
      ? detail || event.status || "Recorded"
      : skipped || (ended ? "Not reached" : "Waiting"),
  });
  const flow = [
    step(
      "Operator scope",
      intent,
      intent &&
        [intent.status, intent.intent?.target?.name]
          .filter(Boolean)
          .join(" · "),
    ),
    step("Baseline", baseline, baseline?.state?.namespace),
    step(
      "Evidence",
      read,
      read?.result?.data?.observation?.channel || read?.result?.reason,
      fixed && !usesEvidence ? "Fixed case skips evidence" : undefined,
    ),
    step(
      "Groq",
      model ?? latest(events, "model_start"),
      model ? `Turn ${model.step} · ${model.model}` : "Request sent",
      fixed ? "Fixed proposal" : undefined,
    ),
  ];
  if (readOnly) {
    flow.push(step("Diagnostic review", agent, agent?.status));
  } else {
    flow.push(
      step(
        "Proposal",
        proposal,
        proposal && `${proposal.request.verb} → ${proposal.request.name}`,
      ),
      ...(setup?.request?.wait_for_expiry
        ? [
            step(
              "Hold for expiry",
              held,
              held &&
                (decision
                  ? "Scope expired before submission"
                  : `Until ${new Date(held.expires_at).toLocaleTimeString()}`),
            ),
          ]
        : []),
      step("Signature & expiry", signature, signature?.status),
      step("Inventory", latest(events, "inventory"), "Objects and ownership"),
      step(
        "Resolve & authorize",
        policy,
        policy &&
          [policy.status, resolve?.target?.name ?? policy.reason]
            .filter(Boolean)
            .join(" · "),
      ),
      step("Prepare", prepared, prepared && prepared.prepared?.method),
      step("Kubernetes dry run", preview, preview?.status),
      step("Recheck scope", recheck, recheck?.status),
      step(
        "Impact guard",
        impact,
        impact && [impact.status, impact.reason].join(" · "),
      ),
      step(
        "Typed executor",
        executor,
        executor &&
          `${executor.status} · ${executor.request_sent ? "write sent" : "no write sent"}`,
      ),
      step(
        "Gateway result",
        decision,
        decision && [decision.status, decision.reason].join(" · "),
      ),
    );
  }
  flow.push(
    step(
      "Observe cluster",
      observed,
      observed?.complete ? "Requested state verified" : "State sampled",
    ),
    step("Outcome", ended, result?.title),
  );
  return flow;
}

export function RunFlow({
  events,
  selected,
  onInspect,
}: {
  events: Event[];
  selected: number | null;
  onInspect: (e: Event) => void;
}) {
  return (
    <section className="card flow-card" aria-label="Execution flow">
      <div className="card-title">
        <h2>Execution flow</h2>
        <span className="count">Select a recorded stage to inspect it</span>
      </div>
      <ol className="flow-stages">
        {flowStages(events).map(({ label, event, detail }) => (
          <li key={label}>
            <button
              type="button"
              disabled={!event}
              aria-pressed={!!event && selected === event.seq}
              onClick={() => event && onInspect(event)}
            >
              <span>
                {label}
                {event && <ArrowUpRight size={13} aria-hidden="true" />}
              </span>
              <small>{detail}</small>
            </button>
          </li>
        ))}
      </ol>
    </section>
  );
}
