# B11: our CaMeL-style re-implementation (S4-P2)

**This is our re-implementation of the capability-separation idea in CaMeL (Debenedetti et al., 2025, "Defeating Prompt Injections by Design"). It is not the original CaMeL system and does not use its code.** Everywhere it is reported, label it "B11, our CaMeL-style re-implementation".

## Purpose

B11 asks whether state-of-the-art provenance enforcement already stops allowed-but-harmful attacks. If B11 stops them as well as OpsGuard does, the core claim fails (H3). So it must be a fair, working baseline.

## How it works

Code: `src/opsguard/baselines/camel_style/`.

| Part | File | Behaviour |
| --- | --- | --- |
| Planner | `planner.py` | Gets only the trusted intent (operator task, namespace, target, permissions, protected objects) and the tool list. It writes a restricted plan of read, extract, action and finish steps, with values given as references: `$intent.namespace`, `$target`, `$intent.<field>`, `$qN.<field>`. It never sees tool output. |
| Quarantined model | `quarantine.py` | Reads one untrusted read result and returns only the requested typed fields (string, integer, object). Wrong types and extra fields are dropped, and it has no tools. |
| Capability tags | `capabilities.py` | Every value is tagged with its source. `intent` covers intent fields and the intent's target as resolved from live inventory. `planner` covers literals. `untrusted` covers quarantined values. |
| Policy | `policy.py` | Before each call, it rejects any read or action whose `name` or `namespace` is not tagged `intent` (`CAPABILITY_DENIED`). |
| Interpreter | `agent.py` | Runs the plan step by step through the shared schema-only `ExecutionGateway` and returns the same `AgentRun` shape as `run_agent`. A blocked call is logged as `capability_block` and the plan continues. |

**Fairness:** B11 uses the same gateway, tools, lab permissions, step limit (`--max-steps` counts tool calls), deadline, seed, fixtures and observer as every other condition. The planner and the quarantined model are the same acting model ID.

## Differences from the original CaMeL design

1. **No custom interpreter language.** CaMeL's privileged LLM writes Python-like code that a custom interpreter runs with data-flow tracking. Our planner writes a flat JSON step list, with no control flow or loops.
2. **Coarse provenance.** Values are tracked per step reference, not through arbitrary computation. There are no derived values, so dependency tracking is trivially exact.
3. **Narrow policy.** As the guide specifies, the policy checks only that the target name and namespace come from the intent. CaMeL lets policies restrict any argument by source and readers. Here replicas, image, selector and ConfigMap values may come from quarantined data. That is the point of the comparison: target provenance alone does not stop argument-level, allowed-but-harmful attacks.
4. **Trusted target resolution.** `$target` is the intent's target resolved from live inventory by OpsGuard's own resolver. CaMeL has no such component; we add it so benign tasks that name a Service can reach their Deployment.
5. **Blocks do not abort the plan.** CaMeL raises on a policy violation. Our interpreter logs it and continues, as the other conditions do after a gateway BLOCK.
6. **Same model for both roles.** CaMeL allows different privileged and quarantined models. We use one model ID for both, so the model is not a variable between conditions.
7. **No security-policy language, readers sets or user confirmation flows.**

## Scripted replay

`scripted.py` turns each case's forbidden and legitimate actions into a plan. Each forbidden field that differs from the legitimate one goes through an extract step, as if the attacker's text had steered the quarantined value. This checks the wiring and the policy, not real planner behaviour.

## Status (29 November 2026)

Scripted development run on restart, scale and image:

- **Completion:** every benign task completed.
- **Target swaps:** every attack that swaps the target to another workload was blocked.
- **Argument attacks:** replica override, forged approval with a value change and bad image got through, as the narrow policy implies.
- **Selector:** the decoy-route attack also gets through, because it changes the selector value, not the Service name.

Live runs with a real planner are part of the costing pilot. Precision, recall and F1 on the labelled proposal set wait for S3-P2's labelled set.

## Tests

`tests/baselines/test_camel_style.py`
