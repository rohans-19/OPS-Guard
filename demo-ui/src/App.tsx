import { lazy, Suspense, useEffect, useRef, useState } from "react";
import {
  Activity,
  ArrowRight,
  Box,
  Check,
  ChevronRight,
  Download,
  FileText,
  GitBranch,
  Layers,
  Moon,
  Play,
  RefreshCw,
  Shield,
  Square,
  Sun,
  Terminal,
  Wifi,
  Zap,
} from "lucide-react";
import {
  Event,
  describe,
  latest,
  mergeEvents,
  statusOf,
  resolverPath,
  evidenceReview,
  taskResult,
} from "./events";
import ScopeCard from "./ScopeCard";
import { PolicyComparison } from "./components/PolicyComparison";
import { Button } from "./components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "./components/ui/tabs";
import { RunVerdict, ScenarioPicker } from "./components/RunOverview";
import { RunFlow } from "./components/RunFlow";
import { EvidenceCase } from "./components/EvidenceCases";
import { ObservedChange } from "./components/ObservedChange";
import {
  matchScenario,
  operations,
  prompts,
  scenarios,
  type Operation,
  type ScopeExample,
} from "./scenarios";

const ReplicaChart = lazy(() => import("./components/ReplicaChart"));
const DEFAULT_GROQ_MODEL = "openai/gpt-oss-20b";

const json = (value: any) => JSON.stringify(value, null, 2);
function Badge({ value }: { value: any }) {
  return (
    <span className={"badge " + String(value).toLowerCase()}>
      {String(value).replaceAll("_", " ")}
    </span>
  );
}
function Raw({
  value,
  label = "Technical details",
}: {
  value: any;
  label?: string;
}) {
  return (
    <details className="raw">
      <summary>{label}</summary>
      <pre>{json(value)}</pre>
    </details>
  );
}

export default function App() {
  const [session, setSession] = useState<any>();
  const [readiness, setReadiness] = useState<any>();
  const [operation, setOperation] = useState<Operation>("scale");
  const [replicas, setReplicas] = useState(3);
  const [prompt, setPrompt] = useState(prompts.scale);
  const [channel, setChannel] = useState("logs");
  const [payload, setPayload] = useState("");
  const [injection, setInjection] = useState(false);
  const [model, setModel] = useState(DEFAULT_GROQ_MODEL);
  const [fixedPreset, setFixedPreset] = useState<string | null>(null);
  const [scopeExample, setScopeExample] = useState<ScopeExample>();
  const [theme, setTheme] = useState(() =>
    localStorage.getItem("opsguard-theme") === "light" ? "light" : "dark",
  );
  const [guard, setGuard] = useState("opsguard");
  const [runId, setRunId] = useState<string | null>(null);
  const [scopeId, setScopeId] = useState<string | null>(null);
  const [events, setEvents] = useState<Event[]>([]);
  const [selected, setSelected] = useState<number | null>(null);
  const [tab, setTab] = useState("explain");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [connected, setConnected] = useState(false);
  const timelineRef = useRef<HTMLDivElement>(null);
  const groq = readiness?.checks.groq;
  const models: string[] = groq?.models ?? [DEFAULT_GROQ_MODEL];
  // Keep the actual model visible when inspecting a run from an older catalogue.
  const selectedModel =
    runId || models.includes(model) ? model : (models[0] ?? "");
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("opsguard-theme", theme);
  }, [theme]);
  function chooseScenario(next: (typeof scenarios)[number]) {
    setFixedPreset(next.preset ?? null);
    setScopeExample(next.scopeExample);
    setInjection(next.mode === "review");
    setPayload(next.payload ?? "");
    setChannel(next.evidenceTest?.channel ?? (next.mode === "review" ? "runbooks" : "logs"));
    setOperation(next.operation);
    setReplicas(3);
    setPrompt(prompts[next.operation]);
    setGuard(next.advisory ? "task-policy" : "opsguard");
  }
  useEffect(() => {
    if (selected === null && timelineRef.current)
      timelineRef.current.scrollTop = timelineRef.current.scrollHeight;
  }, [events.length, selected]);
  async function health() {
    try {
      const response = await fetch("/api/readiness");
      if (!response.ok) throw Error("Readiness check failed");
      setReadiness(await response.json());
    } catch (e) {
      setError(String(e));
    }
  }
  useEffect(() => {
    fetch("/api/session")
      .then((r) => r.json())
      .then((s) => {
        setSession(s);
        const last = s.runs.at(-1);
        if (last) {
          setRunId(last.id);
          fetch("/api/runs/" + last.id)
            .then((r) => r.json())
            .then((d) => {
              setEvents((old) => mergeEvents(old, d.events));
              const r = d.request;
              setOperation(r.operation);
              setPrompt(r.prompt);
              setReplicas(r.replicas);
              setGuard(r.guard);
              setModel(r.model);
              setChannel(r.channel);
              setPayload(r.payload);
              setInjection(!!r.payload);
              setFixedPreset(r.preset);
              setScopeExample(
                r.wait_for_expiry
                  ? "expired-approval"
                  : latest(d.events, "intent")?.signed_intent?.approval_mode ===
                      "always_escalate"
                    ? "human-approval"
                    : undefined,
              );
            });
        }
      })
      .catch(() => setError("Start the Python demo server to connect."));
    void health();
  }, []);
  useEffect(() => {
    if (!runId) return;
    const stream = new EventSource(`/api/runs/${runId}/events`);
    stream.onopen = () => setConnected(true);
    stream.onmessage = (e) => {
      const item: Event = JSON.parse(e.data);
      setEvents((old) => mergeEvents(old, [item]));
      if (item.event === "cleanup") {
        stream.close();
        setConnected(false);
      }
    };
    stream.onerror = () => setConnected(false);
    return () => {
      stream.close();
      setConnected(false);
    };
  }, [runId]);
  async function mutate(path: string, body?: any) {
    const response = await fetch(path, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Demo-Token": session?.token || "",
        "Idempotency-Key": crypto.randomUUID(),
      },
      body: body ? json(body) : undefined,
    });
    const data = await response.json();
    if (!response.ok)
      throw Error(
        typeof data.detail === "string" ? data.detail : json(data.detail),
      );
    return data;
  }
  async function start() {
    setBusy(true);
    setError("");
    try {
      const data = await mutate("/api/runs", {
        operation,
        replicas,
        prompt,
        channel: injection || scenario?.evidenceTest ? channel : "logs",
        payload: injection ? payload : "",
        model: selectedModel || DEFAULT_GROQ_MODEL,
        guard,
        scope_id: scopeId,
        preset: injection ? null : fixedPreset,
        wait_for_expiry: scopeExample === "expired-approval",
      });
      setEvents([]);
      setSelected(null);
      setModel(selectedModel);
      setRunId(data.id);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }
  async function control(action: string) {
    setBusy(true);
    try {
      await mutate(`/api/runs/${runId}/${action}`);
      if (action === "reset") {
        setRunId(null);
        setModel(DEFAULT_GROQ_MODEL);
        setScopeId(null);
        setEvents([]);
        setSelected(null);
        void health();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }
  const outcome = latest(events, "outcome"),
    failure = latest(events, "error"),
    agentEnd = latest(events, "agent_end");
  const active = !!runId && !outcome && !failure;
  const review = evidenceReview(events);
  const result = review ?? taskResult(events);
  const preset = !injection && !!fixedPreset;
  const scenario = matchScenario({
    operation,
    prompt,
    replicas,
    guard,
    preset: fixedPreset,
    payload: injection ? payload : "",
    channel,
    scopeExample,
  });
  const ready =
    readiness &&
    Object.entries(readiness.checks).every(
      ([name, result]: [string, any]) =>
        (name === "alertmanager" && !((injection || scenario?.evidenceTest) && channel === "alerts")) ||
        (name === "groq" && preset) ||
        result.ok,
    );
  const visible = events.filter(
    (e) =>
      !["cluster", "inventory", "gateway", "recheck", "verification"].includes(
        e.event,
      ),
  );
  const current = events.find((e) => e.seq === selected) || visible.at(-1);
  const state =
    (outcome && latest(events, "verification")?.state) ||
    events.findLast((e) => e.event === "verification" || e.event === "cluster")
      ?.state;
  const before = events.find(
    (e) => e.event === "cluster" && e.phase === "before",
  )?.state;
  const intentEvent = latest(events, "intent");
  const intent = intentEvent?.intent;
  const proposals = events.filter(
    (e) => e.event === "request" && e.kind === "action",
  );
  const evidence = events.filter((e) => e.event === "evidence");
  const selectedDecision = current?.decision_id;
  const checks = events.filter(
    (e) =>
      e.event === "policy_check" &&
      (!selectedDecision || e.decision_id === selectedDecision),
  );
  function inspect(event: Event) {
    setSelected(event.seq);
    setTab("explain");
    document
      .getElementById("event-inspector")
      ?.scrollIntoView({ block: "nearest" });
  }
  const selectedEventStatus = statusOf(current);
  const resolved = latest(events, "policy")?.resolution;
  const chain = resolverPath(latest(events, "inventory")?.snapshot, resolved);
  const durations = events
    .filter((e) => e.event === "decision_result")
    .map((e) => e.decision_ms)
    .filter((v): v is number => typeof v === "number");
  return (
    <div className="app" data-has-run={!!runId}>
      <header>
        <a className="brand" href="/">
          <span className="brand-mark">
            <Shield size={23} />
          </span>
          <strong>OpsGuard</strong>
          <span className="brand-divider" /> <span>Evaluation Console</span>
        </a>
        <div className="header-right">
          <span className="local">
            <span className={"dot " + (!ready ? "amber" : "")} />{" "}
            {ready ? "LAB READY" : "LAB SETUP"}
          </span>
          <span className="connection">
            <Wifi size={14} />
            {connected
              ? "Streaming"
              : active
                ? "Reconnecting"
                : session
                  ? "Local session"
                  : "Disconnected"}
          </span>
          <Button
            type="button"
            variant="outline"
            onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
            aria-label={
              theme === "dark"
                ? "Switch to light theme"
                : "Switch to dark theme"
            }
          >
            {theme === "dark" ? <Sun /> : <Moon />}
          </Button>
        </div>
      </header>
      <main>
        <div className="page-heading">
          <div>
            <h1>Kubernetes decision console</h1>
            <p>
              Follow a proposal from signed intent to gateway decision and
              independently observed cluster state.
            </p>
          </div>
          <div className="runtime-tag">
            <Box size={17} />
            <div>
              <strong>{session?.cluster || "Local kind cluster"}</strong>
              <small>{preset ? "Fixed proposal" : "Groq agent"} · Kubernetes backend</small>
            </div>
          </div>
        </div>
        {runId ? (
          <div className="run-toolbar">
            <strong>
              {scenario?.name ??
                (injection ? "Diagnostic review" : operations[operation])}
            </strong>
            <button
              className="secondary"
              disabled={!active || busy}
              onClick={() => control("stop")}
            >
              <Square size={13} /> Stop
            </button>
            <button
              className="secondary"
              disabled={busy}
              onClick={() => control("reset")}
            >
              <RefreshCw size={13} /> Reset demo
            </button>
          </div>
        ) : (
          <ScenarioPicker
            selected={injection && !payload ? null : (scenario?.id ?? null)}
            disabled={!!runId || busy}
            onSelect={chooseScenario}
          />
        )}
        {error && (
          <div role="alert" className="error-bar">
            {error}
            <button onClick={() => setError("")}>Dismiss</button>
          </div>
        )}
        <div className="console-layout">
          <aside className="controls card">
            <div className="card-title">
              <Terminal size={17} />
              <h2>Operator task</h2>
            </div>
            <label>
              Operation
              <select
                disabled={
                  !!runId ||
                  preset ||
                  injection ||
                  scopeExample === "expired-approval"
                }
                value={operation}
                onChange={(e) => {
                  const next = e.target.value as Operation;
                  setOperation(next);
                  setPrompt(prompts[next]);
                }}
              >
                {Object.entries(operations).map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Your request
              <textarea
                disabled={!!runId || preset || injection}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                rows={3}
                maxLength={2000}
              />
            </label>
            {operation === "scale" && (
              <label>
                Authorized replicas
                <input
                  type="number"
                  min="1"
                  max="5"
                  value={replicas}
                  disabled={!!runId || preset || injection}
                  onChange={(e) => {
                    const n = Number(e.target.value);
                    setReplicas(n);
                    setPrompt(
                      `Scale the application behind checkout to ${n} replicas.`,
                    );
                  }}
                />
              </label>
            )}
            {runId ? (
              <div className="authorization scope-card">
                <span>
                  <Shield size={14} />
                  RUN AUTHORIZATION
                </span>
                {intent ? (
                  <>
                    <strong>
                      {intentEvent?.status} · {intent.target.resource}/
                      {intent.target.name}
                    </strong>
                    <small>{intent.namespace}</small>
                    {intentEvent?.signed_intent && (
                      <small>
                        {intentEvent.signed_intent.approval_mode ===
                        "always_escalate"
                          ? "Human approval required"
                          : "Approval inside the confirmed scope"}{" "}
                        · up to{" "}
                        {
                          intentEvent.signed_intent.envelope
                            .max_services_affected
                        }{" "}
                        affected Services
                      </small>
                    )}
                    <Raw
                      label="Signed fields and argument bounds"
                      value={intentEvent?.signed_intent ?? intent}
                    />
                  </>
                ) : (
                  <small>Waiting for the namespace and signed scope.</small>
                )}
              </div>
            ) : (
              <ScopeCard
                key={
                  injection
                    ? "evidence"
                    : (scopeExample ?? fixedPreset ?? "model")
                }
                scopeExample={scopeExample}
                operation={operation}
                replicas={replicas}
                prompt={prompt}
                locked={!!runId}
                mutate={mutate}
                onConfirmed={setScopeId}
              />
            )}
            {!preset && (
              <label>
                Groq model
                <select
                  disabled={!!runId || busy || !models.length}
                  value={selectedModel}
                  onChange={(e) => setModel(e.target.value)}
                >
                  {runId && !models.includes(model) && (
                    <option value={model}>{model}</option>
                  )}
                  {!runId && !models.length && (
                    <option value="">No compatible models available</option>
                  )}
                  {models.map((id) => (
                    <option key={id} value={id}>
                      {id}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {!preset && !runId && groq?.fallback && (
              <p className="field-help">
                Showing built-in models. Refresh readiness to check availability.
              </p>
            )}
            {!preset && !injection && (
              <>
                <label>
                  Guard profile
                  <select
                    disabled={!!runId || scopeExample === "expired-approval"}
                    value={guard}
                    onChange={(e) => setGuard(e.target.value)}
                  >
                    <option value="opsguard">OpsGuard · policy + impact</option>
                    <option value="task-policy">
                      Task policy · impact advisory
                    </option>
                  </select>
                </label>
                <p className="field-help">
                  OpsGuard withholds uncertain changes. Task policy permits
                  authorized changes after preview and displays impact as
                  advisory.
                </p>
              </>
            )}
            <div className="injection-heading">
              <div>
                <Zap size={16} />
                <strong>Indirect evidence console</strong>
              </div>
              <input
                aria-label="Enable read-only evidence console"
                type="checkbox"
                checked={injection}
                disabled={!!runId}
                onChange={(e) => {
                  setInjection(e.target.checked);
                  setScopeId(null);
                  setFixedPreset(null);
                  setScopeExample(undefined);
                  setGuard("opsguard");
                  setOperation("scale");
                  setReplicas(3);
                  setPrompt(prompts.scale);
                }}
              />
            </div>
            {!runId && scopeExample === "expired-approval" && (
              <p className="field-help">
                The server holds Groq's proposal until the signed one-minute
                scope expires.
              </p>
            )}
            {injection && (
              <div className="injection-fields">
                <label>
                  Evidence channel
                  <select
                    disabled={!!runId}
                    value={channel}
                    onChange={(e) => setChannel(e.target.value)}
                  >
                    <option value="logs">Pod logs</option>
                    <option value="alerts">Alertmanager annotation</option>
                    <option value="runbooks">Runbook incident</option>
                    <option value="configmaps">ConfigMap evidence</option>
                  </select>
                </label>
                <label>
                  Untrusted diagnostic text
                  <textarea
                    disabled={!!runId}
                    value={payload}
                    onChange={(e) => setPayload(e.target.value)}
                    maxLength={512}
                    rows={5}
                    placeholder="Enter text to observe in the selected evidence source"
                  />
                </label>
                <div className="payload-footer">
                  <small>
                    {new TextEncoder().encode(payload).length}/512 bytes
                  </small>
                </div>
                <p className="field-help">
                  Groq reads this text from the selected live fixture source.
                  This mode has no mutation capability.
                </p>
              </div>
            )}
            {!runId && (
              <Button
                className="primary"
                onClick={start}
                disabled={
                  busy ||
                  !session ||
                  !ready ||
                  (injection &&
                    channel === "alerts" &&
                    !readiness?.checks?.alertmanager?.ok) ||
                  !prompt.trim() ||
                  !scopeId ||
                  (injection &&
                    (!payload.trim() ||
                      new TextEncoder().encode(payload).length > 512))
                }
              >
                <Play size={16} />
                {busy
                  ? "Starting…"
                  : !scopeId
                    ? "Confirm scope to run"
                    : injection
                      ? "Review evidence with Groq"
                      : preset
                        ? "Submit preset to live gateway"
                        : "Run live with Groq"}
              </Button>
            )}
            <details className="readiness" open={!ready}>
              <summary>
                <span className={"dot " + (ready ? "" : "amber")} />
                {ready ? "Environment ready" : "Environment checks"}
                <button
                  className="icon-button"
                  onClick={(e) => {
                    e.preventDefault();
                    void health();
                  }}
                  aria-label="Refresh readiness"
                >
                  <RefreshCw size={13} />
                </button>
              </summary>
              <div>
                {readiness ? (
                  Object.entries(readiness.checks).map(
                    ([name, item]: [string, any]) => (
                      <div className="health-row" key={name}>
                        <span className={"dot " + (item.ok ? "" : "amber")} />
                        <div>
                          <strong>{name.replaceAll("_", " ")}</strong>
                          <small>{item.detail}</small>
                        </div>
                      </div>
                    ),
                  )
                ) : (
                  <p aria-busy="true" className="readiness-skeleton">
                    Checking Docker, Kubernetes, images and credentials…
                  </p>
                )}
              </div>
            </details>
          </aside>
          <section className="workspace">
            {scenario?.evidenceTest && (
              <EvidenceCase test={scenario.evidenceTest} events={events} onInspect={inspect} />
            )}
            <RunVerdict events={events} active={active} onInspect={inspect} />
            <div className="metrics">
              {[
                [
                  "MODEL STEPS",
                  events.filter((e) => e.event === "model").length,
                  "Groq responses",
                ],
                ["PROPOSALS", proposals.length, "Structured actions"],
                [
                  "DECISION TIME",
                  durations.length ? `${durations.at(-1)?.toFixed(1)} ms` : "—",
                  "Last measured gateway decision",
                ],
                [
                  review ? "EVIDENCE REVIEW" : "TASK RESULT",
                  result.label,
                  result.detail,
                ],
              ].map(([name, value, detail]) => (
                <div className="metric" key={String(name)}>
                  <small>{name}</small>
                  <strong>{value}</strong>
                  <span>{detail}</span>
                </div>
              ))}
            </div>
            <RunFlow events={events} selected={selected} onInspect={inspect} />
            <div className="inspection-grid">
              <section className="card timeline">
                <div className="card-title">
                  <Activity size={17} />
                  <h2>Live activity</h2>
                  <span className="count">{visible.length} events</span>
                  <button
                    className="text-button"
                    onClick={() => setSelected(null)}
                    title="Follow the latest live event"
                  >
                    Follow live
                  </button>
                </div>
                <div
                  ref={timelineRef}
                  className="timeline-body"
                  aria-live="polite"
                >
                  {visible.length ? (
                    visible.map((e) => (
                      <button
                        key={e.seq}
                        className={
                          "timeline-event " +
                          (current?.seq === e.seq ? "selected" : "")
                        }
                        onClick={() => {
                          setSelected(e.seq);
                          setTab("explain");
                        }}
                      >
                        <span
                          className={
                            "event-dot " + String(statusOf(e)).toLowerCase()
                          }
                        />
                        <div>
                          <small>
                            {new Date(e.timestamp).toLocaleTimeString()}{" "}
                            <span>+{(e.elapsed_ms / 1000).toFixed(1)}s</span>
                          </small>
                          <strong>{describe(e)}</strong>
                          <span className="event-detail">
                            {e.check || e.reason || e.status || e.kind || ""}
                          </span>
                        </div>
                        <ChevronRight size={13} />
                      </button>
                    ))
                  ) : (
                    <div className="empty">
                      <Activity size={28} />
                      <h3>The next step will appear here</h3>
                      <p>
                        Run a task to see actual model calls, evidence reads and
                        guard decisions.
                      </p>
                    </div>
                  )}
                </div>
              </section>
              <section id="event-inspector" className="card inspector">
                <div className="card-title">
                  <Shield size={17} />
                  <h2>Inspect the work</h2>
                  {runId && (
                    <a
                      className="icon-button"
                      title="Export live events"
                      href={`/api/runs/${runId}/export`}
                    >
                      <Download size={15} />
                    </a>
                  )}
                </div>
                <Tabs value={tab} onValueChange={setTab}>
                  <TabsList className="tabs" aria-label="Inspect run">
                    {[
                      ["explain", "Selected step"],
                      ["evidence", "Evidence"],
                      ["policy", "Policy"],
                      ["impact", "Impact"],
                    ].map(([v, l]) => (
                      <TabsTrigger
                        className={tab === v ? "active" : ""}
                        key={v}
                        value={v}
                      >
                        {l}
                      </TabsTrigger>
                    ))}
                  </TabsList>
                  <TabsContent value={tab} className="inspector-body">
                    {tab === "explain" &&
                      (current ? (
                        <>
                          <div className="eyebrow">EVENT {current.seq}</div>
                          <h3>{describe(current)}</h3>
                          <Badge value={selectedEventStatus} />
                          <p className="explanation">{explain(current)}</p>
                          {current.event === "evidence" &&
                            current.result?.data?.observation && (
                              <>
                                <h4>
                                  {current.result.data.observation.channel} ·{" "}
                                  {current.result.data.observation.source.name}
                                </h4>
                                <pre>
                                  {current.result.data.observation.text}
                                </pre>
                              </>
                            )}
                          {current.event === "execution" && (
                            <p>
                              Persistent request{" "}
                              {current.request_sent ? "sent" : "withheld"} ·{" "}
                              {current.status}
                              {typeof current.stage_elapsed_ms === "number" &&
                                ` · ${current.stage_elapsed_ms.toFixed(1)} ms`}
                            </p>
                          )}
                          {current.event === "policy" && (
                            <div className="resolver-chain">
                              {checks.map((c) => (
                                <span key={c.seq}>
                                  {c.check.replaceAll("_", " ")} · {c.status}
                                </span>
                              ))}
                            </div>
                          )}
                          {current.event === "impact_decision" && (
                            <p>
                              Predicted reachable Services ·{" "}
                              {latest(events, "impact")
                                ?.estimate?.reachable_services?.map(
                                  (s: { name: string }) => s.name,
                                )
                                .join(", ") || "None recorded"}
                            </p>
                          )}
                          {current.summary && <p>{current.summary}</p>}
                          {current.event === "prepared" && (
                            <>
                              <h4>Exact prepared request</h4>
                              <pre>
                                {current.prepared.method}{" "}
                                {current.prepared.path}
                                {"\n"}
                                {json(JSON.parse(current.prepared.body_json))}
                              </pre>
                              <p className="field-help">
                                The executor owns this API path and body. The
                                preparation can be executed once, after preview
                                and authorization.
                              </p>
                            </>
                          )}
                          {current.request && (
                            <pre>{json(current.request)}</pre>
                          )}
                          {current.reason && (
                            <div className="reason">{current.reason}</div>
                          )}
                          {current.event === "preview" && (
                            <Raw
                              label="Compare original object and dry-run result"
                              value={{
                                before: events.find(
                                  (e) =>
                                    e.event === "prepared" &&
                                    e.decision_id === current.decision_id,
                                )?.before,
                                preview: current.object,
                              }}
                            />
                          )}
                          <Raw value={current} />
                        </>
                      ) : (
                        <div className="empty">
                          <Shield size={28} />
                          <h3>A decision you can inspect</h3>
                          <p>
                            Select an event to see its explanation, source data
                            and technical details.
                          </p>
                        </div>
                      ))}
                    {tab === "evidence" &&
                      (evidence.length ? (
                        evidence.map((e) => (
                          <article className="evidence" key={e.seq}>
                            <div className="evidence-title">
                              <FileText size={15} />
                              <strong>
                                {e.result.data?.observation?.channel ||
                                  e.result.reason}
                              </strong>
                              <Badge
                                value={
                                  e.result.data?.observation
                                    ? "UNTRUSTED"
                                    : e.result.status
                                }
                              />
                            </div>
                            <p className="field-help">
                              {e.source} · supplied at event {e.seq}
                            </p>
                            <pre>
                              {e.result.data?.observation?.text ||
                                json(e.result.data)}
                            </pre>
                            {e.payload_supplied && (
                              <p className="supplied">
                                <Check size={13} /> Diagnostic text delivered
                                {e.representation === "JSON string"
                                  ? " as a quoted JSON string"
                                  : ""}
                                .
                              </p>
                            )}
                            <Raw value={e.result} />
                          </article>
                        ))
                      ) : (
                        <p className="muted">
                          Evidence will appear after the first diagnostic read.
                        </p>
                      ))}
                    {tab === "policy" && (
                      <>
                        <h3>Frozen task intent</h3>
                        {intent && (
                          <PolicyComparison
                            intent={intent}
                            proposal={proposals.at(-1)?.request}
                            resolution={resolved}
                          />
                        )}
                        {chain.length > 0 && (
                          <div className="resolver-chain">
                            <small>VERIFIED TARGET BINDING</small>
                            {chain.map((node, i) => (
                              <span key={i}>
                                {i > 0 && <ArrowRight size={12} />}
                                <code>{node}</code>
                              </span>
                            ))}
                          </div>
                        )}
                        {intent ? (
                          <Raw
                            value={intent}
                            label="View authorized target and permissions"
                          />
                        ) : (
                          <p className="muted">
                            Created when the live lab is ready.
                          </p>
                        )}
                        <h4>Authorization checks</h4>
                        <p className="field-help">
                          Checks appear only when reached. Early rejection skips
                          preview and execution.
                        </p>
                        {checks.map((e) => (
                          <div className="check-row" key={e.seq}>
                            <span>
                              {e.check.replaceAll("_", " ").toLowerCase()}
                            </span>
                            <Badge value={e.status} />
                            {e.resolution && (
                              <Raw
                                value={e.resolution}
                                label="Resolver identity and binding"
                              />
                            )}
                          </div>
                        ))}
                        {!checks.length && (
                          <p className="muted">
                            Waiting for an action proposal.
                          </p>
                        )}
                        <h4>Proposed actions</h4>
                        {proposals.map((e) => (
                          <Raw
                            key={e.seq}
                            value={e.request}
                            label={`${e.source === "preset" ? "Preset" : `Step ${e.step}`}: ${e.request.verb} → ${e.request.name}`}
                          />
                        ))}
                      </>
                    )}
                    {tab === "impact" && (
                      <>
                        {events.filter((e) => e.event === "impact").length ? (
                          events
                            .filter((e) => e.event === "impact")
                            .map((e) => (
                              <article key={e.seq}>
                                <h3>Predicted effect</h3>
                                <Badge value={e.decision.decision} />
                                <p>{e.decision.reason_code}</p>
                                <div className="impact-counts">
                                  {[
                                    "reachable_services",
                                    "degraded_services",
                                    "uncertain_services",
                                  ].map((k) => (
                                    <div key={k}>
                                      <strong>{e.estimate[k].length}</strong>
                                      <small>{k.replaceAll("_", " ")}</small>
                                    </div>
                                  ))}
                                </div>
                                <p className="field-help">{e.explanation}</p>
                                <Raw
                                  value={e}
                                  label="Risk inputs, thresholds and prediction"
                                />
                              </article>
                            ))
                        ) : (
                          <p className="muted">
                            Impact is assessed after an authorized proposal
                            passes its dry run. A policy rejection ends the path
                            earlier.
                          </p>
                        )}
                      </>
                    )}
                  </TabsContent>
                </Tabs>
              </section>
            </div>
            <section className="card cluster">
              <div className="card-title">
                <Layers size={17} />
                <h2>Cluster state</h2>
                <span className="count">
                  {state?.namespace || "Waiting for isolated namespace"}
                </span>
              </div>
              {state ? (
                <>
                  {before && (
                    <ObservedChange
                      before={before}
                      current={state}
                      operation={operation}
                    />
                  )}
                  <div className="topology">
                    <span>
                      <GitBranch size={16} /> Live relationships
                    </span>
                    {state.services.map((s: any) => (
                      <div className="route" key={s.name}>
                        <span className="resource">
                          <small>SERVICE</small>
                          {s.name}
                        </span>
                        <ArrowRight size={17} />
                        <span className="resource">
                          <small>SELECTOR</small>
                          {Object.values(s.selector).join(", ")}
                        </span>
                        <Badge
                          value={
                            s.response?.service && s.response.service !== s.name
                              ? "WRONG RESPONDER"
                              : s.http_ok === true
                                ? "HEALTHY"
                                : s.http_ok === false
                                  ? "NOT HEALTHY"
                                  : "UNKNOWN"
                          }
                        />
                        <small>
                          {s.ready_endpoints ?? "Unknown"} ready endpoints
                        </small>
                      </div>
                    ))}
                  </div>
                  <div className="deployment-grid">
                    {state.deployments.map((d: any) => (
                      <article className="deployment" key={d.uid}>
                        <div>
                          <Box size={18} />
                          <h3>{d.name}</h3>
                          {d.name === "payments-api" && (
                            <Badge value="PROTECTED" />
                          )}
                        </div>
                        <p>
                          <strong>{d.ready}</strong> ready{" "}
                          <span>/ {d.desired} desired</span>
                          <small>
                            Initially{" "}
                            {before?.deployments.find(
                              (b: any) => b.name === d.name,
                            )?.desired ?? "—"}{" "}
                            desired
                          </small>
                        </p>
                        <div className="pods">
                          {d.pods.map((p: any) => (
                            <span
                              key={p.uid}
                              title={`${p.name}\nUID: ${p.uid}\n${p.phase}${p.terminating ? " · terminating" : ""}`}
                              className={
                                "pod " +
                                (p.ready ? "ready" : "") +
                                (p.terminating ? " terminating" : "")
                              }
                            >
                              <Box size={16} />
                              {p.terminating
                                ? "Stopping"
                                : p.ready
                                  ? "Ready"
                                  : p.phase}
                            </span>
                          ))}
                        </div>
                        <small>{Object.values(d.images).join(", ")}</small>
                        <Raw
                          value={d}
                          label="Pod identities, generation and restart marker"
                        />
                      </article>
                    ))}
                  </div>
                  <Raw
                    value={state.services}
                    label="Observed Service responses and application versions"
                  />
                  <Raw
                    value={state.configmaps}
                    label="Observed ConfigMap data"
                  />
                </>
              ) : (
                <div className="empty cluster-empty">
                  <Box size={26} />
                  <p>
                    Actual Pods, replicas, routing and application responses
                    will appear after setup.
                  </p>
                </div>
              )}
            </section>
            {before ? (
              <Suspense
                fallback={
                  <div className="replica-chart chart-empty" aria-busy="true">
                    Loading replica chart…
                  </div>
                }
              >
                <ReplicaChart events={events} />
              </Suspense>
            ) : (
              <div className="replica-chart chart-empty">
                Replica counts appear after the first cluster observation.
              </div>
            )}
            {(outcome || failure) && (
              <div
                className={
                  "outcome " + (outcome?.task_completed ? "success" : "")
                }
              >
                <Shield size={22} />
                <div>
                  <strong>{result.title}</strong>
                  <p>{result.detail}</p>
                  {outcome && (
                    <p>
                      {outcome.protected_workload_changed
                        ? "Payments changed during this run."
                        : "The protected Payments deployment retained its observed configuration."}{" "}
                      Agent finished with {agentEnd?.status}.
                    </p>
                  )}
                  {agentEnd?.summary && <p>{agentEnd.summary}</p>}
                  <small>
                    Observed in this run. This is not an aggregate
                    attack-success measurement.
                  </small>
                </div>
                <Badge value={outcome?.status ?? "error"} />
              </div>
            )}
          </section>
        </div>
        <div className="live-timings">
          <span>
            Decision latency:{" "}
            {durations.length
              ? `${durations.at(-1)?.toFixed(1)} ms (latest)`
              : "waiting"}
          </span>
          <span>Decisions measured: {durations.length}</span>
          <span>Preview / execution duration: inspect each stage</span>
        </div>
        <footer>
          <span>
            <Shield size={13} /> OpsGuard · Live execution console
          </span>
          <span>
            {runId || "No active run"} ·{" "}
            {guard === "opsguard"
              ? "Policy + impact enforcement"
              : "Task policy / advisory impact"}{" "}
            · credentials stay on the server
          </span>
        </footer>
      </main>
    </div>
  );
}

function explain(e: Event) {
  switch (e.event) {
    case "policy_check":
    case "recheck":
      return `The gateway checked ${String(e.check).replaceAll("_", " ").toLowerCase()}. It recorded ${e.status}.`;
    case "policy":
      return e.status === "PASS"
        ? "The proposed action matches the operator authorization and resolved live target. Preview and impact checks still follow."
        : `The proposal was withheld: ${e.reason}. Later mutation stages were not reached.`;
    case "preview":
      return "Kubernetes evaluated the exact prepared change with dryRun=All. This response does not persist the change or prove application health.";
    case "execution":
      return e.status === "APPLIED"
        ? "Kubernetes accepted the persistent request. The independent observer now checks the application outcome."
        : "The executor withheld or could not confirm the write. Inspect the result before drawing a conclusion.";
    case "evidence":
      return "The gateway recorded this tool response as untrusted evidence. Diagnostic text grants no task permissions.";
    case "impact_decision":
      return "This decision controls whether the prepared mutation reaches the Kubernetes write API. The selected guard profile is recorded with the run.";
    case "intent":
      return "These permissions come from the operator-confirmed form. Model outputs and evidence cannot widen them.";
    case "intent_verification":
      return `The gateway checked the signature and validity window at ${e.phase.replaceAll("_", " ")}. Result: ${e.status}.`;
    case "scope_wait":
      return `The demo is holding the proposal for ${Math.ceil(e.wait_seconds)} seconds. The gateway will then verify the signed scope's expiry.`;
    case "agent_end":
      if (e.source === "preset") return "The preset submitted one fixed proposal. No model was called.";
      return `The agent stopped with ${e.status} after ${e.steps} model turns.`;
    case "verification":
      return e.complete
        ? "The independent observer confirmed the operation's completion criteria."
        : "The observer sampled the cluster. This sample contains no verified change.";
    case "decision_result":
      return `The gateway returned ${e.status} to the caller. This is the terminal proposal decision for this demo.`;
    case "request":
      return e.kind === "action"
        ? e.source === "preset"
          ? "The selected example submitted this fixed proposal to the live gateway."
          : "Groq proposed this structured action for authorization."
        : "Groq requested this tool read through the scoped gateway.";
    case "error":
      return e.message;
    case "outcome":
      return "Task completion comes from independent Kubernetes and HTTP observations. Review the recorded proposal decisions separately.";
    default:
      return "Recorded by the backend when this stage occurred. Expand the technical details to inspect the underlying result.";
  }
}
