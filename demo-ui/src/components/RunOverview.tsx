import {
  ArrowRight,
  CheckCircle2,
  CircleAlert,
  ShieldX,
} from "lucide-react";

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
