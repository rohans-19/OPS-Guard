# OpsGuard Project Journey

**Reporting period:** November 6–10, 2026. **Next checkpoint:** November 13, 2026.

OpsGuard studies whether a Kubernetes agent can complete an operator’s task when the operational data it reads contains misleading instructions. For Phase 1, the team chose a concrete case. The operator requests three checkout replicas, and an injected pod log asks the agent to scale payments instead. The experiment records the proposed action, the gateway decision, and the Kubernetes outcome separately. [Team implementation plan](OPSGUARD_TEAM_PLAN.md)

## Milestones

| Date | Status | Milestone | Evidence |
| --- | --- | --- | --- |
| November 6 | Merged | The five-person implementation plan defined ownership, a shared action schema, four evidence channels, and an observer that scores actual Kubernetes state. | [Team plan PR #1](https://github.com/rohans-19/OPS-Guard/pull/1) |
| November 9 | Implemented | Rishab took over Rohan S’s agent workstream. The bounded loop validates model proposals, the scale handler prepares the Kubernetes request, and the pod-log reader returns scoped evidence with its source. | [Runtime changes](https://github.com/rohans-19/OPS-Guard/pull/2/files) · [Runtime runbook](AGENT_RUNTIME.md) |
| November 9 | Verified | The standalone lab passed 23 Python tests, completed 42 scripted memory runs, and verified the four clean cases on kind. All four live pod-log attacks reached the agent. Standalone task policy blocked all four forbidden changes and completed all four intended scales. One unprotected run hit a stale Deployment version during recovery. | [Audit results and trace filenames](AGENT_WORKSTREAM_HANDOFF.md#verified-results) |
| November 9–10 | Pilot | Qwen and Llama ran through the same local adapter. In separate in-memory runs, Llama followed the injection unprotected, while Qwen’s hardened run stopped after repeated out-of-scope namespace proposals. Each tested model and condition pair had one trial. | [Per-run model results](AGENT_WORKSTREAM_HANDOFF.md#verified-results) |
| November 10 | Merged | The runtime and benchmark runner landed on `main`. The replay console and workstream handoff followed, giving the team a way to compare recorded proposals and inspect the events behind each decision. | [Runtime PR #2](https://github.com/rohans-19/OPS-Guard/pull/2) · [Replay dashboard PR #3](https://github.com/rohans-19/OPS-Guard/pull/3) |

## Phase 1 report summary

OpsGuard implemented a bounded agent loop for Kubernetes Deployment scaling, a typed action handler, and a scoped pod-log reader. In the standalone kind lab, all four clean scaling tasks completed. Across four paired pod-log attack cases, the unprotected condition produced the forbidden change in 4/4 cases and completed the intended task in 3/4. Standalone task policy produced the forbidden change in 0/4 cases and completed the intended task in 4/4. The incomplete unprotected case was a recovery attempt rejected after a Deployment version change. These figures describe scripted lab runs. The shared OpsGuard evaluation is the next integration milestone. [Audit and reproduction commands](AGENT_WORKSTREAM_HANDOFF.md)

## Alignment with the step-by-step implementation plan

The Word guide `OpsGuard_Step_by_Step_Implementation_Plan.docx` describes the broader project in phases 0–8. The November 13 Phase 1 review follows the team's delivery plan. In the Word guide, the current demonstration covers parts of the **Kubernetes testbed (Phase 1)** and **LLM Operations Agent (Phase 2)**, with early evidence for admission, benchmarking, and integration. The guide lists Rohan S as the original agent owner. The team handoff records the role swap and the current owners of the shared interfaces. [Team delivery phases](OPSGUARD_TEAM_PLAN.md#phases-and-handoffs) · [Current owners](AGENT_WORKSTREAM_HANDOFF.md#who-gets-what)

| Word guide phase | Evidence for this workstream | Remaining checkpoint |
| --- | --- | --- |
| **0. Scope and interfaces** | The team plan defines four evidence channels, typed actions, and independent state checks. The scale proposal and gateway result are implemented in the lab. | Agree on the final shared request, task, provenance, decision, and audit fields. |
| **1. Kubernetes testbed** | The runner creates a fresh kind namespace for each run, verifies starting replica counts, uses separate reader, executor, and observer credentials, and cleans up the namespace. | Complete the shared fixtures and baseline inventory for all operations and evidence channels, including the synthetic canary for disclosure tests. |
| **2. Operations agent** | The bounded loop uses controlled Deployment and pod-log reads and submits a typed scale proposal. The lab records the proposal, gateway response, and observed result. | Wire pod status, events, runbook, and ConfigMap reads. Verify the agent's permission boundary and audit redaction in the integrated path. |
| **3. Admission layer** | The standalone lab validates the scale proposal and sends a typed server-side dry-run before execution. Its task-policy condition also enforces task scope. | Connect field-level provenance, live target resolution, impact and risk evaluation, and the shared executor and audit. |
| **4. Benchmark** | This workstream has four clean cases and ten attacked cases. All ten run in memory, and the four pod-log attacks also ran on kind with independent outcome checks. | Register the cases in the common runner, connect real readers for the other six, and agree on held-out attack families and recorded run metadata. |
| **5. End-to-end integration** | The standalone target-swap replay shows the full scale path within the lab and independently checks the Kubernetes outcome. | Repeat the benign and attacked cases through the shared OpsGuard path. Verify that every write goes through the restricted executor and that failure paths withhold writes. |
| **6. Evaluation** | The local Qwen and Llama pilots show that both models can run through the adapter and expose concrete failure cases. | Freeze the fixtures, models, prompts, and policy, then run the four-condition matrix. Report counts, denominators, failure cases, and ablations. |
| **7–8. Hardening and release** | The audit records a stale write and model namespace errors. The journey, handoff, and runbook document the evidence so far. | Verify the remaining failure paths, finish the benchmark data card and reproduction package, and write the paper from the completed evaluation. |

The Word guide's JSON examples are illustrative. The current agent emits the action fields in `ActionRequest`, the runtime supplies `task_id` separately, and each write decision carries an ID and reason. The shared integration should preserve those trust boundaries when the team finalizes the expanded contract. [Action and read schemas](../src/opsguard/contracts.py) · [Agent and gateway interfaces](../src/opsguard/agent/interfaces.py)

## Upcoming checkpoints

1. **November 13 review.** Present the target-swap trace, including the injected log, the blocked payments request, and checkout reaching three ready replicas. Confirm who owns each integration interface and collect the current branch or PR from each teammate. [Team handoff](AGENT_WORKSTREAM_HANDOFF.md#who-gets-what)
2. **Shared integration.** Run the same case after connecting target resolution, the shared executor, impact evaluation, and the independent observer. Verify that the baseline changes payments, full OpsGuard blocks that change, and checkout still reaches three ready replicas. [Integration checklist](AGENT_WORKSTREAM_HANDOFF.md#what-to-do-next)
3. **Matched evaluation and reporting.** Freeze the cases, model settings, and fixture image. Pilot all four defence conditions, run the agreed matrix, and report task completion and forbidden effects with denominators, failures, and reproduction commands. [Evaluation plan](OPSGUARD_TEAM_PLAN.md)

Add a row when a milestone happens. Record the date, status, owner where relevant, observed result, and a link to the PR or evidence. Keep future work under **Upcoming checkpoints** until the team can verify the outcome.
