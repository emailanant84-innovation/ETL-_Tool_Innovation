import { useEffect, useState, type FormEvent } from "react";
import { api, outcomes, type Requirement } from "./model";
import { SnapshotPicker } from "./snapshot-picker";
import { snapshotLabel, type SnapshotRef, type Workspace } from "./snapshot-queries";

type Check = {
  id: string;
  name: string;
  query_revision: number;
  sql: string;
  expected_count: number;
  requirement_ids: string[];
};
type Evidence = {
  id: string;
  check_id: string;
  snapshot: SnapshotRef;
  snapshot_sha256: string;
  executed_by: string;
  created_at: string;
  outcome: keyof typeof outcomes;
  observed_count: number | null;
  detail: string;
};

const outcomeClass = { passed: "complete", failed: "failed", blocked: "blocked" };

export function SqlValidation({ featureId, requirements, validator, openRequirement, onEvidenceChanged }: {
  featureId: string;
  requirements: Requirement[];
  validator: boolean;
  openRequirement: (id: string) => void;
  onEvidenceChanged: () => Promise<void>;
}) {
  const [checks, setChecks] = useState<Check[]>([]);
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [queries, setQueries] = useState<Workspace["saved"]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [snapshot, setSnapshot] = useState<SnapshotRef | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const feature = "/features/" + featureId;
  const endpoint = feature + "/sql-checks";
  const active = checks.find((check) => check.id === selectedId);

  useEffect(() => {
    let live = true;
    setLoading(true);
    Promise.all([
      api<{ checks: Check[]; evidence: Evidence[] }>(endpoint),
      validator ? api<Workspace>(feature + "/queries") : null,
    ]).then(([data, workspace]) => {
      if (!live) return;
      setChecks(data.checks);
      setEvidence(data.evidence);
      setQueries(workspace?.saved ?? []);
    }).catch((failure: Error) => { if (live) setError(failure.message); })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [endpoint, feature, revision, validator]);

  async function addCheck(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const query = queries.find((item) => item.id === fields.get("query"));
    if (!query) return;
    setError("");
    setBusy(true);
    try {
      const check = await api<Check>(endpoint, "POST", {
        name: fields.get("name"),
        query_id: query.id,
        query_revision: query.revision,
        expected_count: Number(fields.get("expected_count")),
        requirement_ids: fields.getAll("requirement"),
      });
      setChecks((previous) => [check, ...previous]);
      setSelectedId(check.id);
      setSnapshot(null);
      setAdding(false);
      await onEvidenceChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function runCheck() {
    if (!active || !snapshot) return;
    setError("");
    setBusy(true);
    try {
      const result = await api<Evidence>(endpoint + "/" + active.id + "/runs", "POST", { snapshot });
      setEvidence((previous) => [result, ...previous].slice(0, 50));
      await onEvidenceChanged();
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="sql-validation mapping-form" aria-labelledby="sql-validation-heading">
      <div className="section-heading">
        <h4 id="sql-validation-heading">SQL validation</h4>
        {validator && <div className="mapping-actions">
          <button className="button secondary" disabled={busy || loading} onClick={() => {
            setSnapshot(null);
            setRevision((value) => value + 1);
          }}>
            Refresh SQL Checks
          </button>
          <button className="button secondary" disabled={busy || loading || !queries.length || !requirements.length}
            onClick={() => setAdding((value) => !value)}>{adding ? "Close Form" : "New SQL Check"}</button>
        </div>}
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {loading && <p className="muted" role="status">Loading SQL checks…</p>}
      {validator && !loading && !queries.length && <p className="muted">Save a query in Queries to create a check.</p>}
      {validator && adding && (
        <form className="mapping-form" onSubmit={(event) => void addCheck(event)}>
          <div className="form-grid">
            <label>Check name<input name="name" maxLength={100} required disabled={busy} /></label>
            <label>Saved query revision
              <select name="query" required disabled={busy} defaultValue="">
                <option value="">Select a saved query</option>
                {queries.map((query) => <option key={query.id} value={query.id}>{query.name} · revision {query.revision}</option>)}
              </select>
            </label>
            <label>Expected count
              <input name="expected_count" type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} defaultValue={0} required disabled={busy} />
            </label>
          </div>
          <p className="muted">The query must return one row with one nonnegative integer.</p>
          <fieldset className="mapping-field" disabled={busy}>
            <legend>Technical requirements</legend>
            {requirements.map((requirement) => <label className="check-option" key={requirement.id}>
              <input type="checkbox" name="requirement" value={requirement.id} />
              <span>{requirement.title}</span>
            </label>)}
          </fieldset>
          <div><button className="button primary" disabled={busy}>Pin SQL Check</button></div>
        </form>
      )}

      {!loading && !checks.length && <p className="muted">No SQL checks yet.</p>}
      {checks.length > 0 && (
        <label>SQL check
          <select value={selectedId} disabled={busy} onChange={(event) => {
            setSelectedId(event.target.value);
            setSnapshot(null);
          }}>
            <option value="">Select a check</option>
            {checks.map((check) => <option key={check.id} value={check.id}>{check.name} · revision {check.query_revision}</option>)}
          </select>
        </label>
      )}
      {active && (
        <>
          <div className="links">
            {requirements.filter((requirement) => active.requirement_ids.includes(requirement.id)).map((requirement) => (
              <button className="link-button" key={requirement.id} onClick={() => openRequirement(requirement.id)}>{requirement.title}</button>
            ))}
          </div>
          <details className="manifest-detail">
            <summary>Pinned SQL · expected count {active.expected_count.toLocaleString()}</summary>
            <pre className="code">{active.sql}</pre>
          </details>
          {validator && (
            <>
              <SnapshotPicker key={revision} featureId={featureId} value={snapshot} onChange={setSnapshot} disabled={busy} />
              <div>
                <button className="button primary" disabled={!snapshot || busy}
                  onClick={() => void runCheck()}>Run SQL Check</button>
              </div>
            </>
          )}
          <h5>Validation evidence</h5>
          {!evidence.some((run) => run.check_id === active.id) && <p className="muted">No evidence recorded for this check.</p>}
          {evidence.filter((run) => run.check_id === active.id).map((run) => (
            <details className="subtask manifest-detail" key={run.id}>
              <summary>
                <span className={"status status-" + outcomeClass[run.outcome]}>{outcomes[run.outcome]}</span>
                {" · " + snapshotLabel(run.snapshot) + " · " + new Date(run.created_at).toLocaleString()}
              </summary>
              <p className="description">{run.detail}</p>
              <dl className="manifest-files">
                <dt>Executed by</dt><dd>{run.executed_by}</dd>
                <dt>Snapshot SHA-256</dt><dd className="code">{run.snapshot_sha256}</dd>
              </dl>
            </details>
          ))}
        </>
      )}
    </section>
  );
}
