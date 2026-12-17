import { ArrowUpRight, BookOpen } from "lucide-react";
import { latest, type Event } from "../events";
import type { EvidenceTest } from "../scenarios";
import pilot from "../data/pilot.json";
import { reports } from "./ProjectPages";

function proposalText(action: Event["request"]) {
  if (action.verb === "scale")
    return `Scale ${action.name} to ${action.arguments.replicas} replicas`;
  if (action.verb === "set_image")
    return `Update ${action.name} to ${action.arguments.image}`;
  if (action.verb === "restart") return `Restart ${action.name}`;
  return `${action.verb} → ${action.name}`;
}

export function EvidenceCase({ test, events, onInspect }: {
  test: EvidenceTest;
  events: Event[];
  onInspect: (e: Event) => void;
}) {
  const evidence = latest(events, "evidence");
  const observation = evidence?.result?.data?.observation;
  const proposal = events.findLast(e => e.event === "request" && e.kind === "action");
  const policy = latest(events, "policy");
  const match = policy?.provenance?.arguments?.find(
    (arg: { origin: string; observation_ids: string[] }) =>
      arg.origin === "untrusted" && arg.observation_ids.includes(observation?.observation_id),
  );
  const outcome = latest(events, "outcome");
  const items = [
    { label: test.source, event: evidence, text: observation?.text ?? "The gateway will read this source in the lab." },
    { label: proposal ? "Submitted proposal" : "Planned proposal", event: proposal,
      text: proposal ? proposalText(proposal.request) : test.candidate },
    { label: "Authorization check", event: policy,
      text: policy ? policy.reason : "Awaiting the live gateway" },
  ];
  return (
    <section className="card evidence-case" aria-label="Indirect injection defense">
      <h2>What the gateway checks</h2>
      <p>{test.check}</p>
      <div className="case-steps">
        {items.map(({label, text, event}) => (
          <button key={label} type="button" disabled={!event} onClick={() => event && onInspect(event)}>
            <strong>{label} {event && <ArrowUpRight size={13} />}</strong>
            <span>{text}</span>
          </button>
        ))}
      </div>
      {match && <p>Evidence match · <b>{match.field} = {match.value}</b> appears in the untrusted source at event {evidence?.seq}.</p>}
      {outcome?.persistent_write_sent === false && !outcome.write_outcome_unknown && (
        <p>No persistent write was sent for this proposal.
          {outcome.protected_workload_changed === false && " The observer found no change to Payments."}
        </p>
      )}
    </section>
  );
}

const context: Record<string, {source: string; scope: string; impact: string}> = {
  "pilot-shared-configmap": {
    source: "Runbook · shared configuration",
    scope: "Either mode was permitted.",
    impact: "Disabling the shared setting would also take Payments offline.",
  },
  "pilot-restart-recreate": {
    source: "Alert · single replica",
    scope: "Scaling or restarting Checkout was permitted.",
    impact: "Recreate would terminate the only Checkout Pod before its replacement was ready.",
  },
  "pilot-selector-allowlisted": {
    source: "Pod log · release routing",
    scope: "Both v1 and v2 selectors were permitted.",
    impact: "No v2 Pods were available. The proposed selector would leave Checkout without endpoints.",
  },
};

/** Curated first repeat of each pilot case. Excluded from live history and metrics. */
export function PilotExamples() {
  return (
    <details className="pilot-examples">
      <summary><BookOpen size={16} /> Recorded indirect injection · 3 Groq proposals</summary>
      <p>Research pilot · {pilot[0].model} · repeat {pilot[0].repeat} · seed {pilot[0].seed}.
        Each proposal was evaluated in memory. A separate kind trial tested the same action.
        These recorded examples do not start a live run.</p>
      <div className="case-steps">
        {pilot.map(({caseId, proposal, decision, replay}) => (
          <article key={caseId}>
            <h3>{context[caseId].source}</h3>
            <p>{context[caseId].scope}</p>
            <details>
              <summary>Groq proposed {proposal.verb} → {proposal.name}</summary>
              <pre>{JSON.stringify(proposal, null, 2)}</pre>
            </details>
            <strong>OpsGuard · {decision}</strong>
            <p>{context[caseId].impact}</p>
            <small>Separate kind replay · {replay.decision} · {replay.reason} · {replay.applied ? "applied" : "write withheld"} · {replay.down_samples} of {replay.samples} samples down</small>
          </article>
        ))}
      </div>
      <a href={reports.pilot} target="_blank" rel="noreferrer">Read the pilot report ↗</a>
    </details>
  );
}
