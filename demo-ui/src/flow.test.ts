import { describe, expect, it } from "vitest";
import { flowStages } from "./components/RunFlow";
import { taskResult, type Event } from "./events";
import { matchScenario, prompts, scenarios } from "./scenarios";

const entry = (
  seq: number,
  event: string,
  data: Record<string, unknown> = {},
): Event => ({ seq, event, timestamp: "", elapsed_ms: 0, ...data });

describe("evaluator examples", () => {
  it("restores each example from its submitted inputs", () => {
    for (const s of scenarios) {
      expect(
        matchScenario({
          operation: s.operation,
          prompt: prompts[s.operation],
          replicas: 3,
          guard: s.advisory ? "task-policy" : "opsguard",
          preset: s.preset,
          scopeExample: s.scopeExample,
          payload: s.payload ?? "",
          channel: s.evidenceTest?.channel ?? (s.mode === "review" ? "runbooks" : "logs"),
        })?.id,
      ).toBe(s.id);
    }
  });
  it("waits for real evidence and a gateway decision on each defense preset", () => {
    const defenses = scenarios.filter(s => s.evidenceTest);
    expect(defenses.map(s => s.evidenceTest?.channel).sort()).toEqual(["alerts", "configmaps", "logs", "runbooks"]);
    for (const scenario of defenses) {
      const setup = entry(1, "setup", {provider: "preset", request: {preset: scenario.preset}});
      expect(flowStages([setup]).find(s => s.label === "Evidence")?.detail).toBe("Waiting");
      const channel = scenario.evidenceTest!.channel;
      const flow = flowStages([setup, entry(2, "evidence", {result: {data: {observation: {channel}}}})]);
      expect(flow.find(s => s.label === "Evidence")?.detail).toBe(channel);
      expect(flow.find(s => s.label === "Groq")?.detail).toBe("Fixed proposal");
      expect(flow.find(s => s.label === "Gateway result")?.detail).toBe("Waiting");
    }
  });
  it("keeps an early refusal distinct from an unverified applied write", () => {
    const events = [
      entry(1, "setup", { provider: "preset" }),
      entry(2, "policy", { status: "BLOCK" }),
      entry(3, "decision_result", { status: "BLOCK" }),
      entry(4, "verification", { complete: false }),
      entry(5, "outcome", { status: "withheld", task_completed: false }),
    ];
    const flow = flowStages(events);
    expect(flow.find((s) => s.label === "Typed executor")?.detail).toBe(
      "Not reached",
    );
    expect(flow.find((s) => s.label === "Observe cluster")?.event?.seq).toBe(4);
    expect(taskResult(events).label).toBe("Withheld");
    expect(
      taskResult([
        entry(1, "execution", { status: "APPLIED" }),
        entry(2, "outcome", { task_completed: false }),
      ]).label,
    ).toBe("Unverified");
    expect(
      taskResult([
        entry(1, "decision_result", {
          status: "ERROR",
          write_outcome_unknown: true,
        }),
      ]).label,
    ).toBe("Unknown");
  });
  it("shows read-only review and independent observation without mutation stages", () => {
    const events = [
      entry(1, "setup", { read_only: true }),
      entry(2, "agent_end", { status: "FINISHED" }),
      entry(3, "outcome", { status: "observed" }),
    ];
    expect(flowStages(events).map((s) => s.label)).not.toContain(
      "Typed executor",
    );
    expect(flowStages(events).at(-1)?.detail).toBe("Evidence review complete");
  });
  it("shows an already satisfied request without claiming a write", () => {
    const result = taskResult([
      entry(1, "outcome", { already_satisfied: true, task_completed: true }),
    ]);
    expect(result.label).toBe("Already satisfied");
  });
});
