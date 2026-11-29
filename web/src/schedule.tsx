import { Pause, Play, RefreshCw } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { api } from "./model";
import { StopRunButton } from "./stop-run";

type Feature = { id: string; title: string };
type Batch = { id: string; filename: string; sha256: string };
type Release = { id: string; version: string };
type Options = { batches: Batch[]; eligible_releases: Release[] };
type ProductionContext = { batches: Batch[]; deployment: { id: number; version: string } | null };
type Schedule = {
  id: string;
  release_id: string | null;
  source_batch_id: string | null;
  interval_minutes: number;
  priority: number;
  freshness_minutes: number;
  upstream_feature_ids: string[];
  enabled: boolean;
  next_due_at: string | null;
};
type Dispatch = {
  id: string;
  automatic: boolean;
  due_at: string;
  deployment_id: number | null;
  status: "queued" | "running" | "stopping" | "stopped" | "succeeded" | "failed" | "cancelled" | "interrupted";
  detail: string;
  pipeline_run_id: number | null;
  upstream_runs: { feature_id: string; run_id: number }[];
  can_stop: boolean;
};
type Overview = { schedule: Schedule | null; dispatches: Dispatch[] };

const dispatchLabels = {
  queued: "Queued", running: "Running", stopping: "Stopping", stopped: "Stopped", succeeded: "Succeeded",
  failed: "Failed", cancelled: "Cancelled", interrupted: "Interrupted",
};
const statusClasses = {
  queued: "todo", running: "in_progress", stopping: "in_progress", stopped: "blocked", succeeded: "complete",
  failed: "failed", cancelled: "blocked", interrupted: "blocked",
};

function ScheduleForm({ schedule, features, options, production, busy, save, close }: {
  schedule: Schedule | null;
  features: Feature[];
  options: Options;
  production?: ProductionContext;
  busy: boolean;
  save: (data: object) => void;
  close: () => void;
}) {
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    save({
      release_id: data.get("release_id"),
      source_batch_id: data.get("source_batch_id") || null,
      interval_minutes: Number(data.get("interval_minutes")),
      priority: Number(data.get("priority")),
      freshness_minutes: Number(data.get("freshness_minutes") ?? schedule?.freshness_minutes ?? 60),
      upstream_feature_ids: data.getAll("upstream_feature_ids"),
      enabled: data.has("enabled"),
    });
  }

  return (
    <form className="panel mapping-form" onSubmit={submit}>
      <div className="form-grid">
        {production ? (
          <div><p>Release selection</p><p className="muted">Uses the active production deployment.</p></div>
        ) : <label>Verified release
          <select name="release_id" required defaultValue={schedule?.release_id ?? ""}>
            <option value="">Select a verified release</option>
            {options.eligible_releases.map((item) => <option key={item.id} value={item.id}>{item.version}</option>)}
          </select>
        </label>}
        <label>Source batch
          <select name="source_batch_id" defaultValue={schedule?.source_batch_id ?? ""}>
            <option value="">Latest landed batch</option>
            {options.batches.map((item) => <option key={item.id} value={item.id}>{item.filename} · {item.sha256.slice(0, 8)}</option>)}
          </select>
        </label>
        <label>Interval in minutes<input name="interval_minutes" type="number" min={1} max={10080} required defaultValue={schedule?.interval_minutes ?? 60} /></label>
        <label>Priority<input name="priority" type="number" min={0} max={100} required defaultValue={schedule?.priority ?? 50} /></label>
      </div>
      <p className="muted">Ready requests with higher priority run first.</p>
      {features.length > 0 && (
        <fieldset className="mapping-field">
          <legend>Upstream features</legend>
          {features.map((item) => (
            <label className="check-option" key={item.id}>
              <input type="checkbox" name="upstream_feature_ids" value={item.id} defaultChecked={schedule?.upstream_feature_ids.includes(item.id)} />
              <span>{item.title}</span>
            </label>
          ))}
          <label>Maximum publication age in minutes
            <input name="freshness_minutes" type="number" min={1} max={10080} required defaultValue={schedule?.freshness_minutes ?? 60} />
          </label>
        </fieldset>
      )}
      <label className="check-option">
        <input name="enabled" type="checkbox" defaultChecked={schedule?.enabled ?? true} />
        <span>Enable interval schedule</span>
      </label>
      <div className="mapping-actions">
        {schedule && <button type="button" className="button secondary" disabled={busy} onClick={close}>Cancel Edit</button>}
        <button className="button primary" disabled={busy}>Save Schedule</button>
      </div>
    </form>
  );
}

export function ScheduleWorkbench({ featureId, editable, production }: {
  featureId: string; editable: boolean; production?: ProductionContext;
}) {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [developmentOptions, setDevelopmentOptions] = useState<Options>({ batches: [], eligible_releases: [] });
  const [features, setFeatures] = useState<Feature[]>([]);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const feature = "/features/" + featureId;
  const productionOnly = Boolean(production);
  const profile = productionOnly ? "?profile=production" : "";
  const options = production ? { batches: production.batches, eligible_releases: [] } : developmentOptions;
  const canConfigure = production ? Boolean(production.deployment) : options.eligible_releases.length > 0;
  useEffect(() => {
    let active = true;
    setLoading(true);
    Promise.all([
      api<Overview>(feature + "/schedule" + profile),
      productionOnly ? Promise.resolve(null) : api<Options>(feature + "/pipeline"),
      api<Feature[]>("/features"),
    ]).then(([data, choices, allFeatures]) => {
      if (!active) return;
      setOverview(data);
      if (choices) setDevelopmentOptions(choices);
      setFeatures(allFeatures.filter((item) => item.id !== featureId));
    }).catch((failure: Error) => {
      if (active) setError(failure.message);
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [feature, featureId, profile, productionOnly, refresh]);

  async function action(endpoint: string, method: string, payload?: object) {
    setBusy(true);
    setError("");
    try {
      await api(endpoint + profile, method, payload);
      setEditing(false);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setRefresh((value) => value + 1);
      setBusy(false);
    }
  }

  const schedule = overview?.schedule ?? null;
  const dispatches = overview?.dispatches ?? [];
  const active = dispatches.some((row) => ["queued", "running", "stopping"].includes(row.status));
  useEffect(() => {
    if (!active || loading || editing || busy) return;
    const timer = window.setTimeout(() => setRefresh((value) => value + 1), 3000);
    return () => window.clearTimeout(timer);
  }, [active, loading, editing, busy]);

  return (
    <section aria-labelledby="schedule-heading">
      <div className="section-heading">
        <h2 id="schedule-heading">{productionOnly ? "Production schedule" : "Pipeline schedule"}</h2>
        <button className="icon-button" aria-label="Refresh schedule" disabled={loading || busy}
          onClick={() => { setError(""); setRefresh((value) => value + 1); }}>
          <RefreshCw size={15} />
        </button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {loading && <p className="muted" role="status">Loading schedule…</p>}
      {overview && (
        <>
          {schedule && !editing && (
            <section className="panel" aria-labelledby="schedule-status">
              <div className="item-heading">
                <h3 id="schedule-status">Schedule settings</h3>
                <span className={"status " + (schedule.enabled ? "status-complete" : "status-todo")}>
                  {schedule.enabled ? "Enabled" : "Paused"}
                </span>
              </div>
              <dl className="manifest-files">
                {production ? (
                  <><dt>Active deployment</dt><dd>{production.deployment ? "#" + production.deployment.id + " · " + production.deployment.version : "Waiting for deployment"}</dd></>
                ) : (
                  <><dt>Verified release</dt><dd>{options.eligible_releases.find((item) => item.id === schedule.release_id)?.version ?? schedule.release_id}</dd></>
                )}
                <dt>Source batch</dt><dd>{schedule.source_batch_id ? options.batches.find((item) => item.id === schedule.source_batch_id)?.filename ?? schedule.source_batch_id : "Latest landed batch"}</dd>
                <dt>Interval</dt><dd>{schedule.interval_minutes} min</dd>
                <dt>Priority</dt><dd>{schedule.priority}</dd>
                {schedule.next_due_at && <><dt>Next slot</dt><dd>{new Date(schedule.next_due_at).toLocaleString()}</dd></>}
                {schedule.upstream_feature_ids.length > 0 && (
                  <><dt>Upstream features</dt><dd>{schedule.upstream_feature_ids.map((id) => features.find((item) => item.id === id)?.title ?? id).join(", ")}
                    {" · within " + schedule.freshness_minutes + " min"}</dd></>
                )}
              </dl>
              {editable && <div className="mapping-actions">
                <button className="button primary" disabled={busy || loading || active || (productionOnly && !canConfigure)}
                  onClick={() => void action(feature + "/schedule/queue", "POST")}>
                  <Play size={15} /> Run Now
                </button>
                <button className="button secondary" disabled={busy || loading || (productionOnly && !schedule.enabled && !canConfigure)}
                  onClick={() => void action(feature + "/schedule/state", "PATCH", { enabled: !schedule.enabled })}>
                  {schedule.enabled ? <><Pause size={15} /> Pause Schedule</> : <><Play size={15} /> Resume Schedule</>}
                </button>
                <button className="button secondary" disabled={busy || loading} onClick={() => setEditing(true)}>Edit Schedule</button>
              </div>}
            </section>
          )}
          {editable && (!schedule || editing) && (canConfigure ? (
            <ScheduleForm schedule={schedule} features={features} options={options} production={production} busy={busy || loading}
              save={(payload) => void action(feature + "/schedule", "PUT", payload)}
              close={() => { setError(""); setEditing(false); }} />
          ) : <p className="empty-panel">{productionOnly ? "Activate a production deployment to configure a schedule." : "Verify a release in Releases to configure a schedule."}</p>)}
          {!editable && !schedule && <p className="empty-panel">No schedule configured.</p>}

          {schedule && (
            <>
              <div className="section-heading"><h3>Execution queue</h3></div>
              {dispatches.length === 0 && <p className="empty-panel">No execution requests yet.</p>}
              {dispatches.map((row) => (
                <article className="panel" key={row.id}>
                  <div className="item-heading">
                    <div>
                      <h3>{row.automatic ? "Scheduled request" : "Manual request"}{row.pipeline_run_id && " · run #" + row.pipeline_run_id}</h3>
                      <p className="muted">{new Date(row.due_at).toLocaleString()}</p>
                      {row.deployment_id !== null && <p className="muted">Deployment #{row.deployment_id}</p>}
                    </div>
                    <span className={"status status-" + statusClasses[row.status]}>{dispatchLabels[row.status]}</span>
                  </div>
                  <p className="description">{row.detail}</p>
                  {row.upstream_runs.length > 0 && <ul className="schedule-upstreams">
                    {row.upstream_runs.map((input) => (
                      <li key={input.feature_id}>{features.find((item) => item.id === input.feature_id)?.title ?? input.feature_id} · run #{input.run_id}</li>
                    ))}
                  </ul>}
                  {editable && row.status === "queued" && <button className="button secondary task-action" disabled={busy || loading}
                    onClick={() => void action("/schedule-dispatches/" + row.id + "/cancel", "POST")}>Cancel Request</button>}
                  {editable && row.can_stop && row.pipeline_run_id !== null && (
                    <StopRunButton featureId={featureId} runId={row.pipeline_run_id}
                      onChanged={() => setRefresh((value) => value + 1)} />
                  )}
                </article>
              ))}
            </>
          )}
        </>
      )}
    </section>
  );
}
