import { Database, Play, RefreshCw, Save } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { RowsTable } from "./data-preview";
import { api } from "./model";

export type Kind = "landed" | "curated";
export type SnapshotRef = { kind: "landed"; id: string } | { kind: "curated"; id: number };
type Snapshot = {
  snapshot: SnapshotRef;
  title: string;
  row_count: number;
  sha256: string;
  deployment_id: number | null;
};
export type SnapshotPage = { items: Snapshot[]; next_offset: number | null };
type Schema = Snapshot & { columns: { source: string; sql_name: string }[] };
type Saved = { id: string; name: string; sql: string; revision: number; updated_by: string; updated_at: string };
type Audit = {
  id: string;
  snapshot: SnapshotRef;
  snapshot_sha256: string;
  sql: string;
  executed_by: string;
  created_at: string;
  returned_rows: number;
  truncated: boolean;
};
export type Workspace = { saved: Saved[]; history: Audit[] };
type Result = { audit: Audit; columns: string[]; rows: unknown[][] };

const DEFAULT_SQL = "SELECT *\nFROM snapshot\nLIMIT 50";
const emptyPage: SnapshotPage = { items: [], next_offset: null };
const emptyWorkspace: Workspace = { saved: [], history: [] };

export function snapshotLabel(ref: SnapshotRef) {
  return ref.kind === "curated" ? "Run #" + ref.id : "Landed batch " + ref.id.slice(0, 8);
}

export function SnapshotQueries({ featureId, author }: { featureId: string; author: boolean }) {
  const endpoint = "/features/" + featureId;
  const [kind, setKind] = useState<Kind>("landed");
  const [snapshotId, setSnapshotId] = useState("");
  const [page, setPage] = useState<SnapshotPage>(emptyPage);
  const [schema, setSchema] = useState<Schema | null>(null);
  const [workspace, setWorkspace] = useState<Workspace>(emptyWorkspace);
  const [editing, setEditing] = useState<{ id: string; revision: number } | null>(null);
  const [name, setName] = useState("");
  const [sql, setSql] = useState(DEFAULT_SQL);
  const [result, setResult] = useState<Result | null>(null);
  const [revision, setRevision] = useState(0);
  const [paging, setPaging] = useState(true);
  const [busy, setBusy] = useState<"run" | "save" | null>(null);
  const [catalogError, setCatalogError] = useState("");
  const [sourceError, setSourceError] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const snapshotPath = endpoint + "/query-snapshots";
  const latestSaved = editing && workspace.saved.find((item) => item.id === editing.id);
  const activeSchema = schema?.snapshot.kind === kind && String(schema.snapshot.id) === snapshotId ? schema : null;

  useEffect(() => {
    let active = true;
    api<Workspace>(endpoint + "/queries")
      .then((data) => { if (active) setWorkspace(data); })
      .catch((failure: Error) => { if (active) setError(failure.message); });
    return () => { active = false; };
  }, [endpoint, revision]);

  useEffect(() => {
    let active = true;
    setPaging(true);
    setCatalogError("");
    setPage(emptyPage);
    api<SnapshotPage>(snapshotPath + "?kind=" + kind)
      .then((data) => {
        if (!active) return;
        setPage(data);
        setSnapshotId((current) => current || String(data.items[0]?.snapshot.id ?? ""));
      })
      .catch((failure: Error) => { if (active) setCatalogError(failure.message); })
      .finally(() => { if (active) setPaging(false); });
    return () => { active = false; };
  }, [snapshotPath, kind, revision]);

  useEffect(() => {
    if (!snapshotId) return;
    let active = true;
    setSourceError("");
    api<Schema>(snapshotPath + "/" + kind + "/" + snapshotId)
      .then((data) => { if (active) setSchema(data); })
      .catch((failure: Error) => { if (active) setSourceError(failure.message); });
    return () => { active = false; };
  }, [snapshotPath, kind, snapshotId, revision]);

  async function loadOlder() {
    setPaging(true);
    setCatalogError("");
    try {
      const data = await api<SnapshotPage>(snapshotPath + "?kind=" + kind + "&offset=" + page.next_offset);
      const items = new Map(page.items.map((item) => [item.snapshot.id, item]));
      data.items.forEach((item) => items.set(item.snapshot.id, item));
      setPage({ items: [...items.values()], next_offset: data.next_offset });
    } catch (failure) {
      setCatalogError((failure as Error).message);
    } finally {
      setPaging(false);
    }
  }

  function chooseSaved(id: string) {
    const query = workspace.saved.find((item) => item.id === id);
    setEditing(query ? { id: query.id, revision: query.revision } : null);
    setName(query?.name ?? "");
    if (query) setSql(query.sql);
    setNotice("");
    setError("");
  }

  function reuse(audit: Audit) {
    setKind(audit.snapshot.kind);
    setSnapshotId(String(audit.snapshot.id));
    setEditing(null);
    setName("");
    setSql(audit.sql);
    setNotice("");
    setError("");
  }

  async function run() {
    if (!activeSchema || !sql.trim()) return;
    setBusy("run");
    setError("");
    setResult(null);
    setNotice("");
    try {
      const data = await api<Result>(endpoint + "/query-runs", "POST", {
        sql,
        snapshot: activeSchema.snapshot,
      });
      setResult(data);
      setWorkspace((previous) => ({ ...previous, history: [data.audit, ...previous.history].slice(0, 50) }));
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(null);
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy("save");
    setError("");
    setNotice("");
    try {
      const path = endpoint + "/queries" + (editing ? "/" + editing.id : "");
      const data = await api<Saved>(path, editing ? "PUT" : "POST", {
        name, sql, ...(editing ? { revision: editing.revision } : {}),
      });
      setEditing({ id: data.id, revision: data.revision });
      setName(data.name);
      setSql(data.sql);
      setWorkspace((previous) => ({
        ...previous,
        saved: [...previous.saved.filter((item) => item.id !== data.id), data]
          .sort((a, b) => a.name.localeCompare(b.name)),
      }));
      setNotice("Saved " + data.name + ".");
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(null);
    }
  }

  return (
    <section aria-labelledby="query-heading">
      <div className="section-heading">
        <h2 id="query-heading">Snapshot queries</h2>
        <button className="icon-button" aria-label="Refresh query workspace"
          disabled={paging || busy !== null} onClick={() => setRevision((value) => value + 1)}>
          <RefreshCw size={15} />
        </button>
      </div>
      <section className="panel mapping-form" aria-label="Query snapshot">
        <div className="form-grid">
          <label>Dataset type
            <select value={kind} disabled={paging || busy !== null} onChange={(event) => {
              setKind(event.target.value as Kind);
              setSnapshotId("");
              setSourceError("");
            }}>
              <option value="landed">Landed batches</option>
              <option value="curated">Curated outputs</option>
            </select>
          </label>
          <label>Snapshot
            <select value={snapshotId} disabled={paging || busy !== null} onChange={(event) => setSnapshotId(event.target.value)}>
              {!snapshotId && <option value="">Choose a snapshot</option>}
              {snapshotId && !page.items.some((item) => String(item.snapshot.id) === snapshotId) && (
                <option value={snapshotId}>{activeSchema?.title ?? "Selected snapshot " + snapshotId}</option>
              )}
              {page.items.map((item) => (
                <option value={item.snapshot.id} key={item.snapshot.id}>{item.title} · {item.sha256.slice(0, 8)}
                  {item.deployment_id && " · Production #" + item.deployment_id}
                </option>
              ))}
            </select>
          </label>
        </div>
        {catalogError && <p className="error" role="alert">{catalogError}</p>}
        {sourceError && <p className="error" role="alert">{sourceError}</p>}
        {paging && <p className="muted" role="status">Loading snapshots…</p>}
        {!paging && !snapshotId && !catalogError && <p className="muted">No snapshots of this type yet.</p>}
        {page.next_offset !== null && <button className="button secondary query-inline" disabled={paging || busy !== null}
          onClick={() => void loadOlder()}>Load Older Snapshots</button>}
        {activeSchema && (
          <details className="manifest-detail">
            <summary><Database size={15} /> Snapshot columns · {activeSchema.row_count.toLocaleString()} rows</summary>
            <dl className="manifest-files"><dt>Snapshot SHA-256</dt><dd className="code">{activeSchema.sha256}</dd></dl>
            {activeSchema.columns.length ? (
              <ul className="query-columns">
                {activeSchema.columns.map((column) => (
                  <li key={column.sql_name}>
                    <code>{'"' + column.sql_name.replaceAll('"', '""') + '"'}</code>
                    {column.source !== column.sql_name && <span className="muted"> · {column.source || "Unnamed column"}</span>}
                  </li>
                ))}
              </ul>
            ) : <p className="muted">This snapshot has no data columns.</p>}
          </details>
        )}
      </section>

      <form className="panel mapping-form" onSubmit={(event) => void save(event)}>
        {workspace.saved.length > 0 && <label>Saved query
          <select value={editing?.id ?? ""} disabled={busy !== null} onChange={(event) => chooseSaved(event.target.value)}>
            <option value="">Ad hoc query</option>
            {workspace.saved.map((item) => <option value={item.id} key={item.id}>{item.name}</option>)}
          </select>
        </label>}
        {latestSaved && latestSaved.revision !== editing?.revision && (
          <button className="button secondary query-inline" type="button" disabled={busy !== null}
            onClick={() => chooseSaved(latestSaved.id)}>Load Latest Saved Revision</button>
        )}
        <label>SQL
          <textarea className="code query-editor" aria-label="SQL" value={sql} rows={6} maxLength={8192} spellCheck={false}
            disabled={busy !== null} onChange={(event) => setSql(event.target.value)} />
        </label>
        {error && <p className="error" role="alert">{error}</p>}
        {notice && <p className="muted" role="status">{notice}</p>}
        <div className="query-actions">
          <button className="button primary" type="button" disabled={!activeSchema || !sql.trim() || busy !== null}
            onClick={() => void run()}><Play size={15} /> {busy === "run" ? "Running…" : "Run Query"}</button>
          {author && (
            <>
              <label>Query name
                <input value={name} required maxLength={100} disabled={busy !== null} onChange={(event) => setName(event.target.value)} />
              </label>
              <button className="button secondary" disabled={!sql.trim() || !name.trim() || busy !== null}>
                <Save size={15} /> {editing ? "Save Changes" : "Save Query"}
              </button>
            </>
          )}
        </div>
      </form>

      {result && (
        <section className="panel" aria-labelledby="query-result">
          <h3 id="query-result">Query result</h3>
          <p className="muted preview-count" role="status">
            {result.rows.length} {result.rows.length === 1 ? "row" : "rows"} returned · {snapshotLabel(result.audit.snapshot)}
            {result.audit.truncated && " · preview limit reached"}
          </p>
          {result.rows.length > 0 && <RowsTable columns={result.columns} rows={result.rows} label="Query results" />}
        </section>
      )}
      <section className="panel" aria-labelledby="query-history">
        <h3 id="query-history">Query history</h3>
        {workspace.history.length === 0 && <p className="muted">Successful query previews will appear here.</p>}
        {workspace.history.map((audit) => (
          <details className="subtask manifest-detail" key={audit.id}>
            <summary>{audit.executed_by} · {new Date(audit.created_at).toLocaleString()} · {snapshotLabel(audit.snapshot)}</summary>
            <dl className="manifest-files">
              <dt>Snapshot SHA-256</dt><dd className="code">{audit.snapshot_sha256}</dd>
              <dt>Preview</dt><dd>{audit.returned_rows} rows{audit.truncated && " · limit reached"}</dd>
            </dl>
            <pre className="code">{audit.sql}</pre>
            <button className="button secondary" disabled={paging || busy !== null}
              onClick={() => reuse(audit)}>Load Query and Snapshot</button>
          </details>
        ))}
      </section>
    </section>
  );
}
