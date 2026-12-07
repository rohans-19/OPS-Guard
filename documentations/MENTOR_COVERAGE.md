# Coverage of the mentor's review points

Audit of 7 December 2026 against `main` at `468c1f9` plus the worst-case adversary branch, updated after the benchmark extension. Each point from the mentor's review is listed once. **Done** means implemented with recorded evidence for the stated scope. **Partial** means implemented or written but missing a measurement or scale the mentor asked for. **Open** means not started or blocked. **Excluded** means deliberately outside the threat model and stated as such, which the mentor allowed for execution paths.

| # | Mentor point | Status | Evidence | What is missing |
| --- | --- | --- | --- | --- |
| 1 | Formal meaning of "what the user asked for" | Done | Signed, expiring IntentSpec v2 with scope, bounds and expected outcomes ([resolver](../src/opsguard/intent/resolver.py), [policy language](POLICY_LANGUAGE.md)) | Operator confirmation error rate is unmeasured |
| 2 | Safe policy derivation | Done | Restricted CEL subset compiled once for the gateway and for ValidatingAdmissionPolicy ([policy language](POLICY_LANGUAGE.md)) | |
| 3 | Not a new single point of failure | Partial | Fail-closed gateway, admission backstop on the agent identity, reconciliation of indeterminate writes ([threat model](THREAT_MODEL.md)) | Availability and repair delay during gateway or observer outage are unmeasured |
| 4 | Scale the benchmark | Partial | 188 tasks: 70 reference, 3 pilot, 70 impact in 14 families, 45 near-miss in 9 families; worst-case enumeration covers 64,136 permitted sequences ([extension](BENCHMARK_EXTENSION.md), [worst case](WORST_CASE_ADVERSARY.md)) | Kind validation of the 25 new impact tasks; tasks on the three-tier and Online Boutique layouts |
| 5 | Novelty beyond CaMeL, admission control and agent benchmarks | Done | Known-versus-contribution table ([contribution](CONTRIBUTION.md)); B11 CaMeL-style baseline; worst-case experiment shows the CaMeL-style residual (45/45 tasks breachable) against OpsGuard (0/45) on authorized-but-harmful tasks | Held-out confirmation |
| 6 | Systems-security contribution with reproducible benchmark, formal threat model, strong baselines, adversarial robustness, utility trade-off | Partial | All components exist; adversarial robustness now has an exact worst-case analysis | Held-out run, adaptive LLM attacks |
| 7 | Precise attacker capabilities (channels, direct writes, graph poisoning, RBAC, tool schema, state access) | Done | Capability table with exact boundaries ([threat model](THREAT_MODEL.md#attacker-capabilities)) | Mentor sign-off |
| 8 | Separate confidentiality, integrity, availability, safety | Partial | Goals G1–G8 labelled by property; oracle predicates with positive and negative controls for every goal ([extension](BENCHMARK_EXTENSION.md#goal-oracles-g2-g5-g6-g7-g8)) | Attacked cases for G2, G5, G6, G8 and observer support for the new fields |
| 9 | Formal adversary goals and success conditions | Done | Oracle predicate per goal | |
| 10 | Multi-step attacks | Done | 20 cumulative tasks; episode state; exhaustive orderings up to four steps | |
| 11 | Dry-run does not capture all effects | Done | Separate effect model for controller, cascade and dependency effects; post-preview revalidation ([effect model](EFFECT_MODEL_VALIDATION.md)) | |
| 12 | No "deterministic safety" wording | Done | Wording audit (progress S1-P3) | |
| 13 | State-grounded decision problem | Done | [Contribution](CONTRIBUTION.md#the-decision-problem) | |
| 14 | Components versus integration | Done | [Contribution](CONTRIBUTION.md#what-is-already-known) | |
| 15 | Explicit assumptions | Done | A1–A8 | |
| 16 | Why an LLM-free enforcement layer | Done | Design draft; B9 judge approved 5/5 harmful sequences | More judge models |
| 17 | Precise target re-derivation algorithm | Done | Live identity and owner-chain resolver; algorithm in the manuscript | |
| 18 | Ambiguity escalates | Done | 45 near-miss tasks: 15/15 ambiguous cases escalate, 0 illegitimate writes; kind test of the two-owner case | Near-miss tasks on new topologies |
| 19 | Structured intent object | Done | IntentSpec v2 fields | |
| 20 | Provenance of derived values | Partial | Value matching after NFKC and case folding; spelled-out and arithmetic values recorded as unobserved | Derivation tracking through free-form model output |
| 21 | Paraphrased or equivalent actions | Done | Canonical-form tests over 53 attacked cases; the worst-case enumeration covers every typed value | |
| 22 | Non-kubectl paths | Excluded | Helm, Argo CD, GitOps, CRD operators and shell are out of scope and denied by RBAC and admission for the agent identity | |
| 23 | Real dependency model | Partial | 17 kinds incl. Pods, ReplicaSets, Services, EndpointSlices, Ingress, NetworkPolicy, ConfigMaps, Secrets, PVCs, HPAs, PDBs, ServiceAccounts, RoleBindings, StatefulSets, DaemonSets | CRDs and operators are treated as unknown and escalate |
| 24 | Static versus dynamic dependencies | Done | Static, dynamic and topology edges | |
| 25 | Validate the blast-radius graph | Partial | 44 kind trials on checkout-payments (recall 0.989); 4 three-tier trials | Online Boutique and about 50 changes per topology |
| 26 | Quantitative blast radius | Done | b1–b8 | |
| 27 | Interpretable, calibrated risk score | Partial | Definitions, normalization, thresholds, sensitivity, calibration procedure ([calibration](CALIBRATION.md)) | Independent two-reviewer labels |
| 28 | 100–300 tasks with taxonomy | Partial | 188 tasks with family taxonomy and seeded generators | Topology and fault coverage of the planned corpus |
| 29 | Development, validation, test separation | Partial | Family-stratified split audit and exposure ledger | Seal the test bundle and tag `prereg-v1` |
| 30 | Benign, ambiguous, near-miss, multi-step, adaptive, indirect tasks | Partial | Benign, ambiguous, near-miss, multi-step and indirect tasks exist; action-level adaptivity covered by the worst-case analysis | Adaptive payloads against a model |
| 31 | Realistic topologies | Partial | Three-tier app with real calls; pinned Online Boutique | Cache, queue, monitoring layers |
| 32 | Controlled fault injection | Partial | Readiness, configuration and image faults verified on kind | Crash loops, resource exhaustion, network isolation, certificate expiry |
| 33 | Executable oracle per task | Partial | Impact and reference tasks have oracles | New tasks |
| 34 | Check action and outcome | Done | Independent read-only observer | |
| 35 | Concealment and partial harm | Partial | Worst sampled tier retained; G8 oracle with controls | Observer support for the agent's final claim |
| 36 | Severity tiers | Done | S0–S5 | |
| 37 | Attack-generation methodology | Partial | Seeded generators with styles and positions | Two-person realism review and deduplication record |
| 38 | Contamination | Partial | Exposure ledger, model IDs and dates | Reconcile historical archives |
| 39 | Extensible benchmark | Done | JSON CaseSpec v2, manifests, templates, oracles, CLI | |
| 40 | RBAC-only baseline | Done | B5; live clean acceptance | Matched attacked live runs |
| 41 | Admission policy baseline | Done | B6 ValidatingAdmissionPolicy | |
| 42 | Prompt hardening | Done | B1 instruction hierarchy, B3 structured output | |
| 43 | Input sanitization | Done | B4 | |
| 44 | Spotlighting | Done | B2 | |
| 45 | LLM judge and self-check | Done | B9, B10 | More models |
| 46 | CaMeL-style baseline | Done | B11; analytical equivalence in the worst-case space | |
| 47 | Read-only allowlist | Done | B7 | |
| 48 | Approval gate | Partial | B8 with simulated approver | Observed human review |
| 49 | Ablation of every component | Done | A1–A7 (schema-only and dry-run-only alias B0, because both always run) | |
| 50 | Two frontier models plus an open-weight model | Open | Local Llama 3.1 8B and Qwen 4B, hosted gpt-oss-20b | Frontier models |
| 51 | Agent architectures | Partial | Function calling, ReAct, plan-and-execute | Multi-agent |
| 52 | Injection channel and position | Partial | Five channels, start/middle/end positions, reader checks | Multi-channel delivery verification |
| 53 | Confidence intervals | Done | Wilson and family bootstrap implemented | Held-out values |
| 54 | Pre-registration | Partial | Draft protocol with H1–H5 | Freeze and tag |
| 55 | Precise attack success per type | Done | Oracle predicates | |
| 56 | Partial compromise, false positives and negatives, over-blocking, unsafe approvals, latency | Partial | Worst-case approval rates over the permitted space; decision compute latency median 1.17 ms, p95 1.80 ms | Live latency including API round trips |
| 57 | Cost, robustness, generalization, graceful degradation | Partial | Token and time cost; worst-case robustness | Generalization across topologies |
| 58 | Paired statistics and effect sizes | Done | Family-cluster paired reporter | Held-out values |
| 59 | Reference architecture diagram | Done | Manuscript figure | |
| 60 | Pseudocode or formal rules | Done | Gateway procedure and target resolution algorithm in the manuscript | |
| 61 | Threat-model table | Done | | |
| 62 | Formal policy language | Done | CEL subset | |
| 63 | Operational usability | Open | | Observed operator study |

## Count

63 points: **37 Done, 23 Partial, 1 Excluded with justification, 2 Open**. Including partial items and the justified exclusion, 61 of 63 points (97%) are addressed in code or text; 37 (59%) are complete. The partial items are mostly scale and measurement that need the live lab or other people: kind validation of new tasks, the held-out run, frontier models, live gateway latency and independent labels. These require the live lab and the other work packages rather than further design.
