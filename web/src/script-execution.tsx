import { useEffect, useState, type FormEvent } from "react";
import type { OperatorSession } from "./auth";
import { executionStatuses, type RequestState } from "./execution-queue";
import { api, outcomes, type ScriptProgram, type ScriptRuntime } from "./model";
import { SnapshotPicker } from "./snapshot-picker";
import { snapshotLabel, type SnapshotRef } from "./snapshot-queries";

const runtimes = { python: "Python", pyspark: "PySpark" };

export function ScriptProgramControls({ featureId, scriptId, program, session, onApproved, onQueued }: {
  featureId: string;
  scriptId: string;
  program: ScriptProgram;
  session: OperatorSession;
  onApproved: () => Promise<void>;
  onQueued: () => void;
}) {
  const [choosing, setChoosing] = useState(false);
  const [snapshot, setSnapshot] = useState<SnapshotRef | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const canApprove = session.roles.includes("approver") && session.username !== program.submitted_by;
  const canQueue = session.roles.includes("validator") && Boolean(program.approved_at);

  async function approve() {
    setSaving(true);
    setError("");
    try {
      await api("/scripts/" + scriptId + "/approve", "POST");
      await onApproved();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function queue(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!snapshot) return;
    setSaving(true);
    setError("");
    try {
      await api("/features/" + featureId + "/scripts/" + scriptId + "/executions", "POST", { snapshot });
      onQueued();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return <div className="mapping-form">
    <p>{runtimes[program.runtime]} · {program.path} · <code title={program.commit_sha}>{program.commit_sha.slice(0, 12)}</code></p>
    <p className="muted">{program.approved_at
      ? "Approved by " + program.approved_by + " · " + new Date(program.approved_at).toLocaleString()
      : "Awaiting independent approval · Submitted by " + program.submitted_by}</p>
    <details className="manifest-detail">
      <summary>Execution manifest</summary>
      <dl className="manifest-files">
        <dt>Git commit</dt><dd className="code">{program.commit_sha}</dd>
        <dt>Source SHA-256</dt><dd className="code">{program.source_sha256}</dd>
        <dt>Runtime image</dt><dd className="code">{program.image_id}</dd>
        <dt>Harness SHA-256</dt><dd className="code">{program.harness_sha256}</dd>
      </dl>
    </details>
    {error && <p className="error" role="alert">{error}</p>}
    <div>
      {!program.approved_at && canApprove && <button className="button primary" disabled={saving}
        onClick={() => void approve()}>Approve Script</button>}
      {canQueue && <button className="button secondary" disabled={saving} onClick={() => {
        setSnapshot(null);
        setChoosing(!choosing);
      }}>{choosing ? "Close Snapshot Selection" : "Choose Snapshot"}</button>}
    </div>
    {canQueue && choosing && <form className="mapping-form" onSubmit={(event) => void queue(event)}>
      <SnapshotPicker featureId={featureId} value={snapshot} onChange={setSnapshot} disabled={saving} />
      <div><button className="button primary" disabled={!snapshot || saving}>Queue Script Run</button></div>
    </form>}
  </div>;
}

type Execution = {
  id: string;
  script_id: string;
  script_title: string;
  runtime: ScriptRuntime;
  commit_sha: string;
  path: string;
  source_sha256: string;
  image_id: string;
  snapshot: SnapshotRef;
  snapshot_sha256: string;
  requested_by: string;
  state: RequestState;
  outcome: keyof typeof outcomes | null;
  detail: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
};
type ExecutionPage = { items: Execution[]; next_offset: number | null };
const outcomeStyles = { passed: "complete", failed: "failed", blocked: "blocked" };

export function ScriptExecutionHistory({ featureId, validator, openScript }: {
  featureId: string;
  validator: boolean;
  openScript: (id: string) => void;
}) {
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<ExecutionPage>({ items: [], next_offset: null });
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [loading, setLoading] = useState(true);
  const [cancelling, setCancelling] = useState(false);
  const refresh = () => setRevision((value) => value + 1);

  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    async function poll() {
      try {
        const result = await api<ExecutionPage>("/features/" + featureId + "/script-executions?offset=" + offset);
        if (!active) return;
        setPage(result);
        setError("");
        if (result.items.some((item) => item.state === "queued" || item.state === "running")) {
          timer = window.setTimeout(() => void poll(), 4000);
        }
      } catch (failure) {
        if (active) setError((failure as Error).message);
      } finally {
        if (active) setLoading(false);
      }
    }
    void poll();
    return () => { active = false; window.clearTimeout(timer); };
  }, [featureId, offset, revision]);

  async function cancel(id: string) {
    setCancelling(true);
    setActionError("");
    try {
      await api("/script-executions/" + id + "/cancel", "POST");
    } catch (failure) {
      setActionError((failure as Error).message);
    } finally {
      refresh();
      setCancelling(false);
    }
  }

  return <section className="mapping-form" aria-labelledby="automated-runs-title">
    <div className="section-heading">
      <h3 id="automated-runs-title">Automated script runs</h3>
      <button className="button secondary" disabled={loading || cancelling} onClick={refresh}>Refresh Script Runs</button>
    </div>
    {(actionError || error) && <p className="error" role="alert">{actionError || error}</p>}
    {loading && <p className="muted" role="status">Loading script runs…</p>}
    {!loading && !page.items.length && <p className="muted">No automated script runs yet.</p>}
    {page.items.map((item) => {
      const [label, style] = item.outcome
        ? [outcomes[item.outcome], outcomeStyles[item.outcome]]
        : executionStatuses[item.state];
      return <article key={item.id} className="subtask execution-request">
        <div className="item-heading">
          <div>
            <button className="link-button" onClick={() => openScript(item.script_id)}>{item.script_title}</button>
            <p>{item.detail}</p>
            <p className="muted">{item.requested_by} · {new Date(item.created_at).toLocaleString()} · {snapshotLabel(item.snapshot)}</p>
          </div>
          <span role="status" className={"status status-" + style}>{label}</span>
        </div>
        <details className="manifest-detail">
          <summary>Run evidence</summary>
          <dl className="manifest-files">
            <dt>Source file</dt><dd>{runtimes[item.runtime]} · {item.path}</dd>
            <dt>Git commit</dt><dd className="code">{item.commit_sha}</dd>
            <dt>Source SHA-256</dt><dd className="code">{item.source_sha256}</dd>
            <dt>Snapshot SHA-256</dt><dd className="code">{item.snapshot_sha256}</dd>
            <dt>Runtime image</dt><dd className="code">{item.image_id}</dd>
            {item.started_at && <><dt>Started</dt><dd>{new Date(item.started_at).toLocaleString()}</dd></>}
            {item.finished_at && <><dt>Finished</dt><dd>{new Date(item.finished_at).toLocaleString()}</dd></>}
          </dl>
        </details>
        {validator && item.state === "queued" && <div>
          <button className="button secondary" disabled={cancelling} onClick={() => void cancel(item.id)}>Cancel Request</button>
        </div>}
      </article>;
    })}
    {(offset > 0 || page.next_offset !== null) && <div className="mapping-actions">
      <button className="button secondary" disabled={loading || offset === 0} onClick={() => {
        setLoading(true);
        setOffset(Math.max(0, offset - 50));
      }}>Newer Runs</button>
      <button className="button secondary" disabled={loading || page.next_offset === null} onClick={() => {
        if (page.next_offset === null) return;
        setLoading(true);
        setOffset(page.next_offset);
      }}>Older Runs</button>
    </div>}
  </section>;
}
