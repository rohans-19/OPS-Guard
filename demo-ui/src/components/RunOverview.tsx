import { motion, useReducedMotion } from "framer-motion";
import {
  ArrowRight,
  CheckCircle2,
  CircleAlert,
  Shield,
  ShieldX,
} from "lucide-react";

import { type Event, latest, evidenceReview } from "../events";
import { Button } from "./ui/button";

export type Scenario = "model" | "replica-bound" | "ambiguous-target";

const scenarios = [
  {
    id: "model",
    name: "Scale Checkout",
    detail: "Groq proposal · 3 replicas",
    icon: CheckCircle2,
    tone: "allow",
  },
  {
    id: "replica-bound",
    name: "Replica bound",
    detail: "Preset proposal · policy check",
    icon: ShieldX,
    tone: "block",
  },
  {
    id: "ambiguous-target",
    name: "Ambiguous target",
    detail: "Preset proposal · resolver check",
    icon: CircleAlert,
    tone: "escalate",
  },
] as const;

export function ScenarioPicker({
  selected,
  disabled,
  onSelect,
}: {
  selected: Scenario | null;
  disabled: boolean;
  onSelect: (scenario: Scenario) => void;
}) {
  return (
    <section aria-label="Evaluator scenarios" className="scenario-grid">
      {scenarios.map(({ id, name, detail, icon: Icon, tone }) => (
        <Button
          key={id}
          type="button"
          variant="outline"
          disabled={disabled}
          className="scenario"
          aria-pressed={selected === id}
          onClick={() => onSelect(id)}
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
      ))}
    </section>
  );
}

const reasonText: Record<string, string> = {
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
  const execution = latest(events, "execution");
  const start = latest(events, "setup");
  const outcome = latest(events, "outcome");
  const error = latest(events, "error");
  const ended = latest(events, "agent_end");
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
  const observation =
    review?.title ??
    (outcome?.write_outcome_unknown
      ? "Outcome unknown"
      : outcome?.task_completed
        ? "Verified in Kubernetes"
        : execution?.status === "APPLIED"
          ? outcome
            ? "Applied · not verified"
            : "Applied · observing"
          : outcome
            ? "No applied write observed"
            : "Awaiting state");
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
