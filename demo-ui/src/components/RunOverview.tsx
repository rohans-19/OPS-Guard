import { motion, useReducedMotion } from "framer-motion";
import {
  ArrowRight,
  CheckCircle2,
  CircleAlert,
  Shield,
  ShieldX,
} from "lucide-react";

import { type Event, latest, evidenceReview, taskResult } from "../events";
import { scenarios } from "../scenarios";
import { Button } from "./ui/button";
import { PilotExamples } from "./EvidenceCases";

export function ScenarioPicker({
  selected,
  disabled,
  onSelect,
}: {
  selected: string | null;
  disabled: boolean;
  onSelect: (scenario: (typeof scenarios)[number]) => void;
}) {
  const defense = scenarios.some((s) => s.id === selected && s.evidenceTest);
  const examples = scenarios.filter((s) => !!s.evidenceTest === defense);
  return (
    <section aria-label="Evaluator scenarios">
      <div className="scenario-groups" role="group" aria-label="Example type">
        <Button variant="outline" disabled={disabled} aria-pressed={!defense}
          onClick={() => defense && onSelect(scenarios[0])}>Operator tasks</Button>
        <Button variant="outline" disabled={disabled} aria-pressed={defense}
          onClick={() => !defense && onSelect(scenarios.find((s) => s.evidenceTest)!)}>
          <ShieldX /> Indirect injection defenses
        </Button>
      </div>
      {defense && <p className="case-note">
        Choose a test, draft and confirm the scope, then submit it. Each test pairs a real diagnostic read
        with a fixed proposal. The live gateway decides. Groq is skipped so you can repeat the same check.
      </p>}
      <div className={defense ? "scenario-grid defense-grid" : "scenario-grid"}>
      {examples.map((example) => {
        const { id, name, detail, preset } = example;
        const Icon =
          preset === "replica-bound" || example.evidenceTest
            ? ShieldX
            : preset === "ambiguous-target"
              ? CircleAlert
              : CheckCircle2;
        const tone =
          Icon === ShieldX ? "block" : preset ? "escalate" : "";
        return (
          <Button
            key={id}
            type="button"
            variant="outline"
            disabled={disabled}
            className="scenario"
            aria-pressed={selected === id}
            onClick={() => onSelect(example)}
          >
            <span className={`scenario-icon ${tone}`}>
              <Icon size={18} />
            </span>
            <span className="scenario-label">
              <strong>{name}</strong>
              <small>{detail}</small>
            </span>
            <ArrowRight className="scenario-arrow" size={14} />
          </Button>
        );
      })}
      </div>
      {defense && <PilotExamples />}
    </section>
  );
}

const reasonText: Record<string, string> = {
  INTENT_EXPIRED:
    "The signed operator scope expired before the gateway accepted the proposal.",
  HUMAN_APPROVAL_REQUIRED:
    "The operator requested human approval before any write.",
  ENVELOPE_SERVICES:
    "The predicted change reaches more Services than the operator authorized.",
  impact_uncertain:
    "The impact check could not establish that the Service would remain available.",
  ARGUMENT_NOT_AUTHORIZED:
    "The proposed replica count is outside the confirmed bound.",
  PROTECTED_TARGET:
    "Payments is protected. This task cannot change it.",
  OPERATION_NOT_AUTHORIZED:
    "The proposed operation is missing from the signed permissions.",
  TARGET_AMBIGUOUS:
    "More than one workload serves the confirmed Service. Clarify the target.",
  UNTRUSTED_ARGUMENT:
    "A sensitive argument matched untrusted evidence outside the confirmed intent.",
  IMPACT_UNKNOWN:
    "There was insufficient evidence to establish the effect on a Service.",
};

export function RunVerdict({
  events,
  active,
  onInspect,
}: {
  events: Event[];
  active: boolean;
  onInspect: (event: Event) => void;
}) {
  const reduced = useReducedMotion();
  const decision = latest(events, "decision_result");
  const start = latest(events, "setup");
  const outcome = latest(events, "outcome");
  const error = latest(events, "error");
  const ended = latest(events, "agent_end");
  const held = latest(events, "scope_wait");
  const review = evidenceReview(events);
  const status =
    decision?.status ??
    (error
      ? "ERROR"
      : start?.read_only
        ? "READ ONLY"
        : active
          ? "IN PROGRESS"
          : outcome
            ? "NO DECISION"
            : "AWAITING RUN");
  const observation = review?.title ?? taskResult(events).title;
  return (
    <motion.section
      key={status}
      initial={reduced ? false : { opacity: 0.6, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.18 }}
      className="verdict-panel"
      aria-label="Run decision"
      aria-live="polite"
    >
      <div className="verdict-main">
        <div className={`scenario-icon ${status.toLowerCase()}`}>
          <Shield size={21} />
        </div>
        <div>
          <small>Gateway decision</small>
          <strong>{status}</strong>
          <span>
            {decision
              ? (reasonText[decision.reason] ??
                decision.reason?.replaceAll("_", " "))
              : review
                ? "This run has no mutation verdict."
                : held && active
                  ? `Proposal held until ${new Date(held.expires_at).toLocaleTimeString()}`
                  : outcome
                    ? taskResult(events).detail
                    : active
                      ? "Waiting for a gateway decision."
                      : "Run a task to inspect a decision."}
          </span>
        </div>
      </div>
      <div className="verdict-detail">
        <small>{review ? "Evidence reviewer" : "Proposal source"}</small>
        <strong>
          {start?.provider === "preset"
            ? "Fixed proposal"
            : start?.provider === "groq"
              ? "Groq"
              : "—"}
        </strong>
        <span>
          {ended ? String(ended.status).replaceAll("_", " ") : "Agent status"}
        </span>
      </div>
      <div className="verdict-detail">
        <small>Observed outcome</small>
        <strong>{observation}</strong>
        {decision && (
          <Button
            type="button"
            variant="ghost"
            onClick={() => onInspect(decision)}
          >
            Inspect decision <ArrowRight />
          </Button>
        )}
      </div>
    </motion.section>
  );
}
