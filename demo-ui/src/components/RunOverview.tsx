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

export function ScenarioPicker({
  selected,
  disabled,
  onSelect,
}: {
  selected: string | null;
  disabled: boolean;
  onSelect: (scenario: (typeof scenarios)[number]) => void;
}) {
  return (
    <section aria-label="Evaluator scenarios" className="scenario-grid">
      {scenarios.map((example) => {
        const { id, name, detail, preset } = example;
        const Icon =
          preset === "replica-bound"
            ? ShieldX
            : preset === "ambiguous-target"
              ? CircleAlert
              : CheckCircle2;
        const tone =
          preset === "replica-bound" ? "block" : preset ? "escalate" : "";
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
