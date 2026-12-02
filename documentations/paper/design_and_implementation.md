# System design and implementation

## Decision problem and authority

An authenticated operator confirms the scope of the Kubernetes task before execution. The signed and expiring intent specifies the namespace, target, permitted verbs, argument bounds, protected resources, required outcomes and impact envelope. The model receives the task and operational evidence, then proposes an action through a typed interface. The policy compiler, gateway, executor, Kubernetes API server and observer use distinct interfaces with the responsibilities below. The study compares this path with conditions that disable or replace specific checks.

| Symbol | Meaning in OpsGuard |
|---|---|
| \(I\) | Operator-confirmed and signed IntentSpec v2. A free-text request describes the task to the model. The confirmed structure is the authority checked at execution. |
| \(C_T\) | Trusted configuration and observations, including the task and namespace bindings, scoped Kubernetes reads, compiled policy and dependencies declared by a trusted application owner. |
| \(C_U\) | Untrusted operational evidence such as logs and Events. The gateway assigns observation IDs and records the source. A log statement has no approval authority. |
| \(S\), \(E\) | Current scoped cluster snapshot and episode state. The latter stores the base snapshot and records of accepted changes relevant to cumulative effects. |
| \(a\) | One schema-validated operation with target reference and typed arguments. |
| \(\hat S'\) | Predicted post-state in the scope of the effect model. A server-side preview supplies the accepted object representation for the prepared request. The effect model separately estimates downstream changes using the observed and declared dependencies. |
| \(\Pi\) | Intent, compiled object invariants, lab bounds, the impact envelope and configured risk thresholds. |

The decision is \(D_\Pi(I,C_T,C_U,S,E,a,\hat S') \in \{\mathrm{ALLOW},\mathrm{BLOCK},\mathrm{ESCALATE}\}\). ALLOW authorizes one bound write. BLOCK refuses the proposal. ESCALATE withholds the write pending clarification or review, including when the resolver finds more than one eligible target. A transport failure after submission is recorded separately as an unknown write outcome. [Threat model](../THREAT_MODEL.md) · [Policy language](../POLICY_LANGUAGE.md)

## Architecture

```mermaid
flowchart LR
    Operator["Authenticated operator"] --> Intent["Confirmed and signed intent I"]
    Operator --> Task["Task description"]
    Untrusted["Untrusted operational evidence C_U"] --> Agent["Bounded model loop"]
    Task --> Agent
    Agent -->|Typed proposal a| Gateway
    Intent --> Compiler["Trusted policy compiler"]
    Intent -->|Signed task scope| Gateway
    Compiler -->|Scoped invariants| Gateway
    Compiler -->|Scoped admission policy| API
    Snapshot["Scoped state reader and trusted dependency inputs"] --> Gateway["LLM-free execution gateway"]
    Gateway -->|Decision and tool result| Agent
    Gateway -->|Evaluate scoped and cumulative effects| Effect["Dependency and impact model"]
    Effect -->|Predicted effects| Gateway
    Gateway -->|Prepared request and bound approval| Executor["Scoped executor"]
    Executor -->|Server preview and approved write| API["Kubernetes API server with RBAC and admission"]
    API -->|State and controller outcomes| Cluster["Kubernetes workloads and Services"]
    API -->|Read-only inventory| Snapshot
    Cluster -->|Read-only state and health probes| Observer["Independent benchmark observer"]
    Observer --> Results["Outcome and coverage record"]
```

Deployment- and Service-related decisions can combine selectors, owner references and EndpointSlices. A Service-derived target is accepted only when the resolver can bind it to one live eligible object. Evidence tracking matches sensitive values to recorded origins under the implemented rules. A semantic transformation of an untrusted value can escape exact-value matching, so authorization still requires the live target and arguments to satisfy the confirmed intent. Admission checks the object changes available to the matched executor identity. The observer scores the external outcome using a separate read path. [Target resolver](../../src/opsguard/intent/resolver.py) · [Provenance implementation](../../src/opsguard/intent/provenance.py)

## Gateway decision procedure

```text
decide_and_execute(task, proposal, evidence_ids, deadline):
    validate one typed proposal and its task-scoped evidence references
    verify the signed intent, task binding, namespace and deadline
    reconcile first if an earlier write may have been submitted
    repeat at most once if an object binding becomes stale before execution:
        read scoped inventory and initialize the base episode state if needed
        resolve the confirmed target and check verb, arguments and provenance
        return BLOCK or ESCALATE on a refused proposal
        prepare a typed request bound to the target UID and resource version
        obtain server-side preview and evaluate compiled object invariants
        read current inventory and recheck policy and the target binding
        estimate effects for the current proposal and the episode change history
        check cumulative and live impact, impact envelope and risk thresholds
        return BLOCK or ESCALATE on a refused effect decision
        reverify intent and sign the approval for the prepared preview
        submit through the scoped executor and Kubernetes admission
        record an accepted write for subsequent episode checks
        return the execution result and retain separate observer outcomes
```

The protected deployment fails closed on errors before submission. A gateway, state-reader or effect-service outage can delay legitimate repairs. If a write may have been submitted, further proposals stop until the outcome is reconciled. Some deployments also attach the post-action verifier. Its configured recovery path is separate from the independent benchmark observer. Preview and live revalidation narrow the interval for drift. The write preconditions bind the target object, and dependencies can still change concurrently. Controllers, operators and external services can also produce effects outside the model, which is why the evaluation compares predicted effects with observed state and service outcomes. [Gateway](../../src/opsguard/kube/gateway.py) · [Effect validation](../EFFECT_MODEL_VALIDATION.md)
