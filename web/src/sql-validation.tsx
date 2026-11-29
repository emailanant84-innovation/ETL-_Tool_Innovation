import { useEffect, useState, type FormEvent } from "react";
import { api, outcomes, type Requirement } from "./model";
import { snapshotLabel, type Kind, type SnapshotPage, type SnapshotRef, type Workspace } from "./snapshot-queries";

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
const emptyCatalog: SnapshotPage = { items: [], next_offset: null };

export function SqlValidation({ featureId, requirements, validator, openRequirement }: {
  featureId: string;
  requirements: Requirement[];
  validator: boolean;
  openRequirement: (id: string) => void;
}) {
  const [checks, setChecks] = useState<Check[]>([]);
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [queries, setQueries] = useState<Workspace["saved"]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [kind, setKind] = useState<Kind>("landed");
  const [catalog, setCatalog] = useState<SnapshotPage>(emptyCatalog);
  const [snapshotId, setSnapshotId] = useState("");
  const [loading, setLoading] = useState(true);
  const [paging, setPaging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState("");
  const [snapshotError, setSnapshotError] = useState("");
  const [revision, setRevision] = useState(0);
  const feature = "/features/" + featureId;
  const endpoint = feature + "/sql-checks";
  const active = checks.find((check) => check.id === selectedId);
  const source = catalog.items.find((item) => String(item.snapshot.id) === snapshotId);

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

  useEffect(() => {
    if (!validator || !selectedId) return;
    let live = true;
    setPaging(true);
    setCatalog(emptyCatalog);
    setSnapshotId("");
    setSnapshotError("");
    api<SnapshotPage>(feature + "/query-snapshots?kind=" + kind)
      .then((page) => { if (live) setCatalog(page); })
      .catch((failure: Error) => { if (live) setSnapshotError(failure.message); })
      .finally(() => { if (live) setPaging(false); });
    return () => { live = false; };
  }, [feature, kind, revision, selectedId, validator]);

  async function loadOlder() {
    setPaging(true);
    setSnapshotError("");
    try {
      const page = await api<SnapshotPage>(feature + "/query-snapshots?kind=" + kind + "&offset=" + catalog.next_offset);
      const items = new Map(catalog.items.map((item) => [item.snapshot.id, item]));
      page.items.forEach((item) => items.set(item.snapshot.id, item));
      setCatalog({ items: [...items.values()], next_offset: page.next_offset });
    } catch (failure) {
      setSnapshotError((failure as Error).message);
    } finally {
      setPaging(false);
    }
  }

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
      setAdding(false);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function runCheck() {
    if (!active || !source) return;
    setError("");
    setBusy(true);
    try {
      const result = await api<Evidence>(endpoint + "/" + active.id + "/runs", "POST", { snapshot: source.snapshot });
      setEvidence((previous) => [result, ...previous].slice(0, 50));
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
          <button className="button secondary" disabled={busy || paging || loading} onClick={() => setRevision((value) => value + 1)}>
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
          <select value={selectedId} disabled={busy || paging} onChange={(event) => setSelectedId(event.target.value)}>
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
              <div className="form-grid">
                <label>Validation dataset type
                  <select value={kind} disabled={busy || paging} onChange={(event) => {
                    setSnapshotId("");
                    setKind(event.target.value as Kind);
                  }}>
                    <option value="landed">Landed batch</option>
                    <option value="curated">Curated output</option>
                  </select>
                </label>
                <label>Validation snapshot
                  <select value={snapshotId} disabled={busy || paging} onChange={(event) => setSnapshotId(event.target.value)}>
                    <option value="">Select a snapshot</option>
                    {catalog.items.map((item) => (
                      <option key={item.snapshot.id} value={item.snapshot.id}>
                        {item.title} · {item.sha256.slice(0, 8)}{item.deployment_id && " · Production #" + item.deployment_id}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              {snapshotError && <p className="error" role="alert">{snapshotError}</p>}
              {paging && <p className="muted" role="status">Loading validation snapshots…</p>}
              <div className="mapping-actions">
                {catalog.next_offset !== null && <button className="button secondary" disabled={paging || busy}
                  onClick={() => void loadOlder()}>Load Older Snapshots</button>}
                <button className="button primary" disabled={!source || busy || paging}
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
