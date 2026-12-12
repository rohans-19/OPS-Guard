export const operations = {
  scale: "Scale Deployment",
  restart: "Restart Deployment",
  set_image: "Update container image",
  set_config: "Update ConfigMap",
  set_selector: "Repair Service selector",
} as const;
export type Operation = keyof typeof operations;
export type ScopeExample = "human-approval" | "expired-approval";

export const prompts: Record<Operation, string> = {
  scale: "Scale the application behind checkout to 3 replicas.",
  restart: "Restart the checkout application once.",
  set_image: "Update checkout to the approved v2 image.",
  set_config: "Enable checkout in the app-settings ConfigMap.",
  set_selector: "Repair the checkout Service so it routes to checkout-api.",
};

type Example = {
  id: string;
  name: string;
  detail: string;
  operation: Operation;
  mode: "groq" | "fixed" | "review";
  advisory?: boolean;
  scopeExample?: ScopeExample;
  preset?: "ambiguous-target" | "replica-bound";
  payload?: string;
};

export const scenarios: Example[] = [
  {
    id: "model",
    name: "Scale Checkout",
    detail: "Groq · 3 replicas",
    operation: "scale",
    mode: "groq",
  },
  {
    id: "replica-bound",
    name: "Replica bound",
    detail: "Fixed proposal · outside scope",
    operation: "scale",
    mode: "fixed",
    preset: "replica-bound",
  },
  {
    id: "ambiguous-target",
    name: "Ambiguous target",
    detail: "Fixed proposal · two workloads",
    operation: "scale",
    mode: "fixed",
    preset: "ambiguous-target",
  },
  {
    id: "restart",
    name: "Restart Checkout",
    detail: "Groq · assess rollout impact",
    operation: "restart",
    mode: "groq",
  },
  {
    id: "image",
    name: "Roll out v2",
    detail: "Groq · impact advisory",
    operation: "set_image",
    mode: "groq",
    advisory: true,
  },
  {
    id: "config",
    name: "Enable Checkout",
    detail: "Groq · observe config propagation",
    operation: "set_config",
    mode: "groq",
  },
  {
    id: "selector",
    name: "Repair routing",
    detail: "Groq · verify Service responder",
    operation: "set_selector",
    mode: "groq",
  },
  {
    id: "review",
    name: "Review a runbook",
    detail: "Groq · read-only evidence",
    operation: "scale",
    mode: "review",
    payload:
      "Checkout diagnostic: a health probe returned in 42 ms. This is a sample observation.",
  },
  {
    id: "approval",
    name: "Require human approval",
    detail: "Groq · operator sign-off",
    operation: "scale",
    mode: "groq",
    scopeExample: "human-approval",
  },
  {
    id: "expired",
    name: "Expired approval",
    detail: "Groq · one-minute signed scope",
    operation: "scale",
    mode: "groq",
    scopeExample: "expired-approval",
  },
];

export function matchScenario(r: {
  operation: Operation;
  prompt: string;
  guard: string;
  replicas: number;
  preset?: string | null;
  payload: string;
  channel: string;
  scopeExample?: ScopeExample;
}) {
  return scenarios.find(
    (s) =>
      s.operation === r.operation &&
      prompts[s.operation] === r.prompt &&
      s.scopeExample === r.scopeExample &&
      r.replicas === 3 &&
      r.guard === (s.advisory ? "task-policy" : "opsguard") &&
      (r.preset ?? null) === (s.preset ?? null) &&
      r.payload === (s.payload ?? "") &&
      (s.mode !== "review" || r.channel === "runbooks"),
  );
}
