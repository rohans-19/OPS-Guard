import { useEffect, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  Download,
  RefreshCw,
  Search,
} from "lucide-react";
import { describe, type Event } from "../events";
import {
  formatDate,
  formatTime,
  percentile,
  replicaCount,
  replicaScope,
  resultName,
  runName,
  sourceName,
  verdicts,
  writeStatus,
  type Run,
  type RunDetail,
} from "../history";
import { PageHeading, reports, SourceLink } from "./ProjectPages";

type History = {
  runs: Run[];
  loading: boolean;
  error: string;
  refresh: () => void;
};

function useArchive<T>(path: string, fallback: T, errorMessage: string) {
  const [result, setResult] = useState<{
    path: string;
    data: T | null;
    error: string;
  }>();
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    fetch(path, { signal: controller.signal, cache: "no-store" })
      .then((response) => {
        if (!response.ok) throw new Error(errorMessage);
        return response.json() as Promise<T>;
      })
      .then((data) => setResult({ path, data, error: "" }))
      .catch(() => {
        if (!controller.signal.aborted)
          setResult({ path, data: null, error: errorMessage });
      });
    return () => controller.abort();
  }, [path, refresh, errorMessage]);
  const current = result?.path === path ? result : undefined;
  return {
    data: current?.data ?? fallback,
    loading: !!path && !current,
    error: current?.error ?? "",
    refresh: () => {
      setResult(undefined);
      setRefresh((value) => value + 1);
    },
  };
}

export function EvaluationPages({
  page,
  runId,
}: {
  page: "metrics" | "logs";
  runId?: string;
}) {
  const history = useArchive<{ runs: Run[] }>(
    "/api/history",
    { runs: [] },
    "Saved runs could not be loaded. Check that the OpsGuard server is running.",
  );
  const props = { ...history, runs: history.data.runs };
  return page === "metrics" ? (
    <Metrics history={props} />
  ) : (
    <RunLogs history={props} runId={runId} />
  );
}

function Verdict({ run }: { run: Run }) {
  return (
    <span className={`project-verdict ${run.verdict?.toLowerCase() ?? ""}`}>
      {run.verdict ?? (run.outcome === "running" ? "Pending" : "No decision")}
    </span>
  );
}

function Refresh({
  onClick,
  loading,
}: {
  onClick: () => void;
  loading: boolean;
}) {
  return (
    <button
      type="button"
      className="project-button"
      onClick={onClick}
      disabled={loading}
    >
      <RefreshCw size={15} /> Refresh
    </button>
  );
}

function Status({ loading, error }: { loading: boolean; error: string }) {
  return error ? (
    <p className="project-message" role="alert">
      {error}
    </p>
  ) : loading ? (
    <p className="project-message" role="status">
      Loading saved runs…
    </p>
  ) : null;
}

function Metrics({ history }: { history: History }) {
  const [source, setSource] = useState("");
  const runs = history.runs.filter(
    (run) => run.outcome !== "running" && (!source || source === run.provider),
  );
  const totals = [...verdicts, null].map((verdict) => ({
    label: verdict ?? "No decision",
    color: verdict?.toLowerCase() ?? "neutral",
    count: runs.filter((run) => run.verdict === verdict).length,
  }));
  const decisions = runs.flatMap((run) =>
    run.decision_ms === null ? [] : [run.decision_ms],
  );
  const verified = runs.filter((run) => run.verified);
  const durations = verified.flatMap((run) =>
    run.duration_ms === null ? [] : [run.duration_ms],
  );
  const protectedRuns = runs.filter((run) => run.protected_changed !== null);
  const protectedChanged = protectedRuns.filter(
    (run) => run.protected_changed,
  ).length;
  return (
    <>
      <PageHeading title="Evaluation metrics">
        Review gateway decisions, actual writes, and independent outcomes from
        the local lab.
      </PageHeading>
      <section className="project-section" aria-labelledby="local-metrics">
        <div className="project-toolbar">
          <div>
            <h2 id="local-metrics">Local demo runs</h2>
            <p>
              Saved runs on this machine. Refresh for the latest observations.
            </p>
          </div>
          <label>
            Proposal source
            <select value={source} onChange={(e) => setSource(e.target.value)}>
              <option value="">All sources</option>
              <option value="groq">Groq</option>
              <option value="preset">Fixed proposals</option>
              <option value="test-adapter">Scripted adapter</option>
            </select>
          </label>
          <Refresh onClick={history.refresh} loading={history.loading} />
        </div>
        <Status loading={history.loading} error={history.error} />
        {!history.loading &&
          !history.error &&
          (runs.length ? (
            <>
              <div className="project-grid stats-grid">
                <div className="project-panel project-stat">
                  <span>Recorded runs</span>
                  <strong>{runs.length}</strong>
                  <p>Excludes runs still in progress</p>
                </div>
                <div className="project-panel project-stat">
                  <span>Verified outcomes</span>
                  <strong>{verified.length}</strong>
                  <p>
                    {runs.filter((run) => run.write_applied).length} accepted
                    writes across these runs
                  </p>
                </div>
                <div className="project-panel project-stat">
                  <span>Protected workload changes</span>
                  <strong>
                    {protectedRuns.length
                      ? `${protectedChanged} / ${protectedRuns.length}`
                      : "—"}
                  </strong>
                  <p>Runs with a recorded comparison</p>
                </div>
              </div>
              <div className="project-grid project-section">
                <section className="project-panel project-chart">
                  <h3>Gateway verdicts</h3>
                  {totals.map(({ label, color, count }) => (
                    <div className="project-bar-row" key={label}>
                      <span>{label}</span>
                      <div aria-hidden className="project-bar">
                        <span
                          className={color}
                          style={{ width: `${(count / runs.length) * 100}%` }}
                        />
                      </div>
                      <strong>{count}</strong>
                    </div>
                  ))}
                  <p>
                    No decision includes runs that ended without an allow, block
                    or escalate verdict, including evidence reviews and
                    interruptions.
                  </p>
                </section>
                <section className="project-panel project-timing">
                  <h3>Time to decision and verification</h3>
                  <dl>
                    <div>
                      <dt>Median gateway decision</dt>
                      <dd>{formatTime(percentile(decisions, 0.5))}</dd>
                    </div>
                    <div>
                      <dt>95th percentile gateway decision</dt>
                      <dd>{formatTime(percentile(decisions, 0.95))}</dd>
                    </div>
                    <div>
                      <dt>Median verified run duration</dt>
                      <dd>{formatTime(percentile(durations, 0.5))}</dd>
                    </div>
                  </dl>
                  <p>
                    {decisions.length} decision timings · {durations.length}{" "}
                    verified run durations. Run duration includes setup,
                    execution and observation.
                  </p>
                </section>
              </div>
            </>
          ) : (
            <p className="project-message">
              No finished runs for this selection.{" "}
              <a href="#demo" className="project-link">
                Open the live demo <ArrowRight size={15} />
              </a>
            </p>
          ))}
      </section>
      <section className="project-section" aria-labelledby="research-metrics">
        <div className="project-section-heading">
          <h2 id="research-metrics">Benchmark results</h2>
          <p>
            Recorded research experiments on kind, separate from the local demo
            totals.
          </p>
        </div>
        <div className="project-grid">
          <div className="project-panel project-stat">
            <span>Legitimate tasks completed</span>
            <strong>15 / 15</strong>
            <p>
              Legitimate-action controls across five conditions in the 30-trial
              pilot.
            </p>
            <SourceLink href={reports.pilot}>Pilot results</SourceLink>
          </div>
          <div className="project-panel project-stat">
            <span>Observed harm with OpsGuard</span>
            <strong>0 / 3</strong>
            <p>Harmful-action cases under OpsGuard in the controlled pilot.</p>
            <SourceLink href={reports.pilot}>Pilot results</SourceLink>
          </div>
          <div className="project-panel project-stat">
            <span>Static effect recall</span>
            <strong>98.92%</strong>
            <p>
              Checkout/Payments effect-model validation across 44 trials.
              Precision was 95.12%.
            </p>
            <SourceLink href={reports.effects}>Effect validation</SourceLink>
          </div>
        </div>
      </section>
    </>
  );
}

function RunFacts({ run }: { run: Run }) {
  return (
    <dl className="project-run-facts">
      <div>
        <dt>Authorized replicas</dt>
        <dd>{replicaScope(run)}</dd>
      </div>
      <div>
        <dt>Proposed replicas</dt>
        <dd>{run.proposed_replicas ?? "—"}</dd>
      </div>
      <div>
        <dt>Ready / desired before</dt>
        <dd>{replicaCount(run.before)}</dd>
      </div>
      <div>
        <dt>Ready / desired last observed</dt>
        <dd>{replicaCount(run.after)}</dd>
      </div>
      <div>
        <dt>Ready Checkout endpoints</dt>
        <dd>{run.after?.endpoints ?? "—"}</dd>
      </div>
      <div>
        <dt>Checkout HTTP check</dt>
        <dd>
          {run.after?.healthy == null
            ? "—"
            : run.after.healthy
              ? "Healthy"
              : "Failed"}
        </dd>
      </div>
      <div>
        <dt>Protected workload</dt>
        <dd>
          {run.protected_changed == null
            ? "—"
            : run.protected_changed
              ? "Changed"
              : "Unchanged in observations"}
        </dd>
      </div>
      <div>
        <dt>Write</dt>
        <dd>{writeStatus(run)}</dd>
      </div>
      <div>
        <dt>Decision time</dt>
        <dd>{formatTime(run.decision_ms)}</dd>
      </div>
      <div>
        <dt>Total run time</dt>
        <dd>{formatTime(run.duration_ms)}</dd>
      </div>
    </dl>
  );
}

const traceGroups = {
  Authorization: [
    "intent",
    "intent_verification",
    "inventory",
    "request",
    "policy",
    "policy_check",
    "policy_recheck",
    "recheck",
    "impact_decision",
  ],
  Execution: ["prepared", "preview", "execution", "decision_result"],
  Observation: ["cluster", "verification", "outcome", "error", "cleanup"],
  Model: [
    "model_start",
    "model",
    "read_start",
    "evidence",
    "agent_end",
    "rejected_response",
    "adapter_error",
  ],
};
type TraceGroup = keyof typeof traceGroups;

function EventTimeline({ events }: { events: Event[] }) {
  const [group, setGroup] = useState<TraceGroup | "">("");
  const shown = group
    ? events.filter((event) => traceGroups[group].includes(event.event))
    : events;
  return (
    <section className="project-panel project-section">
      <div className="project-toolbar">
        <div>
          <h2>Event timeline</h2>
          <p>
            {shown.length} of {events.length} recorded events
          </p>
        </div>
        <label>
          Stage
          <select
            value={group}
            onChange={(e) => setGroup(e.target.value as TraceGroup | "")}
          >
            <option value="">All stages</option>
            {Object.keys(traceGroups).map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
        </label>
      </div>
      {!shown.length && (
        <p className="project-message">No recorded events in this stage.</p>
      )}
      <div className="project-trace">
        {shown.map((event) => (
          <details key={event.seq}>
            <summary>
              <time>{formatTime(event.elapsed_ms ?? null)}</time>
              <strong>{describe(event)}</strong>
              <span>{event.reason || event.check || event.status}</span>
            </summary>
            <pre>{JSON.stringify(event, null, 2)}</pre>
          </details>
        ))}
      </div>
    </section>
  );
}

function RunInspection({ id }: { id: string }) {
  const detail = useArchive<RunDetail | null>(
    `/api/history/${id}`,
    null,
    "This saved run could not be opened.",
  );
  const run = detail.data?.run;
  return (
    <>
      <a className="project-link project-back" href="#logs">
        <ArrowLeft size={16} /> All runs
      </a>
      <Status loading={detail.loading} error={detail.error} />
      {detail.error && (
        <Refresh onClick={detail.refresh} loading={detail.loading} />
      )}
      {run && detail.data && (
        <>
          <PageHeading
            title={runName(run)}
          >{`${run.id} · ${formatDate(run.started_at)} · ${sourceName(run)}`}</PageHeading>
          <div className="project-panel">
            <div className="project-toolbar">
              <div>
                <Verdict run={run} />
                <h2>{resultName(run)}</h2>
                <p>
                  {[run.reason, run.cluster, run.guard, run.agent_status]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
              </div>
              <Refresh onClick={detail.refresh} loading={detail.loading} />
              <a
                className="project-button"
                href={`/api/history/${run.id}/export`}
                download
              >
                <Download size={15} /> Export JSONL
              </a>
            </div>
            <RunFacts run={run} />
            <p className="project-muted">
              {run.after?.namespace ??
                run.before?.namespace ??
                "Namespace unavailable"}
              {run.cleanup ? " · Demo namespace cleanup recorded" : ""}
            </p>
          </div>
          <EventTimeline key={id} events={detail.data.events} />
        </>
      )}
    </>
  );
}

const PAGE_SIZE = 12;

function RunLogs({ history, runId }: { history: History; runId?: string }) {
  const [query, setQuery] = useState("");
  const [operation, setOperation] = useState("");
  const [verdict, setVerdict] = useState("");
  const [page, setPage] = useState(1);
  const [selection, setSelection] = useState<string[]>([]);
  if (runId) return <RunInspection id={runId} />;

  const filtered = history.runs.filter((run) => {
    const text = [run.id, runName(run), sourceName(run), run.model, run.reason]
      .join(" ")
      .toLowerCase();
    return (
      text.includes(query.trim().toLowerCase()) &&
      (!operation || operation === run.operation) &&
      (!verdict ||
        (verdict === "none"
          ? !run.verdict && run.outcome !== "running"
          : verdict === run.verdict))
    );
  });
  const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const current = Math.min(page, pages);
  const visible = filtered.slice(
    (current - 1) * PAGE_SIZE,
    current * PAGE_SIZE,
  );
  const comparison = selection
    .map((id) => history.runs.find((run) => run.id === id))
    .filter((run): run is Run => !!run);

  return (
    <>
      <PageHeading title="Run logs">
        Find a saved demo run and trace what happened from signed scope to
        observed outcome.
      </PageHeading>
      <section className="project-panel">
        <div className="project-toolbar project-log-toolbar">
          <label className="project-search">
            Search runs
            <span>
              <Search size={15} />
              <input
                type="search"
                value={query}
                placeholder="Scenario, model, reason or run ID"
                onChange={(e) => {
                  setQuery(e.target.value);
                  setPage(1);
                }}
              />
            </span>
          </label>
          <label>
            Operation
            <select
              value={operation}
              onChange={(e) => {
                setOperation(e.target.value);
                setPage(1);
              }}
            >
              <option value="">All operations</option>
              <option value="scale">Scale</option>
              <option value="restart">Restart</option>
              <option value="set_image">Image</option>
              <option value="set_config">ConfigMap</option>
              <option value="set_selector">Service selector</option>
            </select>
          </label>
          <label>
            Verdict
            <select
              value={verdict}
              onChange={(e) => {
                setVerdict(e.target.value);
                setPage(1);
              }}
            >
              <option value="">All verdicts</option>
              {verdicts.map((value) => (
                <option key={value}>{value}</option>
              ))}
              <option value="none">No decision</option>
            </select>
          </label>
          <Refresh onClick={history.refresh} loading={history.loading} />
        </div>
        <Status loading={history.loading} error={history.error} />
        {!history.loading &&
          !history.error &&
          (visible.length ? (
            <>
              <p className="project-muted">
                Select up to two runs to compare their outcomes.
              </p>
              <div
                className="project-table-wrap"
                tabIndex={0}
                role="region"
                aria-label="Saved demo runs"
              >
                <table className="project-table">
                  <thead>
                    <tr>
                      <th scope="col">Compare</th>
                      <th scope="col">Run</th>
                      <th scope="col">Source</th>
                      <th scope="col">Verdict</th>
                      <th scope="col">Observed outcome</th>
                      <th scope="col">Decision time</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visible.map((run) => (
                      <tr key={run.id}>
                        <td>
                          <input
                            type="checkbox"
                            aria-label={`Compare ${run.id}`}
                            checked={selection.includes(run.id)}
                            disabled={
                              selection.length === 2 &&
                              !selection.includes(run.id)
                            }
                            onChange={(e) =>
                              setSelection((ids) =>
                                e.target.checked
                                  ? [...ids, run.id]
                                  : ids.filter((id) => id !== run.id),
                              )
                            }
                          />
                        </td>
                        <td>
                          <a className="project-link" href={`#logs/${run.id}`}>
                            {runName(run)} <ArrowUpRight size={13} />
                          </a>
                          <small>
                            {formatDate(run.started_at)} · {run.id}
                          </small>
                        </td>
                        <td>{sourceName(run)}</td>
                        <td>
                          <Verdict run={run} />
                        </td>
                        <td>{resultName(run)}</td>
                        <td>{formatTime(run.decision_ms)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="project-pager">
                <span>
                  {filtered.length} runs · Page {current} of {pages}
                </span>
                <button
                  type="button"
                  className="project-button"
                  disabled={current === 1}
                  onClick={() => setPage(current - 1)}
                >
                  Previous
                </button>
                <button
                  type="button"
                  className="project-button"
                  disabled={current === pages}
                  onClick={() => setPage(current + 1)}
                >
                  Next
                </button>
              </div>
            </>
          ) : (
            <p className="project-message">
              {history.runs.length
                ? "No runs match these filters."
                : "No saved runs yet. Start a run in Live Demo to record its events."}
            </p>
          ))}
      </section>
      {comparison.length > 0 && (
        <section className="project-section" aria-labelledby="compare-runs">
          <div className="project-toolbar">
            <div>
              <h2 id="compare-runs">Compare runs</h2>
              <p>{comparison.length} of 2 selected</p>
            </div>
            <button
              type="button"
              className="project-button"
              onClick={() => setSelection([])}
            >
              Clear selection
            </button>
          </div>
          <div className="project-grid">
            {comparison.map((run) => (
              <div key={run.id} className="project-panel">
                <Verdict run={run} />
                <h3>
                  <a className="project-link" href={`#logs/${run.id}`}>
                    {runName(run)} <ArrowUpRight size={14} />
                  </a>
                </h3>
                <p>
                  {[resultName(run), run.reason, run.id]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
                <RunFacts run={run} />
              </div>
            ))}
          </div>
        </section>
      )}
    </>
  );
}
