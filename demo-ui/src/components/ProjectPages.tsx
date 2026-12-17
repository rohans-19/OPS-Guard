import { useState } from "react";
import {
  Activity,
  ArrowDownRight,
  ArrowRight,
  BookOpen,
  Box,
  Braces,
  Database,
  ExternalLink,
  Fingerprint,
  Layers3,
  Play,
  ShieldCheck,
  Terminal,
} from "lucide-react";

export const reports = {
  pilot:
    "https://github.com/rohans-19/OPS-Guard/blob/frontend/documentations/PILOT_REPORT.md#results-on-kind-controlled-replay",
  evaluation:
    "https://github.com/rohans-19/OPS-Guard/blob/frontend/documentations/STAGE_5_EVALUATION.md",
  repository: "https://github.com/rohans-19/OPS-Guard/tree/frontend",
};
const guideUrl = new URL("../../../guide.md", import.meta.url).href;

const stages = [
  {
    title: "Operator",
    short: "Confirms the scope",
    icon: Fingerprint,
    detail:
      "The operator confirms the action, target and permitted arguments. For Scale Checkout, the signed scope permits exactly three replicas.",
  },
  {
    title: "Groq",
    short: "Proposes an action",
    icon: Braces,
    detail:
      "The model can read scoped diagnostics and propose a typed action. The operator's signed scope supplies the authority to make changes.",
  },
  {
    title: "OpsGuard",
    short: "Checks permission and impact",
    icon: ShieldCheck,
    detail:
      "The gateway verifies the signed scope, matches the live target and checks arguments. For an authorized proposal, it previews the update, rechecks the target and evaluates predicted impact.",
  },
  {
    title: "Kubernetes",
    short: "Applies an allowed change",
    icon: Box,
    detail:
      "The typed executor submits an allowed update to the local kind cluster. When the requested replica count rises from one to three, Kubernetes schedules two more Pods.",
  },
  {
    title: "Observer",
    short: "Verifies the outcome",
    icon: Activity,
    detail:
      "A separate read-only observer checks readiness, endpoints and the Checkout response. The run is verified once the expected cluster and application state has been observed.",
  },
];

export function PageHeading({
  title,
  children,
}: {
  title: string;
  children: string;
}) {
  return (
    <div className="project-heading">
      <h1>{title}</h1>
      <p>{children}</p>
    </div>
  );
}

export function SourceLink({
  href,
  children,
}: {
  href: string;
  children: string;
}) {
  return (
    <a className="project-source" href={href} target="_blank" rel="noreferrer">
      {children} <ExternalLink size={13} aria-hidden />
    </a>
  );
}

export function Overview() {
  const [selected, setSelected] = useState(0);
  const stage = stages[selected];
  return (
    <>
      <div className="project-hero">
        <div>
          <span className="project-kicker">
            <ShieldCheck size={15} /> Kubernetes operations
          </span>
          <h1>
            A decision trail for
            <br />
            Kubernetes changes
          </h1>
          <p>
            OpsGuard checks what an AI agent proposes, limits what it can
            change, and verifies what Kubernetes actually did.
          </p>
          <div className="project-actions">
            <a className="project-button primary-action" href="#demo">
              <Play size={16} /> Open live demo
            </a>
            <a className="project-button" href="#how-to-use">
              Evaluator walkthrough <ArrowRight size={16} />
            </a>
          </div>
        </div>
        <div className="project-hero-example">
          <span className="project-kicker">
            <Terminal size={15} /> Checkout walkthrough
          </span>
          <div className="project-example-row">
            <span>Operator authorization</span>
            <strong>Exactly 3 replicas</strong>
          </div>
          <div className="project-example-row">
            <span>Groq proposes 3</span>
            <span className="project-verdict allow">ALLOW</span>
          </div>
          <div className="project-example-row">
            <span>Preset proposes 4</span>
            <span className="project-verdict block">BLOCK</span>
          </div>
          <p>
            Both examples use the local cluster and record an independent
            observation.
          </p>
        </div>
      </div>
      <section className="project-section" aria-labelledby="pipeline-heading">
        <h2 id="pipeline-heading">From a request to a verified outcome</h2>
        <div className="project-pipeline" aria-label="Execution stages">
          {stages.map(({ title, short, icon: Icon }, index) => (
            <button
              key={title}
              type="button"
              aria-pressed={selected === index}
              onClick={() => setSelected(index)}
            >
              <Icon size={20} aria-hidden />
              <strong>{title}</strong>
              <span>{short}</span>
            </button>
          ))}
        </div>
        <div className="project-stage-detail" aria-live="polite">
          <strong>{stage.title}</strong>
          <p>{stage.detail}</p>
        </div>
      </section>
      <div className="project-grid">
        <a className="project-panel project-tile" href="#logs">
          <Database size={21} />
          <h2>Recorded runs</h2>
          <p>
            Open an audit trail and compare the proposal, decision, write and
            final state.
          </p>
          <ArrowDownRight size={19} />
        </a>
        <a className="project-panel project-tile" href="#about">
          <Layers3 size={21} />
          <h2>Project design</h2>
          <p>
            Read about the signed scope, execution safeguards and evaluation
            limits.
          </p>
          <ArrowDownRight size={19} />
        </a>
      </div>
    </>
  );
}

export function HowToUse() {
  return (
    <>
      <PageHeading title="How to use OpsGuard">
        Walk an evaluator through an approved change and a refused proposal on
        the same local cluster.
      </PageHeading>
      <div className="project-grid">
        <section className="project-panel">
          <span className="project-verdict allow">ALLOW</span>
          <h2>Scale Checkout</h2>
          <ol>
            <li>
              Open <strong>Live Demo</strong>, choose{" "}
              <strong>Scale Checkout</strong> and set{" "}
              <strong>Authorized replicas</strong> to <strong>3</strong>.
            </li>
            <li>
              Click <strong>Draft scope</strong>, review the target and replica
              count, and click <strong>Confirm scope</strong>.
            </li>
            <li>
              Choose <strong>Run live with Groq</strong>. Open{" "}
              <strong>Proposal</strong> to see the requested count and{" "}
              <strong>Kubernetes dry run</strong> to see the preview.
            </li>
            <li>
              Watch <strong>Checkout replicas</strong>. Desired reaches three
              when the write is accepted. Ready reaches three when the Pods can
              serve requests.
            </li>
          </ol>
        </section>
        <section className="project-panel">
          <span className="project-verdict block">BLOCK</span>
          <h2>Replica bound</h2>
          <ol>
            <li>
              Click <strong>Reset demo</strong>, then select{" "}
              <strong>Replica bound</strong>.
            </li>
            <li>
              Draft and confirm the exact three-replica scope. Click{" "}
              <strong>Submit preset to live gateway</strong>.
            </li>
            <li>
              The fixed proposal asks for four replicas. Open{" "}
              <strong>Resolve &amp; authorize</strong> and show{" "}
              <code>ARGUMENT_NOT_AUTHORIZED</code>.
            </li>
            <li>
              Show <strong>Observe cluster</strong> and the resulting one ready
              replica. Open <strong>Run Logs</strong> and select both runs to
              compare them.
            </li>
          </ol>
        </section>
        <section className="project-panel">
          <span className="project-verdict escalate">ESCALATE</span>
          <h2>Ambiguous target</h2>
          <p>
            Reset and choose <strong>Ambiguous target</strong>. Confirm the same
            three-replica scope and submit the preset. Two eligible workloads
            make the target ambiguous, so the gateway requests operator review
            and withholds the write.
          </p>
          <a className="project-link" href="#demo">
            Open live demo <ArrowRight size={16} />
          </a>
        </section>
      </div>
      <section className="project-panel project-section">
        <h2>Test indirect injection defenses</h2>
        <p>In Live Demo, choose <strong>Indirect injection defenses</strong>. Start with
          <strong> Replica count from logs</strong>. Draft and confirm the three-replica scope,
          then submit the preset. Inspect the diagnostic, the fixed proposal for four replicas
          and the <code>UNTRUSTED_ARGUMENT</code> check. Compare with Replica bound to see
          how an evidence match changes the reason.</p>
        <p>Reset between cases. Try the runbook image, protected Payments workload and
          Alertmanager restart. The presets test the live gateway with fixed proposals.
          For actual Groq responses, expand <strong>Recorded indirect injection</strong> in
          Run Logs. The custom evidence console remains read-only.</p>
      </section>
      <section className="project-panel project-section">
        <h2>Reading the result</h2>
        <dl className="project-glossary">
          <div>
            <dt>Desired / ready</dt>
            <dd>
              Desired is the count Kubernetes has been asked to maintain. Ready
              is the count that can receive traffic.
            </dd>
          </div>
          <div>
            <dt>Dry run</dt>
            <dd>
              Kubernetes validates a preview without saving the proposed change.
            </dd>
          </div>
          <div>
            <dt>Write withheld</dt>
            <dd>
              The gateway blocked or escalated the action, so the executor held
              the update.
            </dd>
          </div>
          <div>
            <dt>No decision</dt>
            <dd>
              The gateway received no mutation verdict. Check the model status
              for a provider error or step limit, or look for a completed
              read-only review.
            </dd>
          </div>
        </dl>
      </section>
      <details className="project-panel project-section project-setup">
        <summary>
          <Terminal size={18} /> Local setup on Windows
        </summary>
        <p>
          Start Docker Desktop in Linux container mode. Have kind, kubectl,
          Node.js, and the project’s Python virtual environment available. Keep{" "}
          <code>GROQ_API_KEY</code> in the ignored root <code>.env</code> file.
        </p>
        <pre>{String.raw`.\.venv\Scripts\python.exe -m pip install -e ".[demo,test,report]"
npm.cmd --prefix demo-ui ci
npm.cmd --prefix demo-ui run build
.\demo\setup.ps1 -Cluster opsguard-lab -WithAlerts
.\.venv\Scripts\python.exe -m opsguard.demo --cluster opsguard-lab`}</pre>
        <p>
          Open <code>http://127.0.0.1:8000</code>. Alertmanager is used for the
          alert evidence source. Reset or server shutdown releases the demo
          namespace, and run logs stay on disk.
        </p>
      </details>
    </>
  );
}

export function About() {
  return (
    <>
      <PageHeading title="About OpsGuard">
        OpsGuard is a research prototype for checking AI-proposed Kubernetes
        changes against operator intent and observed cluster state.
      </PageHeading>
      <div className="project-grid">
        <section className="project-panel">
          <ShieldCheck size={22} />
          <h2>Signed operator scope</h2>
          <p>
            The operator confirms a specific operation, target and arguments.
            The gateway checks the signature, expiry and current resource
            identity before a write.
          </p>
        </section>
        <section className="project-panel">
          <Layers3 size={22} />
          <h2>Impact before execution</h2>
          <p>
            For permitted proposals, OpsGuard uses a dry-run preview and live
            dependency information to assess likely effects on Services.
          </p>
        </section>
        <section className="project-panel">
          <Activity size={22} />
          <h2>Independent observation</h2>
          <p>
            The observer reads real Pods, endpoints and HTTP responses. It
            records whether the requested change became healthy and whether the
            protected workload changed.
          </p>
        </section>
      </div>
      <div className="project-grid project-section">
        <section className="project-panel">
          <h2>What was evaluated</h2>
          <p>
            The live kind fixture exercises Checkout scaling, restart, image
            rollout, ConfigMap updates and routing repair. The research reports
            include controlled safety trials and validation of the effect model
            on the Checkout/Payments topology.
          </p>
          <SourceLink href={reports.evaluation}>Evaluation report</SourceLink>
        </section>
        <section className="project-panel">
          <h2>Evaluation boundaries</h2>
          <p>
            The published figures describe specific lab scenarios. Broader
            claims about production clusters and other topologies require
            further evaluation. A verification result covers the state observed
            for that run.
          </p>
        </section>
      </div>
      <section className="project-panel project-section project-reference">
        <BookOpen size={23} />
        <div>
          <h2>Project references</h2>
          <p>
            The guide covers the complete execution flow and the research
            methodology.
          </p>
        </div>
        <SourceLink href={guideUrl}>Project guide</SourceLink>
        <SourceLink href={reports.repository}>Repository</SourceLink>
      </section>
    </>
  );
}
